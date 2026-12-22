"""Diagnose a failed first CPU upgrade from pinned local Helm snapshots. No live checks or writes."""

import argparse
from contextlib import contextmanager
from hashlib import sha256
import json

if __package__:
    from . import cpu_pilot_qualification as cpu, image_promotion as flow, plan_cpu_checks as checks
    from . import release_helm, release_inventory as inventory, release_site, release_workloads, site_build_evidence as evidence
    from .plan_image_release import fingerprint
    from .plan_image_updates import CATALOG
else:
    import cpu_pilot_qualification as cpu
    import image_promotion as flow
    import plan_cpu_checks as checks
    import release_helm
    import release_inventory as inventory
    import release_site
    import release_workloads
    import site_build_evidence as evidence
    from plan_image_release import fingerprint
    from plan_image_updates import CATALOG


KEY = cpu.SEED


class SnapshotError(ValueError):
    """Only a fixed check description may reach the caller. Helm output can contain private settings."""


@contextmanager
def _checking(description):
    try:
        yield
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, AttributeError, IndexError,
            OverflowError, ImportError):
        raise SnapshotError("Cannot verify " + description) from None


def _values(site, images, supplied, effective, *, candidate):
    authority = site["candidate" if candidate else "formal"]["pull"]
    release_site.qualification_target(authority, site["qualificationNamespace"], checks.pilot.ROLES,
                                      occupied=(site["namespace"],))
    if (not release_site.LABEL.fullmatch(site["release"]) or not release_site.LABEL.fullmatch(site["namespace"])
            or site["candidate"]["pull"] == site["formal"]["pull"]
            or site["candidate"]["url"].rstrip("/") == site["formal"]["url"].rstrip("/")
            or images.keys() != set(checks.pilot.ROLES) or not all(inventory.DIGEST.fullmatch(d) for d in images.values())):
        raise ValueError
    refs = {role: (f"{authority}/sim-platform-build/{role}@{digest}" if candidate
                   else release_site.pin(authority, role, digest)) for role, digest in images.items()}
    worker = checks.pilot_worker(effective["clusterConfiguration"])
    evidence._same(effective["clusterConfiguration"], supplied["clusterConfiguration"], "CPU configuration")
    if (worker.image != refs.pop("worker-data") or worker.resources.gpu_count
            or not release_helm._contains(effective, supplied)):
        raise ValueError
    for values in (supplied, effective):
        overlay = release_site.image_overlay(values)
        bindings = overlay["releaseImageBindings"]
        if (values["images"] != refs or values["releaseImageBindings"] != bindings
                or set(bindings.values()) != {*refs.values(), worker.image}
                or overlay.keys() != {"releaseImageBindings"}):
            raise ValueError


def _manifest_bytes(manifest):
    raw = manifest.encode() if isinstance(manifest, str) else manifest
    if not isinstance(raw, bytes) or not raw.decode().strip():
        raise ValueError
    return raw


def _seed_digest(site, version, supplied, effective, manifest):
    return fingerprint(dict(schema="sim-platform-cpu-seed.v1", site_sha256=fingerprint(site), revision=version,
                            supplied_sha256=fingerprint(supplied), effective_sha256=fingerprint(effective),
                            manifest_sha256=sha256(_manifest_bytes(manifest)).hexdigest()))


def _status_payload(status, supplied, manifest):
    # Some status exports include the release payload. The get manifest command can append a newline.
    if status.get("config") is not None:
        evidence._same(status["config"], supplied, "status settings")
    if status.get("manifest"):
        body = status["manifest"].encode()
        if _manifest_bytes(manifest) not in (body, body + b"\n"):
            raise ValueError


def seed_fingerprint(site, plan, status, supplied, effective, manifest):
    """Bind the deployed candidate seed before upgrading. The publisher supplies the live observations."""
    with _checking("the deployed CPU seed"):
        flow._check_seed(site, plan["revision"], status)
        _status_payload(status, supplied, manifest)
        _values(site, plan["images"], supplied, effective, candidate=True)
        return _seed_digest(site, status["version"], supplied, effective, manifest)


def seed_claim(site, effective, manifest):
    """A claim in Helm values must back the controller's data path in the pinned manifest."""
    with _checking("the CPU seed controller PVC"):
        claim = release_site.controller_claim(effective)
        if claim:
            _manifest(site, effective, manifest)
        return claim


def _prepared(site, pending, prepared):
    state = dict(pending)
    fields = cpu.journal(site, state)
    target = state["current"]["revision"]
    if (not fields or state["rollback"] is not None or state["current"].keys() != {"images", "revision"}
            or state.pop("preparedBindingsDigest") != release_site.bindings_digest(target, prepared)):
        raise ValueError
    catalog = inventory.read(inventory.ROOT / CATALOG)
    inventory.validate(state, catalog)
    images = release_site.records(state)
    rows = state["current"]["images"]
    if images.keys() != set(checks.pilot.ROLES) or len({row["source_commit"] for row in rows.values()}) != 1:
        raise ValueError
    for role, row in rows.items():
        recipe = catalog[role]["dockerfile"] + ("#" + catalog[role]["target"] if "target" in catalog[role] else "")
        if row != dict(source=f"sim-platform-build/{role}@{images[role]}", tag=target,
                       recipe=recipe, source_commit=row["source_commit"]):
            raise ValueError
    return flow.revision_number(target), images


