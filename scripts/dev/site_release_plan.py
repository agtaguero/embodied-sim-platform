"""Join a pinned main build, the accepted site observation and the committed chart without running site tools."""

import json
import re

if __package__:
    from . import plan_image_release as release, plan_image_updates as updates
    from . import release_chart, release_helm, release_inventory as inventory, release_site
    from . import site_build_evidence as evidence, site_delivery as delivery, site_image_values
else:
    import plan_image_release as release
    import plan_image_updates as updates
    import release_chart
    import release_helm
    import release_inventory as inventory
    import release_site
    import site_build_evidence as evidence
    import site_delivery as delivery
    import site_image_values


SCHEMA = "sim-platform-site-release.v1"
BUILD_HASHES = {"event_id", "state_sha256", "site_sha256", "delivery_epoch", "handoff_sha256", "batch_sha256",
                "inputs_sha256", "limits_sha256", "catalog_sha256"}
SITE_HASHES = {"site_file_sha256", "accepted_values_sha256", "accepted_values_fingerprint", "observed_sha256",
               "next_values_fingerprint", "chart_sha256"}
RECEIPT_HASHES = {"staged_sha256", "local_sha256", "sealed_sha256"}
offline = evidence.single.offline
BASES = offline.DEFAULTS


def catalog_at(root, commit):
    raw = updates.git(root, "cat-file", "blob", commit + ":" + updates.CATALOG)
    return json.loads(raw, object_pairs_hook=delivery.unique)


def _hashes(row, names):
    return all(isinstance(row[k], str) and re.fullmatch("[0-9a-f]{64}", row[k]) for k in names)


def verify_binding(root, state, plan):
    """Check all fields consumed by a site update. The caller separately pins the raw plan bytes."""
    try:
        lock = plan["rebuild"]
        binding = lock["delivery"]
        build = binding["evidence"]
        receipts = build["receipts"]
        hashes = BUILD_HASHES
        if "main_result_sha256" in build:
            hashes = hashes | {"main_result_sha256", "regression_sha256"}
        revision = state["current"]["revision"]
        if (set(plan) != {"images", "revision", "rebuild"}
                or set(lock) != {"builds", "delivery", "source_commit", "state_sha256"}
                or binding.keys() != SITE_HASHES | {"schema", "evidence", "bindings_digest"}
                or binding["schema"] != SCHEMA or not _hashes(binding, SITE_HASHES)
                or not inventory.DIGEST.fullmatch(binding["bindings_digest"])
                or build.keys() != hashes | {"source_commit", "receipts", "release_revision"}
                or not _hashes(build, hashes) or build["source_commit"] != lock["source_commit"]
                or revision != build["release_revision"] or plan["revision"] != "r" + str(int(revision[1:]) + 1)
                or receipts.keys() != lock["builds"].keys()
                or any(r.keys() != RECEIPT_HASHES or not _hashes(r, RECEIPT_HASHES) for r in receipts.values())
                or any(r.keys() != {"inputs_sha256", "receipt_sha256"} or not _hashes(r, r)
                       for r in lock["builds"].values())
                or any(not inventory.DIGEST.fullmatch(d) for d in plan["images"].values())):
            raise ValueError("Incomplete or inconsistent site release binding")
        delivery.current_main(root, lock["source_commit"])
    except (AttributeError, TypeError, KeyError, IndexError) as exc:
        raise ValueError("Invalid site release binding") from exc


def qualification_command(site, role):
    """Pin the explicit program and arguments independently of the later Job."""
    checks = site.get("qualificationCommands")
    item = checks.get(role) if isinstance(checks, dict) else None
    if not isinstance(item, dict) or item.keys() - {"command", "args"}:
        raise ValueError(f"Missing or invalid qualification command for {role}")
    command, args = item.get("command"), item.get("args", [])
    if (not isinstance(command, list) or not command or not isinstance(args, list)
            or any(not isinstance(arg, str) or "\0" in arg for arg in command + args)
            or not command[0].strip()):
        raise ValueError(f"Invalid qualification command for {role}")
    return release.fingerprint({"command": command, "args": args})


def check_site(site, path, roles, *, values=None):
    def command(key):
        cmd = site[key]
        return isinstance(cmd, list) and cmd and all(isinstance(arg, str) and arg for arg in cmd)

    if (site["stateDirectory"] != str(path.parent) or not command("helm") or not command("kubectl")
            or any(not release_helm.NAME.fullmatch(site[key]) for key in ("namespace", "release"))
            or any(not site[k]["pull"] or not site[k]["url"] for k in ("formal", "candidate"))
            or site["formal"]["url"].rstrip("/") == site["candidate"]["url"].rstrip("/")
            or site["formal"]["pull"] == site["candidate"]["pull"]):
        raise ValueError("The selected release ledger and site settings must agree")
    # Stage and qualify have only the pinned site. Preparation and deployment also
    # check the actual worker namespaces in the accepted Helm values.
    occupied = [site["namespace"]]
    if values is not None:
        occupied.extend([values.get("workloadNamespace"), values["clusterConfiguration"].get("namespace")])
    release_site.qualification_target(
        site["candidate"]["pull"], site.get("qualificationNamespace"), roles, occupied=occupied,
    )
    return {role: qualification_command(site, role) for role in roles}


