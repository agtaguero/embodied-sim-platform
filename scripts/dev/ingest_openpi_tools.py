"""Review an approved subset of the OpenPI backend wheel lock and optionally append the verified files."""

import argparse
import csv
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from zipfile import BadZipFile
import zlib

from packaging.utils import parse_wheel_filename

from . import check_openpi_materials as openpi, fetch_candidate_wheels as fetch, ingest_candidate_wheels as intake
from . import check_candidate_wheels as wheels, ingest_image_materials as materials, plan_image_updates as updates
from .image_materials import MaterialCatalog


ROLES = [openpi.BASE_ROLE, openpi.FORK_ROLE]


def review(store, raw, approved, approval, stage):
    """The commit decides the allowed names, URLs, sizes and SHA-256 values. Receipts bind selected transfers."""
    def read(_):
        return raw

    tools = openpi.build_tool_inputs(read)
    plan = {"scope": "missing-pinned-python-files",
            "files": [dict(row, roles=ROLES, indexed_size=True) for row in tools.values()]}
    rows = fetch.approved_rows(plan, approved)
    if any(sorted(row["roles"].split()) != ROLES for row in rows):
        raise ValueError("OpenPI backend approval lists an unexpected role")
    pending, archived = fetch.pending(stage, rows, approval, catalog=store)
    if pending:
        raise ValueError("Incomplete OpenPI backend wheel batch")
    current = openpi.build_toolchain(store, True, read=read)
    if current["metadata_conflicts"]:
        raise ValueError("Conflicting archived OpenPI build tool metadata")
    versions = current["versions"]
    additions, verified = [], {}
    for row in rows:
        filename = row["filename"]
        path = archived.get(filename, stage / filename)
        verified[filename] = intake.verify_records(path, filename)
        if filename in current["tag_matched_wheels"]:
            continue
        materials.wheel_tags(filename, path)
        name = parse_wheel_filename(filename)[0]
        info = wheels.wheel_metadata(filename, path)
        conflicts = list(wheels.base_conflicts(name, info, versions, openpi.ENV, extras=dict.fromkeys(versions, ())))
        if conflicts:
            raise ValueError("Conflicting OpenPI build tool metadata: " + name)
        additions.append(row)
    return additions, {"catalog_sha256": store.checksum, "tool_lock_sha256": sha256(raw).hexdigest(),
                       "roles": ROLES, "approved_sha256": approval, "verified": verified,
                       "append_bytes": sum(r["bytes"] for r in additions), "from_catalog": len(archived),
                       "reused": len(rows) - len(additions), "installed": False, "built": False, "extension": None}


def run(options):
    root = openpi.build.ROOT
    commit = updates.revision(root, options.commit)
    raw = updates.git(root, "cat-file", "blob", commit + ":" + updates.OPENPI_BUILD_TOOLS)
    manifest = options.material_catalog.absolute()
    store = MaterialCatalog(manifest, options.catalog_sha256, None)
    path, approval = options.approval
    approved = fetch.reviewed(Path(path), approval)
    with fetch.reserve(options.stage):
        additions, result = review(store, raw, approved, approval, options.stage)
        result["source_commit"] = commit
        if options.append_bytes is not None:
            if (options.append_bytes != result["append_bytes"] or options.min_free_bytes is None
                    or options.min_free_bytes < 0):
                raise ValueError("Require exact new tool bytes and a nonnegative free space reserve")
            if additions:
                result["extension"] = intake.append(manifest, store, result, options.stage, additions,
                                                    options.min_free_bytes)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--commit", default="HEAD")
    parser.add_argument("--material-catalog", type=Path, required=True)
    parser.add_argument("--catalog-sha256", required=True)
    parser.add_argument("--approval", nargs=2, required=True, metavar=("CSV", "SHA256"))
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--append-bytes", type=int)
    parser.add_argument("--min-free-bytes", type=int)
    try:
        result = run(parser.parse_args(argv))
    except (ValueError, OSError, KeyError, TypeError, AttributeError, csv.Error, EOFError, BadZipFile,
            NotImplementedError, subprocess.SubprocessError, zlib.error) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