def _history(site, target, history, status):
    # Helm history is an array of revision/status rows. Only status identifies the release and namespace.
    if (target < 2 or not isinstance(history, list) or type(status["version"]) is not int
            or status["version"] != target + 1 or status["info"]["status"] != "deployed"
            or status["name"] != site["release"] or status["namespace"] != site["namespace"]):
        raise ValueError
    previous = 0
    for row in history:
        if (type(row["revision"]) is not int or row["revision"] <= previous
                or row.get("name", site["release"]) != site["release"]
                or row.get("namespace", site["namespace"]) != site["namespace"]):
            raise ValueError
        previous = row["revision"]
    if [(r["revision"], r["status"]) for r in history[-3:]] != [
        (target - 1, "superseded"), (target, "failed"), (target + 1, "deployed")
    ]:
        raise ValueError


def _manifest(site, effective, raw):
    # Keep YAML optional for callers that only import the image planning tools.
    if __package__:
        from . import check_workstation_pilot as pilot
    else:
        import check_workstation_pilot as pilot
    namespace = site["namespace"]
    try:
        docs = pilot.yaml.load_all(_manifest_bytes(raw), Loader=pilot._Manifest)
        resources = pilot._inventory((doc for doc in docs if doc is not None), namespace)
    except pilot.yaml.YAMLError:
        raise ValueError from None
    cluster = effective["clusterConfigMap"]
    claim = release_site.controller_claim(effective)
    config = resources["ConfigMap", namespace, cluster]["data"]["cluster.json"]
    evidence._same(json.loads(config, object_pairs_hook=evidence.single._unique), effective["clusterConfiguration"],
                   "rendered CPU configuration")
    proxy = site["release"] + "-web-proxy"
    if (not resources["ConfigMap", namespace, proxy]["data"]
            or sum(kind in {"StatefulSet", "Deployment"} for kind, _, _ in resources) != 3):
        raise ValueError
    for component in ("api", "orchestrator", "web"):
        name = site["release"] + "-" + component
        spec = resources["Deployment", namespace, name]["spec"]
        if type(spec["replicas"]) is not int or spec["replicas"] < 0:
            raise ValueError
        evidence._same(spec["replicas"], effective["replicas"][component], "deployment replicas")
        template = spec["template"]
        container, = template["spec"]["containers"]
        web = component == "web"
        if container["name"] != component or container["image"] != effective["images"]["web" if web else "control"]:
            raise ValueError
        checksum = template["metadata"]["annotations"]["checksum/web-config" if web else "checksum/cluster-config"]
        if not checks.SHA.fullmatch(checksum):
            raise ValueError
        release_site._verify_configuration(template, component, (checksum, proxy if web else cluster, claim))


def diagnose(site, pending, prepared, history, status, snapshots):
    """Compare the three consecutive revisions without acquiring a site lock or opening paths from the site."""
    with _checking("a prepared initial CPU journal and its image overlay"):
        target, images = _prepared(site, pending, prepared)
    with _checking("the deployed site and failed upgrade history"):
        _history(site, target, history, status)
        revisions = [f"r{n}" for n in (target - 1, target, target + 1)]
        if snapshots.keys() != set(revisions):
            raise ValueError
    with _checking("the original and restored CPU seed"):
        before, after = (snapshots[rev] for rev in (revisions[0], revisions[2]))
        digest = _seed_digest(site, target - 1, *before)
        if _seed_digest(site, target - 1, *after) != digest or KEY in pending and pending[KEY] != digest:
            raise ValueError
        _status_payload(status, after[0], after[2])
        _values(site, images, *before[:2], candidate=True)
        _manifest(site, before[1], before[2])
    with _checking("the failed revision against the prepared CPU settings"):
        supplied, effective, manifest = snapshots[revisions[1]]
        _values(site, images, supplied, effective, candidate=False)
        release_site.check_controller_claim(release_site.controller_claim(before[1]), supplied, effective)
        release_site.check_values(site, pending, effective)
        if release_helm.selected(site, effective) or release_workloads.selected(site, pending, effective):
            raise ValueError
        release_site.settings_digest(supplied, pending[cpu.VALUES])
        release_site.settings_digest(effective["clusterConfiguration"], pending[cpu.CONFIG])
        evidence._same(release_site.image_overlay(effective), prepared, "prepared images")
        _manifest(site, effective, manifest)
    return dict(schema="sim-platform-cpu-seed-diagnosis.v1",
                status="review-required" if KEY in pending else "missing-seed-pin",
                seed_revision=revisions[0], failed_revision=revisions[1], restored_revision=revisions[2],
                seed_pin_verified=KEY in pending, site_verified=False, approved=False, deployed=False,
                can_replan=False, can_migrate=False, can_delete=False)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        super().error("Supply pinned CPU journal and Helm snapshot files as shown in --help")


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    for key in ("site", "pending", "prepared", "history", "status"):
        parser.add_argument("--" + key, action="append", nargs=2, required=True, metavar=("FILE", "SHA256"))
    parser.add_argument("--snapshot", action="append", nargs=7, required=True,
                        metavar=("rN", "VALUES", "SHA256", "ALL_VALUES", "SHA256", "MANIFEST", "SHA256"),
                        help="Repeat for the seed, failed upgrade and restored revision. Use absolute paths.")
    args = vars(parser.parse_args(argv))
    try:
        with _checking("the pinned local files"):
            snapshots = {}
            rows = args.pop("snapshot")
            if len(rows) != 3:
                raise ValueError
            for revision, user, pin, all_values, all_pin, path, checksum in rows:
                raw = evidence.single._read(path)
                if revision in snapshots or sha256(raw).hexdigest() != checksum:
                    raise ValueError
                snapshots[revision] = (evidence._read(user, pin), evidence._read(all_values, all_pin), raw)
            inputs = {}
            for name, pairs in args.items():
                pair, = pairs
                inputs[name] = (evidence.single.pinned if name == "history" else evidence._read)(*pair)
        result = diagnose(**inputs, snapshots=snapshots)
    except SnapshotError as exc:
        parser.exit(2, str(exc) + "\n")
    print(json.dumps(result, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
