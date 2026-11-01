"""Read reviewed repository source definitions without probing their data files."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from copy import deepcopy

from .models import CustomSource, FileClaim

ROOT = Path(__file__).resolve().parents[2]
FILES = {
    "official-sources.json": "generation-official-sources.v1",
    "libero-suite-sources.json": "generation-official-sources.v1",
    "libero-official-registry.json": "generation-libero-registry.v1",
    "robocasa-sources.json": "robocasa-official-sources.v1",
    "robocasa-registry-sources.json": "robocasa-source-registry.v1",
}
PUBLISHERS = {"libero": "LIBERO", "maniskill": "ManiSkill", "robocasa": "RoboCasa"}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


class OfficialSourceRegistry:
    def __init__(self, root=None):
        self.root = Path(root) if root is not None else ROOT
        self.items = {}
        self.definitions = {}
        existing = []
        for filename, schema in FILES.items():
            path = self.root / "config" / "generation" / filename
            raw = path.read_bytes()
            if len(raw) > 8 * 1024**2:
                raise ValueError("Official source registry exceeds its bounded size")
            value = json.loads(raw)
            if value.get("schema_version") != schema:
                raise ValueError("Unsupported official source registry: " + filename)
            for entry in value.get("sources", value.get("entries", [])):
                if "existing_binding" in entry:
                    existing.append(entry["existing_binding"]["source_id"])
                    continue
                source = entry.get("source", entry)
                source_id = source["id"]
                if not isinstance(source_id, str) or not 1 <= len(source_id) <= 160:
                    raise ValueError("Invalid official source identifier")
                benchmark = source["benchmark_id"]
                if benchmark not in PUBLISHERS:
                    raise ValueError("Unsupported official publisher")
                archive = source["archive"]
                if archive not in {"hdf5", "zip", "tar"}:
                    raise ValueError("Unsupported official source archive")
                file = FileClaim(path="source." + archive, sha256=source["sha256"],
                                 size_bytes=source["size_bytes"], format=archive).model_dump()
                metadata = CustomSource(publisher=PUBLISHERS[benchmark], source_url=source["url"],
                    release_revision=source.get("source_revision"), benchmark_id=benchmark,
                    task_ids=[source["task_id"]], robot_ids=[source["robot_id"]],
                    control_modes=[source["control_mode"]])
                normalized = {"id": source_id, "name": source_id,
                    "benchmark_id": benchmark, "task_ids": metadata.task_ids,
                    "robot_ids": metadata.robot_ids, "control_modes": metadata.control_modes,
                    "release_revision": metadata.release_revision, "publisher": metadata.publisher,
                    "source_url": metadata.source_url, "files": [file],
                    "declared_purposes": [], "declared_split": None,
                    "evidence": {"kind": "REPOSITORY_REVIEWED_SOURCE",
                        "registry_path": "config/generation/" + filename,
                        "source_record_sha256": digest(source),
                        "registry_sha256": hashlib.sha256(raw).hexdigest()},
                    "availability": "REGISTERED", "integrity": "NOT_CHECKED"}
                if source_id in self.items and self.items[source_id] != normalized:
                    raise ValueError("Conflicting official source identifier")
                self.items[source_id] = normalized
                self.definitions[source_id] = deepcopy(source)
        if any(source_id not in self.items for source_id in existing):
            raise ValueError("Official registry references a missing source binding")

    def list(self):
        return {"items": [deepcopy(self.items[key]) for key in sorted(self.items)], "total": len(self.items)}

    def get(self, source_id):
        value = self.items.get(source_id)
        return deepcopy(value) if value is not None else None

    def definition(self, source_id):
        """Server-owned fixed bytes and member map; never populated from API inputs."""
        return deepcopy(self.definitions[source_id])