def observation(state, directory, expected):
    revision = state["current"]["revision"]
    observed = evidence._read(directory / ("observed-" + revision + ".json"), expected)
    if (observed["revision"] != revision or not isinstance(observed["configMapUID"], str)
            or not observed["configMapUID"] or any(not observed["readyPods"].get(k)
                                                  for k in ("api", "web", "orchestrator"))):
        raise ValueError("Missing confirmed site readback for the current revision")
    return observed


def derive(root, path, state, site, values, observed, plan):
    check_site(site, path, plan["rebuild"]["builds"], values=values)
    if not isinstance(values["clusterConfigMap"], str) or not values["clusterConfigMap"]:
        raise ValueError("Missing registered cluster ConfigMap")
    updated = site_image_values.derive(site, state, values, observed, plan["images"])
    chart = release_chart.identity(root, plan["rebuild"]["source_commit"], site)
    if "appliedChart" in observed and observed["appliedChart"]["chart_sha256"] != chart:
        raise ValueError("An image-only update cannot change the confirmed chart")
    return updated, dict(
        chart_sha256=chart,
        accepted_values_fingerprint=release.fingerprint(values),
        next_values_fingerprint=release.fingerprint(updated),
        bindings_digest=release_site.bindings_digest(plan["revision"], release_site.image_overlay(updated)),
    )


def check_source(root, path, plan, *, pending=None):
    build = plan["rebuild"]["delivery"]["evidence"]
    state, raw_hash = delivery.accepted_ledger(path, pending_plan=pending)
    if (build["site_sha256"] != delivery.site_key(path.parent) or raw_hash != build["state_sha256"]
            or delivery.epoch(path.parent) != build["delivery_epoch"]
            or release.fingerprint(state) != plan["rebuild"]["state_sha256"]):
        raise ValueError("The accepted site or delivery epoch changed")
    evidence.main_claim(path, build)
    delivery.current_main(root, build["source_commit"])
    return state


def assemble(root, state_path, commit, revision, *, site, accepted_values, observed_sha256, check_receipt, **options):
    pairs, build = evidence.verify(root, commit, state_path, observed_sha256=observed_sha256, **options)
    state, raw_hash = delivery.accepted_ledger(state_path)
    if raw_hash != build["state_sha256"]:
        raise ValueError("Accepted ledger changed after the build")
    inventory.validate(state, catalog_at(root, commit))
    plan = release.assemble(root, state, commit, revision, (), pairs, check_receipt)
    observed = observation(state, state_path.parent, observed_sha256)
    _, hashes = derive(root, state_path, state, evidence._read(*site), evidence._read(*accepted_values), observed, plan)
    plan["rebuild"]["delivery"] = dict(
        schema=SCHEMA, evidence=build, site_file_sha256=site[1], observed_sha256=observed_sha256,
        accepted_values_sha256=accepted_values[1], **hashes,
    )
    verify_binding(root, state, plan)
    check_source(root, state_path, plan)
    return plan


def arguments(parser, source):
    pair = ("FILE", "SHA256")
    source.add_argument("--handoff", nargs=2, metavar=pair, help="Completed site event instead of manual --pair")
    group = parser.add_argument_group("Local main event only, with --state and --handoff")
    for field in ("batch", "inputs", "limits", "site", "accepted-values"):
        group.add_argument("--" + field, nargs=2, metavar=pair)
    group.add_argument("--observed-sha256", help="Digest of observed-rN.json beside the accepted ledger")
    group.add_argument("--main-completion", nargs=3, metavar=("RESULT_SHA256", "REGRESSION", "REGRESSION_SHA256"),
                       help="Required for a claimed main event. Use the original build or replay output")
    offline.catalog_arguments(group)
    group.add_argument("--role-receipt", nargs=5, action="append", metavar=("ROLE", "STAGED", "LOCAL", "SEALED", "SHA256"))
    for key in BASES:
        group.add_argument("--" + key.lower().replace("_", "-"))


def from_cli(args, root, check_receipt):
    required = (args.batch, args.inputs, args.limits, args.site, args.accepted_values, args.observed_sha256,
                args.role_receipt)
    bases = {key: getattr(args, key.lower()) for key in BASES}
    if not args.handoff:
        if any(v is not None for v in (*required, args.main_completion, *bases.values())) or args.extend_catalog or args.catalog_chain:
            raise ValueError("Site evidence is only valid with --handoff")
        return None
    if not args.state or args.role or not all(required):
        raise ValueError("Supply --state and all pinned site event inputs, without --role or --initial")
    return assemble(root, args.state, args.commit, args.revision, site=args.site, accepted_values=args.accepted_values,
                    observed_sha256=args.observed_sha256, check_receipt=check_receipt, handoff=args.handoff,
                    batch=args.batch, inputs=args.inputs, limits=args.limits, bases=bases, main_completion=args.main_completion,
                    receipts=args.role_receipt, extensions=offline.catalog_extensions(args, *args.inputs))
