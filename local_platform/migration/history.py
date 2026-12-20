"""Read-only retired attempts and capacity history across SQLite recovery cycles."""

import json
import os
from pathlib import Path
import re
from uuid import UUID

from local_platform.persistence.freeze import ordinary_path, sync_directory
from .files import stream_digest


HISTORY = {"cluster": "cluster-attempts.sqlite3", "capacity": "execution-capacity.sqlite3"}
LEGACY = "sim-platform-domain-snapshot.v1"
RETAINED = "sim-platform-domain-snapshot.v2"
ARCHIVE = "migration-history"
MARKER = "migration-history-source.json"


def _parent(source, checksum):
    if (not isinstance(source, str) or str(UUID(source)) != source
            or not isinstance(checksum, str) or not re.fullmatch("[0-9a-f]{64}", checksum)):
        raise ValueError("Invalid previous history source or snapshot digest")
    return {"source_id": source, "snapshot_sha256": checksum}


def parent(manifest):
    if manifest is None:
        return None
    return _parent(manifest["source_id"], manifest["sha256"])


def _entries(source, history, prefix):
    for domain, row in history.items():
        expected = prefix + domain + "-history.jsonl"
        if (domain not in HISTORY or row["source"] != HISTORY[domain] or row["snapshot"] != expected
                or not re.fullmatch("[0-9a-f]{64}", row["sha256"])
                or any(type(row[k]) is not int or row[k] < 0 for k in ("bytes", "count"))):
            raise ValueError("Unexpected historical collection")
        yield source, domain, row


def entries(manifest):
    """Keep original source IDs. A recovered SQLite controller can reuse the same collection keys."""
    try:
        yield from _streams(manifest)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid history inventory") from exc


def _streams(manifest):
    active = manifest["source_id"]
    yield from _entries(active, manifest["history"], "")
    previous = manifest.get("retained_history")
    if manifest["schema"] == LEGACY and not {"retained_history", "history_parent"}.intersection(manifest):
        return
    if manifest["schema"] != RETAINED or not isinstance(previous, dict) or not previous or active in previous:
        raise ValueError("Invalid retained history or migration schema")
    origin = manifest["history_parent"]
    if _parent(origin["source_id"], origin["snapshot_sha256"]) != origin:
        raise ValueError("Invalid retained history parent")
    pinned = previous.get(origin["source_id"])
    if origin["source_id"] == active or (pinned is not None and pinned["snapshot_sha256"] != origin["snapshot_sha256"]):
        raise ValueError("Invalid retained history parent")
    for source, group in sorted(previous.items()):
        _parent(source, group["snapshot_sha256"])
        if not group["history"] or set(group) != {"snapshot_sha256", "history"}:
            raise ValueError("Empty retained history group")
        yield from _entries(source, group["history"], source + "-")


def _copy(source, destination, row):
    path = ordinary_path(source)
    if not path.is_file() or path.stat().st_size != row["bytes"]:
        raise ValueError("Historical snapshot bytes changed or missing")
    with destination.open("xb") as output:
        copied = stream_digest(path, output)
        if copied != (row["sha256"], row["bytes"]):
            raise ValueError("Historical snapshot bytes changed")
        output.flush()
        os.fsync(output.fileno())


def preserve(vault, root, manifest):
    """Archive previous evidence separately. Never recreate a live lease, callback or credential."""
    from .snapshot import write_document

    rows = list(entries(manifest))
    if not any(row["count"] for _, _, row in rows):
        return False
    archive = root / ARCHIVE
    archive.mkdir()
    for _, _, row in rows:
        _copy(vault / row["snapshot"], archive / row["snapshot"], row)
    sync_directory(archive)
    write_document(root / MARKER, parent(manifest))
    sync_directory(root)
    return True


def select(root, history_from):
    """Use the separately pinned original manifest, not an unanchored JSONL file or a new receipt."""
    from .snapshot import read_manifest

    archive, marker = ordinary_path(root / ARCHIVE), ordinary_path(root / MARKER)
    if not history_from:
        if archive.exists() or marker.exists():
            raise ValueError("Recovered history requires --history-from VAULT SNAPSHOT_SHA256")
        return None
    vault, checksum = history_from
    path = ordinary_path(Path(vault), strict=True)
    if path == root or root in path.parents or path in root.parents:
        raise ValueError("Select a separate original migration vault")
    prior = read_manifest(path)
    if prior["sha256"] != checksum:
        raise ValueError("Previous snapshot digest differs from the independent history pin")
    expected = parent(prior)
    if marker.exists() and (not marker.is_file() or json.loads(marker.read_bytes()) != expected):
        raise ValueError("Restored history belongs to a different migration source")
    rows = list(entries(prior))
    if (not any(row["count"] for _, _, row in rows) or not archive.is_dir()
            or {p.name for p in archive.iterdir()} != {r["snapshot"] for _, _, r in rows}):
        raise ValueError("Recovered history inventory differs from the previous snapshot")
    return prior


def carry(root, vault, prior):
    """Copy each stream once. Earlier source groups remain flat on further reversals."""
    groups = {}
    for source, domain, record in entries(prior):
        digest = (prior["sha256"] if source == prior["source_id"]
                  else prior["retained_history"][source]["snapshot_sha256"])
        group = groups.setdefault(source, {"snapshot_sha256": digest, "history": {}})
        name = f"{source}-{domain}-history.jsonl"
        _copy(root / ARCHIVE / record["snapshot"], vault / name, record)
        group["history"][domain] = dict(record, snapshot=name)
    return groups
