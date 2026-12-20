"""Compare two anchored migration manifests. Never read payloads, freeze a root or authorize a cutover."""

import argparse
import json
from pathlib import Path
import re
from uuid import UUID

from local_platform.migration.artifacts import snapshot_files
from local_platform.migration.files import generation_document
from local_platform.migration.history import entries
from local_platform.migration.snapshot import read_manifest
from local_platform.persistence.domain import DOMAIN_FILES
from local_platform.persistence.file_paths import FILE_ROOTS, private_file
from scripts.dev.plan_workstation_storage import file_sizes


def _identity(row, *fields):
    digest = row["sha256"]
    values = tuple(row[key] for key in fields)
    if (not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)
            or any(type(x) is not int or x < 0 for x in values)):
        raise ValueError("Invalid migration digest, byte size or row count")
    return (digest, *values)


def _load(directory, expected):
    path = directory.absolute() / "snapshot.json"
    if path.resolve() != path or not path.is_file():
        raise ValueError("Use an ordinary snapshot.json in each vault")
    body = read_manifest(path.parent)
    if body["sha256"] != expected:
        raise ValueError("Snapshot differs from the independently recorded snapshot digest")
    commit = body.get("source_commit")
    try:
        source = str(UUID(str(body["source_id"])))
    except ValueError as exc:
        raise ValueError("Invalid snapshot source identity") from exc
    if (source != body["source_id"]
            or (commit is not None and (not isinstance(commit, str) or not re.fullmatch("[0-9a-f]{40}", commit)))):
        raise ValueError("Invalid snapshot source identity")
    if not all(isinstance(body[key], str) and body[key] for key in ("tool_version", "sqlite_version")):
        raise ValueError("Invalid snapshot tool or SQLite version")
    if not isinstance(body["files"], list):
        raise ValueError("Missing snapshot file inventory")
    try:
        files = snapshot_files(body)
    except ValueError as exc:
        raise ValueError("Invalid or duplicate snapshot file entry") from exc
    for name, row in files.items():
        if any(part.startswith(".") or private_file(part) for part in name.split("/")):
            raise ValueError("Private path in migration inventory")
        if row["kind"] == "artifact" and any(name.startswith(root + "/") for root in FILE_ROOTS):
            continue
        if row["kind"] == "document" and generation_document(name):
            continue
        raise ValueError("Invalid path or file kind in migration inventory")

    tables, databases, histories = {}, {}, {}
    for domain, db in body["databases"].items():
        if (domain not in DOMAIN_FILES or db["source"] != DOMAIN_FILES[domain]
                or db["snapshot"] != "databases/" + domain + ".sqlite3"):
            raise ValueError("Unexpected database mapping")
        databases[domain] = _identity(db, "bytes")
        for name, row in db["tables"].items():
            tables[domain + "." + name] = _identity(row, "count")
    history_rows = retained = 0
    for origin, domain, log in entries(body):
        histories.setdefault(domain, []).append((origin if origin != source else None, _identity(log, "bytes", "count")))
        history_rows += log["count"]
        if origin != source:
            retained += log["count"]

    objects = {v["sha256"]: v["bytes"] for v in files.values()}
    summary = {
        "snapshot_sha256": expected, "source_commit": commit,
        "tool_version": body["tool_version"], "sqlite_version": body["sqlite_version"],
        "database_bytes": sum(size for _, size in databases.values()),
        "tables": len(tables), "rows": sum(count for _, count in tables.values()),
        "history_rows": history_rows, "retained_history_rows": retained,
        **file_sizes(files),
    }
    return {"source": body["source_id"], "summary": summary, "databases": databases, "tables": tables,
            "history": histories, "files": files, "objects": objects}


def _changes(old, new):
    return {
        "added": sorted(new.keys() - old.keys()),
        "removed": sorted(old.keys() - new.keys()),
        "changed": sorted(k for k in old.keys() & new.keys() if old[k] != new[k]),
    }


def compare(before, before_digest, after, after_digest, *, include_paths=False):
    old, new = _load(before, before_digest), _load(after, after_digest)
    existing, incoming = old["objects"], new["objects"]
    if any(existing[d] != incoming[d] for d in existing.keys() & incoming.keys()):
        raise ValueError("Conflicting sizes for the same object across migration snapshots")
    added = incoming.keys() - existing.keys()
    removed = existing.keys() - incoming.keys()
    changes = _changes(old["files"], new["files"])
    result = {
        "schema": "sim-platform-migration-comparison.v1",
        "payloads_verified": False, "same_source_id": old["source"] == new["source"],
        "same_snapshot": before_digest == after_digest,
        "before": old["summary"], "after": new["summary"],
        "paths": {k: len(v) for k, v in changes.items()},
        "added_objects": len(added),
        "added_object_bytes": sum(incoming[d] for d in added),
        "removed_objects": len(removed),
        "removed_object_bytes": sum(existing[d] for d in removed),
    }
    for section in ("databases", "history", "tables"):
        result[section] = _changes(old[section], new[section])
    if include_paths:
        result["path_details"] = changes
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for side in ("before", "after"):
        parser.add_argument("--" + side, type=Path, required=True, help="Vault containing snapshot.json")
        parser.add_argument("--" + side + "-digest", required=True,
                            help="Independently recorded logical snapshot_sha256, not the JSON file checksum")
    parser.add_argument("--include-paths", action="store_true", help="Print private added, removed and changed paths")
    args = parser.parse_args()
    try:
        result = compare(args.before, args.before_digest, args.after, args.after_digest,
                         include_paths=args.include_paths)
    except (KeyError, AttributeError, TypeError, ValueError, OSError, RuntimeError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["same_snapshot"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
