"""Plan or recheck a single local main update against an accepted site, without building or publishing."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

if __package__:
    from . import check_offline_build as offline, plan_image_updates as updates
    from .plan_image_release import fingerprint
else:
    import check_offline_build as offline
    import plan_image_updates as updates
    from plan_image_release import fingerprint


MAIN = "refs/heads/main"


def _unique(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Ambiguous duplicate JSON key in site ledger or handoff")
    return fields


def _main(root, expected):
    try:
        actual = updates.git(root, "show-ref", "--verify", "--hash", MAIN).decode().strip()
    except subprocess.CalledProcessError as exc:
        raise ValueError("No local refs/heads/main to review") from exc
    if not re.fullmatch(r"[0-9a-f]{40}", expected) or actual != expected:
        raise ValueError("Expected the current full local main commit")
    return actual


def _ledger(path):
    if (path.name != "releases.json" or path != path.resolve() or not path.is_file()):
        raise ValueError("Use the absolute ordinary accepted releases.json at the site")
    pending = path.with_name("pending.json")
    try:
        pending.lstat()
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Site has a pending release. Reconcile it before planning another update")
    raw = path.read_bytes()
    state = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(state, dict):
        raise ValueError("Expected a site release ledger")
    return state, sha256(raw).hexdigest()


def review(root, expected, path, inputs, pin, bases, *, extensions=(), verify=None):
    """No implicit HEAD, subset or initial install. A decision conveys no release authority."""
    commit = _main(root, expected)
    state, checksum = _ledger(path)
    report = offline.check(root, commit, (), inputs, pin, bases, state=state, extensions=extensions)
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
        schema="sim-platform-image-handoff.v1", ref=MAIN,
        site_sha256=sha256(os.fsencode(path.parent)).hexdigest(), state_sha256=checksum,
        decision=decision, blocked=blocked, rebuild=rebuild,
    )
    result["event_id"] = fingerprint(result)
    if verify is not None:
        previous = json.loads(verify.read_bytes(), object_pairs_hook=_unique)
        if fingerprint(previous) != fingerprint(result):
            raise ValueError("Image handoff is stale or was modified")
    # Release and branch changes can happen during the offline check. Recheck
    # again at the point of use. This read-only receipt never holds a site lock.
    if _ledger(path)[1] != checksum:
        raise ValueError("The accepted site ledger changed during planning")
    _main(root, expected)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--expect-main", required=True, help="Exact commit from the local main event")
    parser.add_argument("--state", required=True, type=Path, help="Absolute site releases.json")
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--inputs-sha256", required=True)
    parser.add_argument("--extend-catalog", action="append", nargs=2, metavar=("FILE", "SHA256"), default=[])
    parser.add_argument("--verify", type=Path, help="Recompute and require this complete handoff")
    for key in offline.DEFAULTS:
        parser.add_argument("--" + key.lower().replace("_", "-"))
    args = parser.parse_args(argv)
    try:
        plan = review(
            offline.build.ROOT, args.expect_main, args.state, args.inputs, args.inputs_sha256,
            {key: getattr(args, key.lower()) for key in offline.DEFAULTS},
            extensions=args.extend_catalog, verify=args.verify,
        )
    except (KeyError, TypeError, AttributeError, ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(plan, indent=2, sort_keys=True, allow_nan=False))
    return int(plan["decision"] in {"hold", "deployment-review"})


if __name__ == "__main__":
    raise SystemExit(main())
