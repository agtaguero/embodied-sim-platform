"""Verified local asset snapshots for explicitly identified native task ports."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import xml.etree.ElementTree as ET


def read_manifest(directory, expected_sha256=None):
    directory = Path(directory).resolve(strict=True)
    raw = (directory / "manifest.json").read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if expected_sha256 is not None and digest != expected_sha256:
        raise ValueError("Native task asset manifest differs from frozen plan")
    value = json.loads(raw)
    if value.get("schema_version") != "maniskill-native-port-assets.v1":
        raise ValueError("Unsupported native task asset manifest")
    if value.get("task_id") != "PushCube-v1" or value.get("robot_id") != "panda":
        raise ValueError("Native task asset binding differs")
    if value.get("source_version") != "3.0.1":
        raise ValueError("Native task assets require pinned ManiSkill 3.0.1")
    files = value.get("files")
    if not isinstance(files, dict) or not 2 <= len(files) <= 256:
        raise ValueError("Invalid native task asset file list")
    for name, checksum in files.items():
        if not isinstance(name, str) or Path(name).name != name or name.startswith("."):
            raise ValueError("Native task asset path is not a local filename")
        path = directory / name
        if path.is_symlink() or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            raise ValueError("Native task asset file differs: " + name)
    if not {"panda.urdf", "panda.srdf"} <= files.keys():
        raise ValueError("Native task robot descriptions are missing")
    # Every XML/visual reference must resolve to a hash-checked snapshot member.
    for mesh in ET.parse(directory / "panda.urdf").getroot().findall(".//mesh"):
        if mesh.get("filename") not in files:
            raise ValueError("Native robot mesh is outside the verified snapshot")
    for field in ("robot_visuals", "table_visuals"):
        entries = value.get(field)
        if not isinstance(entries, list) or not entries or len(entries) > 128:
            raise ValueError("Invalid native visual list")
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("mesh") not in files:
                raise ValueError("Native visual mesh is outside the verified snapshot")
            if entry.get("texture") is not None and entry["texture"] not in files:
                raise ValueError("Native visual texture is outside the verified snapshot")
    return value, digest
