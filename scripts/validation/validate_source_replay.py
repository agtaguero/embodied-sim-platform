#!/usr/bin/env python3
"""Audit published SOURCE_REPLAY commands against the pinned official bytes."""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def audit(directory):
    import h5py
    import numpy as np
    from local_platform.data_assets.dataset import iter_episodes, read_manifest
    from local_platform.generation.source_replay import source_identity
    from local_platform.generation.source_replay_libero_suites.source import definitions as suite_definitions, source_identity as suite_identity
    from local_platform.generation.libero_registry_sources import definitions as registry_definitions, source_identity as registry_identity
    manifest = read_manifest(directory)
    fixed = manifest["execution"]["official_source"]
    source_reader = suite_identity if fixed["source"]["id"] in {s["id"] for s in suite_definitions()} else source_identity
    if fixed["source"]["id"] in {s["id"] for s in registry_definitions()}:
        source_reader = registry_identity
    current = source_reader(fixed["source"]["id"], manifest["execution"]["runtime_root"], fresh=True)
    if current != fixed or manifest.get("native_success_verified") is not True:
        raise ValueError("Replay audit requires the exact frozen source and native-success dataset")
    source = current["source"]
    checked, seen = [], set()
    with h5py.File(Path(current["directory"]) / "trajectory.h5", "r") as data:
        group = data if source["benchmark_id"] == "maniskill" else data["data"]
        for metadata, arrays in iter_episodes(directory, manifest):
            provenance = metadata["provenance"]
            key = provenance["source_episode"]
            command = arrays["command__environment_action"]
            original = group[key]["actions"][:len(command)]
            if key in seen or provenance["source_sha256"] != source["sha256"]:
                raise ValueError("Repeated or incorrectly bound source episode")
            if command.dtype != original.dtype or not np.array_equal(command, original):
                raise ValueError("Published commands differ from the original source action prefix")
            family = "source-" + hashlib.sha256(
                f"official-source-v1:{source['sha256']}:{source['task_id']}:{key}".encode()).hexdigest()
            if metadata["source_family_id"] != family or metadata["split"] != manifest["split"]:
                raise ValueError("Published official source family or split differs")
            if any(len(value) != len(command) + 1 for name, value in arrays.items() if name.startswith("obs__")):
                raise ValueError("Replay audit found incomplete T+1 observations")
            seen.add(key)
            checked.append({"candidate_id": metadata["candidate_id"], "source_episode": key,
                            "source_family_id": family, "steps": len(command), "command_dtype": str(command.dtype)})
    if len(checked) != manifest["accepted_episodes"] or not checked:
        raise ValueError("Replay audit did not cover every accepted episode")
    return {"schema_version": "generation-source-replay-audit.v1", "status": "passed",
            "dataset_sha256": manifest["sha256"], "source_sha256": source["sha256"],
            "source_manifest_sha256": current["manifest_sha256"], "episodes": checked,
            "exact_original_commands": sum(item["steps"] for item in checked),
            "source_families_and_split": "passed", "t_plus_one_contract": "passed"}


def main():
    import json
    from local_platform.data_assets.dataset import atomic_json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset_directory", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    result = audit(args.dataset_directory)
    atomic_json(args.report, result)
    print(json.dumps({"status": result["status"], "episodes": len(result["episodes"]),
                      "exact_original_commands": result["exact_original_commands"], "report": str(args.report)}))


if __name__ == "__main__":
    main()
