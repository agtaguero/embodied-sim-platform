"""Freeze the complete native candidate queue, without claiming layout validity."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

from .contracts import (ASSET_REPOSITORY, ASSET_REVISION, INVENTORY_SCHEMA, MAX_LAYOUT_BYTES,
                        SOURCE_REVISION, integer, regular_bytes, relative_path, sealed,
                        sha256_string, task_record, verify_seal)


def _file_record(path: Path, relative: str, layout_id: int) -> dict:
    data = regular_bytes(path, limit=MAX_LAYOUT_BYTES)
    # Parse too: a hash alone does not establish usable layout input.
    def reject(value):
        raise ValueError(f"Non-finite JSON layout constant: {value}")
    layout = json.loads(data, parse_constant=reject)
    if not isinstance(layout, dict) or not layout:
        raise ValueError("Layout JSON must be a nonempty object")
    return {"layout_id": layout_id, "filename_suffix": int(path.stem.rsplit("_", 1)[-1]),
            "relative_path": relative, "sha256": hashlib.sha256(data).hexdigest(),
            "content_git_blob_sha1": hashlib.sha1(b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest(),
            "size_bytes": len(data)}


def _scan(assets_path, configuration_id, eval_seed):
    task_record(configuration_id)
    integer(eval_seed, "eval_seed", 0, 2)
    root = Path(assets_path).resolve(strict=True)
    directory = root / "Eval_Layout/RoboDojo/arx_x5" / str(eval_seed)
    if not directory.resolve(strict=True).is_relative_to(root):
        raise ValueError("Layout directory escapes the asset root")
    pattern = re.compile(rf"{re.escape(configuration_id)}_\d+\.json")
    paths = sorted((p for p in directory.iterdir() if pattern.fullmatch(p.name)),
                   key=lambda p: int(p.stem.rsplit("_", 1)[-1]))
    suffixes = [int(p.stem.rsplit("_", 1)[-1]) for p in paths]
    if len(suffixes) != len(set(suffixes)):
        raise ValueError("Duplicate numeric layout suffix makes native ordering ambiguous")
    if not paths:
        raise ValueError("No native layout candidates exist")
    if len(paths) > 10000:
        raise ValueError("Candidate queue exceeds its bounded metadata budget")
    return [_file_record(p, "Assets/" + p.relative_to(root).as_posix(), i) for i, p in enumerate(paths)]


def freeze_layout_inventory(assets_path, configuration_id: str, eval_seed: int, *,
                            expected_files: dict | None = None) -> dict:
    """Bind sorted local files to a caller-verified fixed-HF inventory.

    expected_files is the COMPLETE remote inventory (or its exact task/seed
    subset), keyed by Assets/... paths, with size_bytes and sha256, lfs_sha256,
    and/or git_blob_sha1. For LFS entries git_blob_sha1 identifies the POINTER,
    and is retained as remote metadata, never compared with hydrated bytes.
    Omitting expected_files permits inspection, never native execution.
    """
    candidates = _scan(assets_path, configuration_id, eval_seed)
    proof = None
    if expected_files is not None:
        if not isinstance(expected_files, dict):
            raise ValueError("Expected remote files must be a mapping")
        prefix = f"Assets/Eval_Layout/RoboDojo/arx_x5/{eval_seed}/"
        pattern = re.compile(rf"{re.escape(configuration_id)}_\d+\.json")
        selected = {name: entry for name, entry in expected_files.items()
                    if isinstance(name, str) and name.startswith(prefix)
                    and pattern.fullmatch(name[len(prefix):])}
        if set(selected) != {c["relative_path"] for c in candidates}:
            raise ValueError("Local candidate set differs from the complete pinned remote queue")
        proof = {}
        for row in candidates:
            path = relative_path(row["relative_path"])
            expected = selected[path]
            if not isinstance(expected, dict) or expected.get("size_bytes") != row["size_bytes"]:
                raise ValueError("Remote layout size differs")
            keys = [k for k in ("sha256", "lfs_sha256", "git_blob_sha1") if expected.get(k) is not None]
            for key in ("sha256", "lfs_sha256"):
                if key in keys:
                    sha256_string(expected[key], key)
            if "git_blob_sha1" in keys and not re.fullmatch(r"[0-9a-f]{40}", expected["git_blob_sha1"]):
                raise ValueError("Remote Git blob identity must be a SHA1")
            mismatch = any(expected[k] != row["sha256"] for k in ("sha256", "lfs_sha256") if k in keys)
            if "git_blob_sha1" in keys and "lfs_sha256" not in keys:
                mismatch |= expected["git_blob_sha1"] != row["content_git_blob_sha1"]
            if not keys or mismatch:
                raise ValueError("Layout bytes differ from pinned remote file identity")
            proof[path] = {k: expected[k] for k in ["size_bytes", *keys]}
    return sealed({"schema_version": INVENTORY_SCHEMA, "source_revision": SOURCE_REVISION,
                   "asset_repository": ASSET_REPOSITORY, "asset_revision": ASSET_REVISION,
                   "configuration_id": configuration_id, "layout_config_name": "arx_x5", "eval_seed": eval_seed,
                   "sort_rule": "numeric_filename_suffix_then_zero_based_index",
                   "provenance": "verified_remote_inventory" if proof is not None else "local_bytes_unverified",
                   "remote_files": proof, "candidates": candidates,
                   "native_validity": "unverified_until_native_attempt"})


def verify_layout_inventory(inventory: dict, assets_path, *, require_remote=True) -> None:
    verify_seal(inventory, "Layout inventory")
    if inventory.get("schema_version") != INVENTORY_SCHEMA:
        raise ValueError("Unknown layout inventory schema")
    if require_remote and inventory.get("provenance") != "verified_remote_inventory":
        raise ValueError("Native execution requires a verified remote candidate inventory")
    expected = freeze_layout_inventory(assets_path, inventory["configuration_id"], inventory["eval_seed"],
                                       expected_files=inventory.get("remote_files"))
    if expected != inventory:
        raise ValueError("Frozen layout inventory differs from current native candidate queue")


def select_candidate(inventory: dict, layout_id: int) -> dict:
    verify_seal(inventory, "Layout inventory")
    integer(layout_id, "candidate_layout_id", 0, len(inventory["candidates"]) - 1)
    row = inventory["candidates"][layout_id]
    if row["layout_id"] != layout_id:
        raise ValueError("Layout index differs from the frozen candidate order")
    return dict(row)
