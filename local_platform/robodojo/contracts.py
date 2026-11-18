"""Small, engine-independent contracts for the RoboDojo bridge."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

SOURCE_REVISION = "f57e1633ffed59761bc8e568cfe7530c4b33381c"
ASSET_REVISION = "63fcc045f2e974902eb7800d29de48004cf86016"
ASSET_REPOSITORY = "RoboDojo-Benchmark/RoboDojo"
PROTOCOL_ID = "robodojo-simulation42.v1"
DEFAULT_PROTOCOL = "robodojo-simulation42.v2"
INVENTORY_SCHEMA = "robodojo-layout-inventory.v1"
MAX_JSON_BYTES = 16 * 1024**2
MAX_LAYOUT_BYTES = 4 * 1024**2
ROOT = Path(__file__).resolve().parents[2]
SPEC = ROOT / "config/runtime-specs/robodojo"


def encode(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def sealed(value: dict) -> dict:
    if "sha256" in value:
        raise ValueError("Content already has a digest")
    return {**value, "sha256": digest(value)}


def verify_seal(value: dict, label="Content") -> None:
    if not isinstance(value, dict) or value.get("sha256") != digest({k: v for k, v in value.items() if k != "sha256"}):
        raise ValueError(f"{label} digest differs")


def sha256_string(value, label="SHA256") -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise ValueError(f"{label} must be a SHA256")
    return value


def integer(value, label, minimum=0, maximum=2**31 - 1):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{label} must be an integer in [{minimum},{maximum}]")
    return value


def relative_path(value: str) -> str:
    if (not isinstance(value, str) or not value or "\\" in value
            or PurePosixPath(value).is_absolute() or any(p in {"", ".", ".."} for p in value.split("/"))):
        raise ValueError("Expected a confined relative POSIX path")
    return value


def regular_bytes(path: Path, *, limit=MAX_JSON_BYTES) -> bytes:
    path = Path(path)
    if path.is_symlink():
        raise ValueError("Evidence file must not be a symlink")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_size > limit:
            raise ValueError("Evidence must be a bounded regular file")
        data = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
    if len(data) > limit or (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError("Evidence file changed while reading")
    return data


def read_json(path: Path, *, limit=MAX_JSON_BYTES):
    def reject(value):
        raise ValueError(f"Non-finite JSON constant: {value}")
    return json.loads(regular_bytes(path, limit=limit), parse_constant=reject)


def task_record(configuration_id: str) -> dict:
    catalog = read_json(SPEC / "tasks.json")
    if catalog["source_revision"] != SOURCE_REVISION or catalog["expected_cases"] != 6300:
        raise ValueError("Task catalog pin or complete denominator differs")
    matches = [row for row in catalog["tasks"] if row["configuration_id"] == configuration_id]
    if len(matches) != 1:
        raise ValueError("Unknown RoboDojo task configuration")
    return matches[0]
