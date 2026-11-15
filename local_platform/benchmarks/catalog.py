"""Versioned task manifests; safe to read without importing native engines."""
from __future__ import annotations

import functools
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ACTIVE_BENCHMARKS = ("robocasa", "libero", "robotwin", "maniskill", "simpler")
RETIRED_BENCHMARKS = frozenset({"classic-control", "mujoco", "robosuite", "physics-lab", "isaaclab"})


@functools.lru_cache(maxsize=32)
def _read(path: str, modified: int) -> dict:
    data = json.loads(Path(path).read_text())
    tasks = data["tasks"]
    if not isinstance(tasks, list) or not tasks:
        raise ValueError("Task manifest must contain native tasks")
    identifiers = [task["id"] for task in tasks]
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("Duplicate task IDs in benchmark manifest")
    if any(not isinstance(identifier, str) or not identifier or len(identifier) > 240 for identifier in identifiers):
        raise ValueError("Invalid task ID in benchmark manifest")
    return data


def manifest(benchmark_id: str) -> dict:
    if benchmark_id not in ACTIVE_BENCHMARKS:
        raise ValueError("Benchmark is not part of the active robotics catalog")
    path = ROOT / "config/runtime-specs" / benchmark_id / "tasks.json"
    return _read(str(path), path.stat().st_mtime_ns)


def manifest_digest(benchmark_id: str) -> str:
    data = manifest(benchmark_id)
    if benchmark_id == "simpler":
        data = {**data, "protocol_presets": protocol_presets()}
    payload = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def protocol_presets() -> list[dict]:
    path = ROOT / "config/runtime-specs/simpler/protocol-presets.json"
    if not path.is_file():
        return []
    data = json.loads(path.read_text())
    presets = data["presets"]
    if not isinstance(presets, list) or len({item["id"] for item in presets}) != len(presets):
        raise ValueError("Invalid Simpler protocol preset manifest")
    return presets


def task_entry(benchmark_id: str, task_id: str) -> dict:
    item = next((task for task in manifest(benchmark_id)["tasks"] if task["id"] == task_id), None)
    if item is None:
        raise ValueError("Task does not belong to the pinned benchmark manifest")
    return dict(item)
