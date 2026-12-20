"""Review the first offline CPU image batch and its OCI bytes without a cluster or deployment authority."""

import argparse
import json
from pathlib import Path
import re
import subprocess

if __package__:
    from . import check_candidate_store as candidates, check_offline_build as offline
    from . import image_promotion, plan_image_release as release, site_build_evidence as evidence
else:
    import check_candidate_store as candidates
    import check_offline_build as offline
    import image_promotion
    import plan_image_release as release
    import site_build_evidence as evidence


ROLES = ("control", "web", "worker-data")
BASES = ("PYTHON_IMAGE", "NODE_IMAGE", "WEB_IMAGE")


def review(root, commit, *, store, batch, inputs, limits, receipts, bases, max_tar_bytes, extensions=()):
    """No accepted state is claimed. The result is a review draft, never an update handoff."""
    if not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("Expected the exact initial build commit")
    if type(max_tar_bytes) is not int or max_tar_bytes <= 0:
        raise ValueError("Set a positive bound for each expanded image")
    if not isinstance(bases, dict) or set(bases) != set(BASES):
        raise ValueError("Supply all three approved CPU base references")
    if not isinstance(store, Path) or store != store.resolve() or not store.is_dir():
        raise ValueError("Select an existing absolute candidate store directory")
    receipts, extensions = tuple(receipts), tuple(extensions)
    try:
        selection = offline.check(root, commit, ROLES, Path(inputs[0]), inputs[1], bases,
                                  local_bases=True, extensions=extensions)
        if (selection["blocked"] or selection["selection"] != "initial" or selection["source_commit"] != commit
                or sorted(selection["roles"]) != list(ROLES)
                or any(row["action"] != "build" for row in selection["roles"].values())):
            raise ValueError("All three initial CPU recipes need complete local inputs")
        # Only an --initial batch has a null event. Never synthesize a main handoff or accepted site.
        selection.update(event_id=None, rebuild=list(ROLES))
        pairs, pins = evidence.verify_batch(root, selection, batch=batch, inputs=inputs, limits=limits,
                                            receipts=receipts, extensions=extensions)
        plan = release.assemble(root, None, commit, "r1", ROLES, pairs, image_promotion.check_receipt)
        # Re-open the very same pinned sealed files. Expand each shared layer once under the store lock.
        checked = candidates.review(store, [(p, h) for _, _, _, p, h in receipts], limit=max_tar_bytes)
        expected = {r["local_tag"]: (r["role"], r["local_id"], r["manifest_digest"]) for _, r in pairs}
        actual = {tag: (row["role"], row["config"], row["manifest"]) for tag, row in checked["images"].items()}
        if (not checked["diff_ids_checked"] or not checked["layer_digests_checked"]
                or len(expected) != len(ROLES) or expected != actual):
            raise ValueError("The verified OCI group differs from the reviewed batch")
        proof = dict(batch_sha256=batch[1], inputs_sha256=inputs[1], limits_sha256=limits[1], receipts=pins,
                     catalog_chain=selection["catalog_chain"])
        return dict(schema="sim-platform-cpu-pilot-review.v1", status="review-required", source_commit=commit,
                    plan=plan, plan_fingerprint=release.fingerprint(plan), evidence=proof, oci=checked,
                    qualified=False, deployed=False)
    except (TypeError, KeyError, IndexError, AttributeError) as exc:
        raise ValueError("Missing or malformed initial CPU evidence") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--store", type=Path, required=True)
    parser.add_argument("--max-tar-bytes", type=int, required=True, help="Expansion limit in bytes per CPU image")
    for field in ("batch", "inputs", "limits"):
        parser.add_argument("--" + field, nargs=2, metavar=("FILE", "SHA256"), required=True)
    parser.add_argument("--extend-catalog", action="append", nargs=2, metavar=("FILE", "SHA256"), default=[])
    parser.add_argument("--role-receipt", action="append", nargs=5, required=True,
                        metavar=("ROLE", "STAGED", "LOCAL", "SEALED", "SHA256"))
    for key in BASES:
        parser.add_argument("--" + key.lower().replace("_", "-"), required=True)
    args = parser.parse_args(argv)
    try:
        result = review(offline.build.ROOT, args.commit, store=args.store, max_tar_bytes=args.max_tar_bytes,
                        batch=args.batch, inputs=args.inputs, limits=args.limits, receipts=args.role_receipt,
                        bases={k: getattr(args, k.lower()) for k in BASES}, extensions=args.extend_catalog)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
