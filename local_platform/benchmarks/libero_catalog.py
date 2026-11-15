"""Pinned LIBERO task metadata without simulator or model dependencies."""
import json
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
SOURCE_REVISION = "8f1084e3132a39270c3a13ebe37270a43ece2a01"
SOURCE_REPOSITORY = "https://github.com/Lifelong-Robot-Learning/LIBERO.git"
SUITE_COUNTS = {"libero_10": 10, "libero_spatial": 10, "libero_object": 10,
                "libero_goal": 10, "libero_90": 90}


def _load_tasks():
    """Load the committed task snapshot without importing the native runtime."""
    manifest = json.loads((ROOT / "config/runtime-specs/libero/tasks.json").read_text())
    if (manifest.get("benchmark_id") != "libero"
            or manifest.get("source", {}).get("repository") != SOURCE_REPOSITORY
            or manifest.get("source", {}).get("revision") != SOURCE_REVISION):
        raise RuntimeError("LIBERO task catalog differs from the pinned source")
    entries = manifest["tasks"]
    seen = set()
    for entry in entries:
        suite, native_id = entry["suite"], entry["native_id"]
        expected_id = native_id if suite == "libero_10" else f"{suite}/{native_id}"
        if (suite not in SUITE_COUNTS or entry["id"] != expected_id or entry["id"] in seen
                or not native_id or "/" in native_id or "\\" in native_id
                or entry["task_order_index"] != 0 or entry["reference_initial_state_count"] != 50
                or entry["bddl_file"] != f"bddl_files/{suite}/{native_id}.bddl"
                or entry["init_state_file"] != f"init_files/{suite}/{native_id}.pruned_init"):
            raise RuntimeError("Malformed or duplicate LIBERO task catalog entry")
        seen.add(entry["id"])
    for suite, count in SUITE_COUNTS.items():
        selected = [entry for entry in entries if entry["suite"] == suite]
        if len(selected) != count or [entry["native_index"] for entry in selected] != list(range(count)):
            raise RuntimeError(f"LIBERO task catalog is incomplete or reordered: {suite}")
    return tuple(entries)


TASK_ENTRIES = _load_tasks()
SUITE_TASK_IDS = {suite: tuple(entry["native_id"] for entry in TASK_ENTRIES if entry["suite"] == suite)
                  for suite in SUITE_COUNTS}
# The original constant remains LIBERO-10-only: existing validated VLA protocols
# depend on it and must not silently acquire permission to evaluate other suites.
TASK_IDS = SUITE_TASK_IDS["libero_10"]
TASKS = [(entry["id"], entry["name"]) for entry in TASK_ENTRIES]
_TASK_BY_ID = {entry["id"]: entry for entry in TASK_ENTRIES}
