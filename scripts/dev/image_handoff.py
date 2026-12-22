"""Plan or recheck a single local main update against an accepted site, without building or publishing."""

import argparse
import json
from pathlib import Path
import subprocess

if __package__:
    from . import check_offline_build as offline, site_chart, site_delivery
    from .plan_image_release import fingerprint
else:
    import check_offline_build as offline
    import site_chart
    import site_delivery
    from plan_image_release import fingerprint


def review(root, expected, path, inputs, pin, bases, *, extensions=(), verify=None, staging_sizes=None):
    """No implicit HEAD, subset or initial install. A decision conveys no release authority."""
    commit = site_delivery.current_main(root, expected)
    state, checksum = site_delivery.accepted_ledger(path)
    epoch = site_delivery.epoch(path.parent)
    applied = site_chart.baseline(root, path.parent, state["current"])
    report = offline.check(root, commit, (), inputs, pin, bases, state=state, extensions=extensions,
                           staging_sizes=staging_sizes)
    report["deployment_paths"] = site_chart.deployment_paths(root, applied, commit, report["deployment_paths"])
    roles = report["roles"]
    blocked = {name: roles[name]["blockers"] for name in report["blocked"]}
    rebuild = sorted(name for name, row in roles.items() if row["action"] == "build")
    if blocked:
        decision = "hold"
    elif report["deployment_paths"]:
        decision = "deployment-review"
    else:
        decision = "build" if rebuild else "noop"
    result = {key: report[key] for key in (
        "source_commit", "release_revision", "inputs_sha256", "catalog_chain", "catalog_sha256",
        "deployment_paths", "package_payloads_checked", "roles", "built", "deployed"
    )}
    result.update(
        schema="sim-platform-image-handoff.v1", ref=site_delivery.MAIN,
        site_sha256=site_delivery.site_key(path.parent), state_sha256=checksum, delivery_epoch=epoch,
        decision=decision, blocked=blocked, rebuild=rebuild,
    )
    if applied is not None:
        result["chart_review" if "rollback_target" in applied else "applied_chart"] = applied
    result["event_id"] = fingerprint(result)
    if verify is not None:
        previous = json.loads(verify.read_bytes(), object_pairs_hook=site_delivery.unique)
        if fingerprint(previous) != fingerprint(result):
            raise ValueError("Image handoff is stale or was modified")
    # Release and branch changes can happen during the offline check. Recheck
    # again at the point of use. This read-only receipt never holds a site lock.
    if site_delivery.accepted_ledger(path)[1] != checksum or site_delivery.epoch(path.parent) != epoch:
        raise ValueError("The accepted site ledger changed during planning")
    if site_chart.baseline(root, path.parent, state["current"]) != applied:
        raise ValueError("The accepted chart readback changed during planning")
    site_delivery.current_main(root, expected)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-main", required=True, help="Exact commit from the local main event")
    parser.add_argument("--state", required=True, type=Path, help="Absolute site releases.json")
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--inputs-sha256", required=True)
    offline.catalog_arguments(parser)
    parser.add_argument("--verify", type=Path, help="Recompute and require this complete handoff")
    for key in offline.DEFAULTS:
        parser.add_argument("--" + key.lower().replace("_", "-"))
    args = parser.parse_args(argv)
    try:
        plan = review(
            offline.build.ROOT, args.expect_main, args.state, args.inputs, args.inputs_sha256,
            {key: getattr(args, key.lower()) for key in offline.DEFAULTS},
            extensions=offline.catalog_extensions(args, args.inputs, args.inputs_sha256), verify=args.verify,
        )
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(plan, indent=2, sort_keys=True, allow_nan=False))
    return int(plan["decision"] in {"hold", "deployment-review"})


if __name__ == "__main__":
    raise SystemExit(main())
