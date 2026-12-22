"""Roll registered auxiliary Helm releases with their original service settings and model selections."""

from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import release_inventory as inventory
else:
    import release_inventory as inventory


NAME = re.compile(r"[a-z0-9](?:[-.a-z0-9]*[a-z0-9])?\Z")
FIELDS = ("images", "clusterConfiguration")


def targets(site):
    result = {}
    for item in site.get("releaseHelm", []):
        index = item["cluster"]
        namespace, name = item["namespace"], item["release"]
        if (type(index) is not int or not 0 <= index < len(site["consumers"])
                or not all(isinstance(v, str) and NAME.fullmatch(v) for v in (namespace, name))
                or not isinstance(item["helm"], list) or not item["helm"] or not all(isinstance(arg, str) and arg for arg in item["helm"])
                or not isinstance(item["chart"], str) or not item["chart"] or not isinstance(item.get("suspended", False), bool)
                or not isinstance(item.get("bootstrap", False), bool)):
            raise ValueError("Invalid auxiliary Helm enrollment")
        key = f"{index}/{namespace}/{name}"
        if key in result or (namespace, name, site["consumers"][index]) == (
                site.get("namespace"), site.get("release"), site.get("kubectl")):
            raise ValueError(f"Duplicate auxiliary Helm release: {key}")
        result[key] = item
    return result


def selected(site, values):
    selections = values.get("releaseHelmValues", {})
    if selections.keys() != targets(site).keys():
        raise ValueError("The auxiliary Helm configurations must cover every enrolled release")
    if any(set(v) != set(FIELDS) for v in selections.values()):
        raise ValueError("Auxiliary Helm selections require images and cluster configuration")
    return selections


def _service_values(values):
    return {k: v for k, v in values.items() if k not in (*FIELDS, "releaseImageBindings")}


