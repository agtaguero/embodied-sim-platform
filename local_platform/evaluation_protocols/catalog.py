"""Read bounded, pinned protocol evidence without importing simulation packages.

Descriptors are versioned independently from existing execution identities. A
matching source file is evidence about those bytes, never runtime admission.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path, PurePosixPath

CATALOG_DIRECTORY = Path(__file__).resolve().parents[2] / "config/evaluation-protocols"
MAX_DESCRIPTOR_BYTES = 1_000_000
MAX_SOURCE_BYTES = 2_000_000


class ProtocolError(ValueError):
    """Invalid protocol identity, selection, or frozen plan."""


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                    ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def _relative_path(value: str) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ProtocolError("Evidence paths must be relative POSIX paths")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in value.split("/")):
        raise ProtocolError("Evidence path leaves its source root")
    return value


def _read_json(path: Path):
    with path.open("rb") as stream:
        data = stream.read(MAX_DESCRIPTOR_BYTES + 1)
    if len(data) > MAX_DESCRIPTOR_BYTES:
        raise ProtocolError("Protocol descriptor exceeds the bounded metadata limit")
    try:
        return data, json.loads(data)
    except (UnicodeError, ValueError) as exc:
        raise ProtocolError("Invalid protocol descriptor JSON") from exc


def _index() -> list[dict]:
    _, index = _read_json(CATALOG_DIRECTORY / "index.json")
    if not isinstance(index, dict) or index.get("schema_version") != 1 or not isinstance(index.get("protocols"), list):
        raise ProtocolError("Unsupported protocol catalog schema")
    records = index["protocols"]
    if any(not isinstance(item, dict) or not isinstance(item.get("id"), str) for item in records):
        raise ProtocolError("Invalid protocol index entry")
    ids = [item["id"] for item in records]
    if len(set(ids)) != len(ids):
        raise ProtocolError("Duplicate protocol IDs")
    return records


def _validate(protocol: dict) -> None:
    if not isinstance(protocol, dict) or type(protocol.get("schema_version")) is not int or protocol["schema_version"] != 1:
        raise ProtocolError("Unsupported protocol schema")
    version = protocol.get("version")
    if type(version) is not int or version < 1 or not protocol.get("id", "").endswith(f".v{version}"):
        raise ProtocolError("Protocol ID must bind its positive version number")
    if protocol.get("executable") is not False:
        raise ProtocolError("A metadata descriptor cannot grant execution")
    configs = protocol.get("configurations")
    if not isinstance(configs, list) or not configs:
        raise ProtocolError("Protocol configurations are required")
    ids = [item["id"] for item in configs]
    if any(not isinstance(value, str) or not value or len(value) > 240 for value in ids):
        raise ProtocolError("Invalid configuration ID")
    if len(set(ids)) != len(ids):
        raise ProtocolError("Duplicate configuration IDs")
    defaults = protocol["defaults"]
    count = 0
    for item in configs:
        episodes = item.get("episodes", defaults["episodes"])
        seeds = item.get("eval_seeds", defaults["eval_seeds"])
        if (type(episodes) is not int or not 1 <= episodes <= 10_000 or not isinstance(seeds, list)
                or not seeds or any(seed is not None and (type(seed) is not int or not 0 <= seed <= 2**31 - 1) for seed in seeds)
                or (None in seeds and seeds != [None]) or len(set(seeds)) != len(seeds)):
            raise ProtocolError("Invalid reference case dimensions")
        count += episodes * len(seeds)
    if (count != protocol["expected_cases"] or len(configs) != protocol["expected_configurations"]
            or len({item["task_id"] for item in configs}) != protocol["expected_base_tasks"]):
        raise ProtocolError("Reference coverage count differs from configuration dimensions")
    source_ids = [item["id"] for item in protocol["sources"]]
    if len(set(source_ids)) != len(source_ids):
        raise ProtocolError("Duplicate source IDs")
    for source in protocol["sources"]:
        if not re.fullmatch(r"[0-9a-f]{40}", source["revision"]):
            raise ProtocolError("Protocol source must pin a complete Git revision")
        for item in source["files"]:
            _relative_path(item["path"])
            if not re.fullmatch(r"[0-9a-f]{64}", item["sha256"]):
                raise ProtocolError("Protocol source file needs a SHA256 identity")


def get_protocol(protocol_id: str, *, expected_sha256: str | None = None) -> dict:
    entry = next((item for item in _index() if item["id"] == protocol_id), None)
    if entry is None:
        raise ProtocolError("Unknown versioned protocol")
    filename = _relative_path(entry["file"])
    if "/" in filename:
        raise ProtocolError("Protocol descriptors must be catalog-local files")
    path = CATALOG_DIRECTORY / filename
    if path.resolve().parent != CATALOG_DIRECTORY.resolve():
        raise ProtocolError("Protocol descriptor leaves the catalog directory")
    raw, protocol = _read_json(path)
    if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
        raise ProtocolError("Pinned protocol descriptor bytes changed")
    if protocol.get("id") != protocol_id:
        raise ProtocolError("Protocol ID differs from catalog entry")
    _validate(protocol)
    protocol["sha256"] = digest(protocol)
    if expected_sha256 is not None and protocol["sha256"] != expected_sha256:
        raise ProtocolError("Protocol version content differs from its frozen binding")
    return protocol


def protocol_retired(protocol_id: str) -> bool:
    return any(entry["id"] == protocol_id and entry.get("retired", False) for entry in _index())


def list_protocols() -> list[dict]:
    """Only inspect the tiny checked-in metadata catalog, never installed runtimes."""
    result = []
    for entry in _index():
        if entry.get("retired"):
            continue
        protocol = get_protocol(entry["id"])
        result.append({key: copy.deepcopy(protocol[key]) for key in (
            "id", "version", "benchmark_id", "name", "sha256", "scope_basis", "executable",
            "expected_base_tasks", "expected_configurations", "expected_cases", "blockers")})
    return result


def _evidence_files(protocol: dict, include_task_files: bool):
    for source in protocol["sources"]:
        for item in source["files"]:
            yield source["id"], {"path": item["path"], "algorithm": "sha256", "expected": item["sha256"]}
    if not include_task_files:
        return
    for config in protocol["configurations"]:
        for key in ("initial_states", "task_definition"):
            if key in config:
                item = config[key]
                yield protocol["benchmark_id"], {"path": item["path"], "algorithm": "sha256",
                                                  "expected": item["sha256"]}
        for prefix in ("source", "config"):
            if prefix + "_git_blob_sha1" in config:
                yield protocol["benchmark_id"], {"path": config[prefix + "_path"], "algorithm": "git_blob_sha1",
                                                  "expected": config[prefix + "_git_blob_sha1"]}


def inspect_sources(protocol_id: str, source_roots: dict[str, str | Path], *,
                    include_task_files: bool = False, expected_sha256: str | None = None) -> dict:
    """Explicit, bounded file reads. Does not import, spawn, clone, or scan trees.

    Root mappings are caller-supplied local storage bindings, never protocol
    identity. Git HEAD, assets, native execution and class exports are not proven
    by this check. Missing evidence remains visible without removing cases.
    """
    protocol = get_protocol(protocol_id, expected_sha256=expected_sha256)
    known = {source["id"] for source in protocol["sources"]}
    if set(source_roots) - known:
        raise ProtocolError("Unknown protocol source root")
    records = []
    seen = set()
    for source_id, item in _evidence_files(protocol, include_task_files):
        _relative_path(item["path"])
        key = (source_id, item["path"], item["algorithm"], item["expected"])
        if key in seen:
            continue
        seen.add(key)
        record = dict(item, source_id=source_id, status="missing_root", actual=None)
        if source_id in source_roots:
            try:
                root = Path(source_roots[source_id]).resolve()
                path = (root / item["path"]).resolve()
                if not path.is_relative_to(root):
                    record["status"] = "outside_root"
                else:
                    if not path.is_file():
                        record["status"] = "missing_file"
                    elif path.stat().st_size > MAX_SOURCE_BYTES:
                        record["status"] = "too_large"
                    else:
                        with path.open("rb") as stream:
                            data = stream.read(MAX_SOURCE_BYTES + 1)
                        if len(data) > MAX_SOURCE_BYTES:
                            record["status"] = "too_large"
                        else:
                            actual = (hashlib.sha256(data).hexdigest() if item["algorithm"] == "sha256"
                                      else hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest())
                            record.update(actual=actual, status="matched" if actual == item["expected"] else "mismatch")
            except (OSError, RuntimeError):
                record["status"] = "unreadable"
        records.append(record)
    return {"protocol_id": protocol_id, "protocol_sha256": protocol["sha256"], "files": records,
            "all_listed_files_match": all(item["status"] == "matched" for item in records),
            "executable": False, "scope": "listed source bytes only; no runtime or official execution admission"}
