"""Reconcile archived candidate wheels against a committed hash lock without installing them."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

if __package__:
    from . import build_capability_image as build, ingest_image_materials as ingest, plan_image_updates as updates
    from .image_materials import MaterialCatalog
else:
    import build_capability_image as build
    import ingest_image_materials as ingest
    import plan_image_updates as updates
    from image_materials import MaterialCatalog


def _catalogue(path, pin):
    store = MaterialCatalog(path, pin, None)
    raw = Path(path).read_bytes()
    if sha256(raw).hexdigest() != pin:
        raise ValueError("Material catalog changed while reading")
    return store, json.loads(raw)


def _candidate(store, rows, digest, requirements, python):
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid candidate digest")
    key = "wheel:sha256:" + digest
    item = rows["items"].get(key, {})
    if (item.get("kind") != "wheel" or item.get("state") != "candidate"
            or item.get("candidate_sha256") != digest or item.get("blob_sha256") != digest
            or item.get("expected_sha256") not in (None, digest)
            or item.get("allowed_sha256") and digest not in item["allowed_sha256"]):
        raise ValueError("Expected a historical wheel candidate without conflicting pins")
    filename = item["filename"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+-]*\.whl", filename):
        raise ValueError("Invalid candidate wheel filename")
    matches = [(spec, allowed) for spec, allowed, names in build.wheel_matches(requirements, [filename], python) if names]
    if len(matches) != 1 or digest not in matches[0][1]:
        raise ValueError("Candidate digest, name or target is not covered by one committed lock entry")
    path = store.blob(digest)
    with path.open("rb") as stream:
        if build.copy_digest(stream) != digest:
            raise ValueError("Candidate bytes differ from their locked digest")
    ingest.wheel_tags(filename, path)
    return key, filename, matches[0][0], {"bytes": path.stat().st_size, "path": path.relative_to(store.root).as_posix()}


def recover(root, commit, current, pin, historical, previous_pin, lock, python, digests, reserve, *, record=False):
    """Publish only a new catalog view. No role, build or deployment is authorized by this receipt."""
    candidates = {paths[0] for paths in updates.WHEEL_INPUTS.values()}
    if (not digests or len(set(digests)) != len(digests) or reserve < 0
            or not re.fullmatch(r"3\.[1-9][0-9]?", python)
            or (lock in candidates and not lock.endswith("-cp" + python.replace(".", "") + ".wheels.lock.txt"))
            or (lock not in candidates
                and not re.fullmatch(r"config/(?:requirements|runtime-specs/[\w-]+)/[\w.-]+\.lock\.txt", lock))):
        raise ValueError("Select distinct candidate wheels, a target Python, a tracked release lock and a reserve")
    parent, base = _catalogue(current, pin)
    earlier, old = _catalogue(historical, previous_pin)
    if parent.root != earlier.root or pin == previous_pin:
        raise ValueError("Use two separately pinned catalogs from one local object library")
    revision = updates.revision(root, commit)
    raw = updates.git(root, "cat-file", "blob", revision + ":" + lock)
    requirements = build.locked_wheel_requirements(raw)
    selected = {}
    for digest in sorted(digests):
        key, name, spec, obj = _candidate(earlier, old, digest, requirements, python)
        if (key in base["items"] or digest in base["objects"] or name in parent.wheels
                or any(row.get("filename") == name for row in base["items"].values())):
            raise ValueError("Cannot replace an existing catalog identity")
        selected[digest] = {"filename": name, "requirement": spec, "bytes": obj["bytes"]}
        base["objects"][digest] = obj
        base["items"][key] = {"kind": "wheel", "state": "cached", "filename": name,
                             "blob_sha256": digest, "expected_sha256": digest}
    evidence = {"historical_sha256": previous_pin, "lock": lock, "lock_sha256": sha256(raw).hexdigest(),
                "python": python, "wheels": selected}
    doc = {"schema": base["schema"], "purpose": "candidate-inputs", "commit": revision,
           "roles": [], "parent_sha256": pin, "intake": sorted(selected), "superseded": [],
           "reconciliation": evidence, "items": base["items"], "objects": base["objects"]}
    batch = "recovered-" + sha256(ingest.encode(doc)).hexdigest()
    body = ingest.encode(dict(doc, batch=batch))
    checksum = sha256(body).hexdigest()
    outcome = {"batch": batch, "catalog_sha256": checksum, "source_commit": revision, "parent_sha256": pin,
               "new_blob_bytes": 0, "reconciliation": evidence, "recorded": False}
    if not record:
        return outcome
    if shutil.disk_usage(parent.root).free < reserve + len(body):
        raise ValueError("Insufficient free space to append the catalog")
    with tempfile.TemporaryDirectory(dir=parent.root, prefix=".recover-wheels-") as tmp:
        preview = Path(tmp) / "manifests" / batch / "catalog.json"
        preview.parent.mkdir(parents=True)
        with os.fdopen(os.open(preview, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400), "wb") as target:
            target.write(body)
            target.flush()
            os.fsync(target.fileno())
        MaterialCatalog(preview, checksum, None)
        result = parent.root / preview.relative_to(tmp)
        ingest.publish(preview, result, checksum)
        checked = MaterialCatalog(result, checksum, None)
        for digest, row in selected.items():
            if checked.wheels[row["filename"]] != digest or checked.blob(digest) != earlier.blob(digest):
                raise ValueError("Recovered entry is not the same library object")
    return dict(outcome, recorded=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--historical-catalog", type=Path, required=True)
    parser.add_argument("--historical-sha256", required=True)
    parser.add_argument("--lock", required=True)
    parser.add_argument("--python", required=True)
    parser.add_argument("--wheel-sha256", action="append", required=True)
    parser.add_argument("--min-free-bytes", type=int, required=True)
    parser.add_argument("--record", action="store_true", help="Append an immutable local view after all checks")
    args = parser.parse_args()
    try:
        result = recover(build.ROOT, args.commit, args.material_catalog, args.catalog_sha256,
                         args.historical_catalog, args.historical_sha256, args.lock, args.python,
                         args.wheel_sha256, args.min_free_bytes, record=args.record)
    except (OSError, KeyError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