def settings(values):
    return sha256(json.dumps(_service_values(values), sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _contains(effective, submitted):
    if isinstance(submitted, dict):
        return isinstance(effective, dict) and all(
            (_contains(effective[key], value) if key in effective else value is None)
            for key, value in submitted.items()
        )
    return type(effective) is type(submitted) and effective == submitted


def _preserved(target, revision, live, expected, *, release_input):
    if settings(live) == expected:
        return True
    if not release_input:
        return False
    # An upgrade submits every previous effective setting. Helm can then add new chart
    # defaults. Read the actual submitted overrides for this immutable revision.
    overrides = json.loads(subprocess.check_output([
        *target["helm"], "-n", target["namespace"], "get", "values", target["release"],
        "--revision", str(revision), "-o", "json",
    ])) or {}
    return settings(overrides) == expected and _contains(_service_values(live), _service_values(overrides))


def read(target, revision=None):
    helm = [*target["helm"], "-n", target["namespace"]]
    name = target["release"]
    def status():
        row = json.loads(subprocess.check_output([*helm, "status", name, "-o", "json"]))
        if row["info"]["status"] != "deployed":
            raise ValueError(f"Auxiliary Helm release is not deployed: {name}")
        return row["version"]
    version = revision or status()
    values = json.loads(subprocess.check_output([*helm, "get", "values", name, "--revision", str(version),
                                                 "--all", "-o", "json"]))
    if revision is None and status() != version:
        raise ValueError(f"Auxiliary Helm revision changed during inspection: {name}")
    return version, values


def describe(version, values):
    return {"revision": version, "values": {k: values[k] for k in FIELDS}, "settings": settings(values)}


def record(target):
    return describe(*read(target))


def enrolled(directory, revision, keys):
    if not keys:
        return {}
    path = Path(directory) / ("helm-" + revision + ".json")
    rows = inventory.read(path)
    return {key: rows[key] for key in keys}


def recovery(target, row):
    version, values = read(target, row["revision"])
    if {k: values[k] for k in FIELDS} != row["values"] or settings(values) != row["settings"]:
        raise ValueError(f"Recovery values differ from the enrolled Helm revision: {target['release']}")
    return recovery_inputs(target, version, values)


def recovery_inputs(target, version, values):
    manifest = subprocess.check_output([*target["helm"], "-n", target["namespace"], "get", "manifest",
                                        target["release"], "--revision", str(version)]).decode()
    if not manifest.strip():
        raise ValueError(f"Empty recovery manifest for {target['release']}")
    return {"settingsValues": {k: v for k, v in values.items() if k not in FIELDS},
            "valuesSha256": sha256(json.dumps(values, sort_keys=True).encode()).hexdigest(),
            "manifest": manifest, "manifestSha256": sha256(manifest.encode()).hexdigest()}


def _unpack(row, revision, key):
    if "recovery" not in row:
        raise ValueError(f"No Helm recovery snapshot was enrolled for {key} at {revision}")
    snapshot = row["recovery"]
    if ("enrollment" in snapshot
            and snapshot["enrollment"] != {"revision": revision, "consumer": key}):
        raise ValueError("Helm recovery inputs belong to another enrollment")
    values = snapshot["settingsValues"] | row["values"]
    manifest = snapshot["manifest"]
    if (settings(values) != row["settings"]
            or sha256(json.dumps(values, sort_keys=True).encode()).hexdigest() != snapshot["valuesSha256"]
            or sha256(manifest.encode()).hexdigest() != snapshot["manifestSha256"]):
        raise ValueError(f"Recovery inputs differ from their enrolled contents: {key} at {revision}")
    return values, manifest


def bootstrap(directory, release, key):
    """Cross-check a saved Helm release against the selected inventory slot, entirely offline."""
    if __package__:
        from . import release_site
    else:
        import release_site
    revision = release["revision"]
    if not inventory.REVISION.fullmatch(revision):
        raise ValueError("Recovery inputs require an accepted release revision")
    path = Path(directory) / ("observed-" + revision + ".json")
    observed = inventory.read(path) if key == "primary" or path.exists() else {}
    if observed and observed.get("revision") != revision:
        raise ValueError(f"Helm observation belongs to another release at {revision}")
    primary = observed.get("primaryHelm", {})
    if key == "primary" or primary:
        if primary and primary["revision"] != int(revision[1:]):
            raise ValueError(f"Primary Helm observation belongs to another release at {revision}")
        values, manifest = _unpack(primary, revision, "primary")
        release_site.check_recovery_images(release, values, observed.get("legacyBindings", {}))
        release_site.settings_digest(values, release_site.observed_settings(observed))
        if ("imageBindingsDigest" in observed and observed["imageBindingsDigest"]
                != release_site.bindings_digest(revision, release_site.image_overlay(values))):
            raise ValueError("Primary Helm image bindings differ from the observed release")
        if key == "primary":
            return values, manifest
    row = enrolled(directory, revision, [key])[key]
    auxiliary, manifest = _unpack(row, revision, key)
    # Auxiliary Helm history uses its own revision numbers. Newly enrolled services
    # can also have a snapshot predating their first recorded primary selection.
    fact = observed.get("auxiliaryHelm", {}).get(key)
    if fact is not None and any(fact[k] != row[k] for k in ("revision", "settings")):
        raise ValueError("Auxiliary Helm recovery differs from the observed release")
    if primary and key in values.get("releaseHelmValues", {}) and values["releaseHelmValues"][key] != row["values"]:
        raise ValueError("Auxiliary Helm recovery differs from the primary selection")
    release_site.check_recovery_images(release, auxiliary)
    return auxiliary, manifest


def snapshot(site, directory, revision, expected, desired):
    if not desired:
        return
    if not inventory.REVISION.fullmatch(revision):
        raise ValueError("Auxiliary Helm snapshots need an accepted release revision")
    path = Path(directory) / ("helm-" + revision + ".json")
    rows = inventory.read(path) if path.exists() else {}
    registered = targets(site)
    for key in desired:
        if key not in rows:
            rows[key] = record(registered[key])
        if key in expected and rows[key]["values"] != expected[key]:
            raise ValueError(f"Auxiliary Helm configuration differs from its accepted release: {key}")
        if registered[key].get("bootstrap") and "recovery" not in rows[key]:
            rows[key]["recovery"] = recovery(registered[key], rows[key])
            rows[key]["recovery"]["enrollment"] = {"revision": revision, "consumer": key}
    inventory.write(path, rows)


def apply(site, previous, desired, bindings, *, restore=None):
    if previous.keys() != desired.keys():
        raise ValueError("Every auxiliary Helm transition needs its prior configuration")
    registered = targets(site)
    for key, proposed in desired.items():
        target = registered[key]
        revision, live = read(target)
        current = {k: live[k] for k in FIELDS}
        before = previous[key]
        desired_settings = restore[key]["settings"] if restore is not None else before["settings"]
        recorded_bindings = live.get("releaseImageBindings") == bindings(current)
        if current == proposed:
            if restore is not None and settings(live) == desired_settings:
                continue
            if restore is None and recorded_bindings and _preserved(
                target, revision, live, desired_settings, release_input=True
            ):
                continue
        if not _preserved(target, revision, live, before["settings"],
                          release_input=restore is not None and current == before["values"] and recorded_bindings):
            raise ValueError(f"Auxiliary Helm service settings changed independently: {key}")
        if current != before["values"]:
            raise ValueError(f"Auxiliary Helm image or worker configuration changed independently: {key}")
        helm = [*target["helm"], "-n", target["namespace"]]
        name = target["release"]
        flags = ["--wait", "--timeout", site["timeout"]]
        if restore is not None:
            target_revision = restore[key]["revision"]
            _, prior = read(target, target_revision)
            if {k: prior[k] for k in FIELDS} != proposed or settings(prior) != restore[key]["settings"]:
                raise ValueError(f"Auxiliary rollback revision differs from its stored configuration: {key}")
            if read(target)[0] != revision:
                raise ValueError(f"Auxiliary Helm release changed before rollback: {key}")
            subprocess.run([*helm, "rollback", name, str(target_revision), *flags], check=True)
        else:
            values = live | proposed | {"releaseImageBindings": bindings(proposed)}
            if read(target)[0] != revision:
                raise ValueError(f"Auxiliary Helm release changed before upgrade: {key}")
            subprocess.run([*helm, "upgrade", name, target["chart"], "--values", "-", "--reset-values",
                            "--atomic", *flags], input=json.dumps(values).encode(), check=True)
        number, after = read(target)
        settings_ok = _preserved(target, number, after, desired_settings, release_input=restore is None)
        if ({k: after[k] for k in FIELDS} != proposed or not settings_ok
                or restore is None and after.get("releaseImageBindings") != bindings(proposed)):
            raise ValueError(f"Auxiliary Helm deployment did not preserve its enrollment: {key}")


def restore(site, before, attempted, bindings, *, attempted_records=None):
    def restore_one(key, row):
        source = attempted_records[key] if attempted_records is not None else {**row, "values": attempted[key]}
        apply(site, {key: source}, {key: row["values"]}, bindings, restore={key: row})

    inventory.recover_each((key, partial(restore_one, key, row)) for key, row in before.items())
