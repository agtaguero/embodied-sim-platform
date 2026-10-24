#!/usr/bin/env python3
"""Audit real native augmentation lineage, changed scene and source-derived actions.

Run validate_generation_capability.py first, then pass its report here. This
read-only audit rejects a new expert rollout mislabeled as demonstration reuse.
It does not enable capability admission or modify the source dataset.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np

from local_platform.generation.dataset import atomic_json, iter_episodes, read_manifest
from local_platform.generation.native_augmentation import ADAPTER, TASKS


def check_dataset(directory, source_directory):
    manifest = read_manifest(directory)
    source_manifest = read_manifest(source_directory)
    sources = {metadata["sha256"]: (metadata, arrays) for metadata, arrays in iter_episodes(source_directory)}
    if manifest["status"] != "READY" or not manifest.get("native_success_verified"):
        raise ValueError("Native augmentation audit requires a complete native-verified dataset")
    episodes = []
    for metadata, arrays in iter_episodes(directory):
        p = metadata["provenance"]
        original, source = sources[p["source_episode_sha256"]]
        if p.get("augmentation_adapter") != ADAPTER or p.get("task_expert_executed") is not False:
            raise ValueError("Episode did not use the registered source FK adapter")
        if (metadata["source_family_id"] != original["source_family_id"] or metadata["split"] != original["split"]
                or p["source_dataset_sha256"] != source_manifest["sha256"]):
            raise ValueError("Source lineage/split was not inherited")
        task = metadata["task_id"]
        obj, goal = TASKS[task]
        delta, goal_delta = np.asarray(p["object_translation_m"]), np.asarray(p["goal_translation_m"])
        if np.linalg.norm(delta) < .005 or np.max(np.abs(delta[:2])) > .0250001 or delta[2] != 0:
            raise ValueError("Augmentation did not create a bounded new object scene")
        for name, movement in ((obj, delta), (goal, goal_delta)):
            np.testing.assert_allclose(arrays["state__actors_" + name][0, :3], source["state__actors_" + name][0, :3] + movement, atol=2e-5)
        np.testing.assert_allclose(arrays["obs__qpos"][0], source["obs__qpos"][0], atol=2e-5)
        indices = arrays["command__source_index"].ravel()
        np.testing.assert_array_equal(indices, np.minimum(np.arange(len(indices)), len(source["command__environment_action"]) - 1))
        np.testing.assert_array_equal(arrays["command__gripper"].ravel(), source["command__environment_action"][indices, -1])
        original_pose, target = arrays["command__source_ee_target_world_wxyz"], arrays["command__ee_target_world_wxyz"]
        np.testing.assert_array_equal(target[:, 3:], original_pose[:, 3:])
        max_shift = float(np.max(np.linalg.norm(target[:, :3] - original_pose[:, :3], axis=1)))
        if max_shift < .004 or max_shift > .06:
            raise ValueError("Recorded source TCP targets were not retargeted within the supported envelope")
        command_difference = float(np.max(np.abs(arrays["command__environment_action"][:, :7] - source["command__environment_action"][indices, :7])))
        if command_difference < 1e-4:
            raise ValueError("Recorded commands did not change from the source")
        error = p["source_state_restoration"]["max_abs_error"]
        if error > 2e-5 or p["ik_max_position_error_m"] > 1e-4 or not metadata["quality"]["native_success"]:
            raise ValueError("State restoration, IK or native success did not pass")
        phases = sorted(int(value) for value in np.unique(arrays["command__phase"]))
        if phases != ([0, 1] if task == "PushCube-v1" else [0, 1, 2]):
            raise ValueError("Recorded source segment labels are incomplete")
        episodes.append({"candidate_id": metadata["candidate_id"], "sha256": metadata["sha256"],
                         "source_episode_sha256": original["sha256"], "source_family_id": metadata["source_family_id"],
                         "split": metadata["split"], "steps": metadata["T"], "object_translation_m": delta.tolist(),
                         "goal_translation_m": goal_delta.tolist(), "source_state_max_error": error,
                         "ik_max_position_error_m": p["ik_max_position_error_m"], "max_tcp_translation_m": max_shift,
                         "max_joint_command_change_rad": command_difference, "phases": phases})
    if len({tuple(ep["object_translation_m"]) for ep in episodes}) != len(episodes):
        raise ValueError("Augmentation repeated the same object scene within the audited batch")
    return {"schema_version": "native-augmentation-audit.v1", "status": "passed", "dataset_sha256": manifest["sha256"],
            "source_dataset_sha256": source_manifest["sha256"], "task_id": manifest["task_id"],
            "accepted_episodes": len(episodes), "scope": "source-conditioned XY translation, no yaw/scale/cross-robot retargeting", "episodes": episodes}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--source-directory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = json.loads(args.report.read_text())
    if report["status"] != "passed":
        raise ValueError("Generation report did not pass")
    audit = check_dataset(Path(report["data_directory"]) / "datasets" / report["dataset_id"], args.source_directory)
    audit.update(identity_sha256=report["identity_sha256"], worker_code_sha256=report["worker_code_sha256"],
                 generation_report=str(args.report.resolve()))
    atomic_json(args.output, audit)
    print(json.dumps({"status": audit["status"], "accepted_episodes": audit["accepted_episodes"], "output": str(args.output)}))


if __name__ == "__main__":
    main()
