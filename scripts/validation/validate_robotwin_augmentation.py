#!/usr/bin/env python3
"""Audit native RoboTwin augmentation without modifying datasets or gates."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import numpy as np

from local_platform.generation.dataset import atomic_json, iter_episodes, read_manifest
from local_platform.generation.robotwin_augmentation import ADAPTER, END_CONDITION, dense_commands


def check_dataset(directory, source_directory):
    manifest, source_manifest = read_manifest(directory), read_manifest(source_directory)
    sources = {metadata["sha256"]: (metadata, arrays) for metadata, arrays in iter_episodes(source_directory)}
    if manifest["status"] != "READY" or manifest.get("native_success_verified") is not True:
        raise ValueError("A complete native-verified output dataset is required")
    episodes = []
    for metadata, arrays in iter_episodes(directory):
        p = metadata["provenance"]
        original, source = sources[p["source_episode_sha256"]]
        if (p.get("augmentation_adapter") != ADAPTER or p.get("task_expert_executed") is not False
                or metadata["task_id"] != "stack_blocks_two"):
            raise ValueError("Episode did not use the registered source FK adapter")
        if metadata["profile"].get("end_condition") != END_CONDITION:
            raise ValueError("Augmentation completion metadata must describe source retargeting, not expert execution")
        if (metadata["source_family_id"] != original["source_family_id"] or metadata["split"] != original["split"]
                or p["source_dataset_sha256"] != source_manifest["sha256"]):
            raise ValueError("Source lineage/split was not inherited")
        if p["source_setup_seed"] != original["provenance"]["seed"]:
            raise ValueError("Source setup was not reconstructed from its recorded seed")
        delta = np.asarray(p["scene_translation_m"])
        if np.linalg.norm(delta) < .005 or np.max(np.abs(delta[:2])) > .0120001 or delta[2] != 0:
            raise ValueError("Augmentation did not create a bounded new object scene")
        for name, index in metadata["profile"]["semantic_actors"].items():
            semantic_index = ["block1", "block2"].index(name)
            np.testing.assert_allclose(arrays["state__object_pose_world_wxyz"][0, semantic_index, :3],
                                       source["state__actor_pose_wxyz"][0, index, :3] + delta, atol=2e-5)
            np.testing.assert_allclose(arrays["state__object_pose_world_wxyz"][0, semantic_index, 3:],
                                       source["state__actor_pose_wxyz"][0, index, 3:], atol=2e-5)
        np.testing.assert_allclose(arrays["obs__joint_position"][0], source["obs__joint_position"][0], atol=2e-4)
        np.testing.assert_array_equal(arrays["command__valid_substeps"], source["command__valid_substeps"])
        dense, indices = dense_commands(source)
        mask = arrays["command__valid_substeps"]
        np.testing.assert_array_equal(arrays["command__source_index"][mask], indices)
        for key, values in dense.items():
            np.testing.assert_array_equal(arrays["command__source_" + key][mask], values)
        np.testing.assert_array_equal(arrays["sim_time_ns"], source["sim_time_ns"])
        arm_indices = np.concatenate([metadata["profile"]["tcp_frame"][side]["joint_indices"] for side in ("left", "right")])
        other_indices = np.setdiff1d(np.arange(38), arm_indices)
        command = arrays["command__joint_drive_position"][mask]
        velocity = arrays["command__joint_drive_velocity"][mask]
        np.testing.assert_array_equal(command[:, other_indices], dense["joint_drive_position"][:, other_indices])
        np.testing.assert_array_equal(velocity[:, other_indices], dense["joint_drive_velocity"][:, other_indices])
        correction = command[:, arm_indices] - dense["joint_drive_position"][:, arm_indices]
        correction_velocity = np.diff(correction, axis=0, prepend=np.zeros((1, len(arm_indices)))) * metadata["profile"]["physics_frequency_hz"]
        np.testing.assert_allclose(velocity[:, arm_indices], dense["joint_drive_velocity"][:, arm_indices] + correction_velocity,
                                   atol=3e-5, rtol=1e-4)
        difference = float(np.max(np.abs(command[:, arm_indices] - dense["joint_drive_position"][:, arm_indices])))
        if difference < 1e-4:
            raise ValueError("Actual joint commands were not retargeted")
        original_tcp = arrays["command__source_ee_target_world_wxyz"][mask]
        target = arrays["command__ee_target_world_wxyz"][mask]
        weights = arrays["command__reference_blend"][mask]
        np.testing.assert_allclose(target[..., :3], original_tcp[..., :3] + weights[..., None] * delta, atol=2e-6)
        np.testing.assert_array_equal(target[..., 3:], original_tcp[..., 3:])
        if float(np.max(weights)) < .99:
            raise ValueError("Source trajectory never reached the translated object reference")
        phases = arrays["command__phase"][mask].ravel()
        for index, segment in enumerate(p["source_segments"]):
            np.testing.assert_array_equal(phases[segment["start"]:segment["stop"]], index)
        if set(phases.tolist()) != {0, 1, 2, 3, 4}:
            raise ValueError("Source segments are incomplete")
        if (p["fk_native_tcp_max_error"] > 2e-5 or p["ik_max_pose_error"] > 3e-5
                or metadata["quality"].get("native_success") is not True
                or metadata["quality"]["physics_steps"] != len(indices)):
            raise ValueError("Native FK/IK, full source replay or task success failed")
        if (max(p["source_initial_state_errors"].values()) > 2e-4
                or max(p["checkpoint_restoration_errors"].values()) > 2e-6
                or "object_velocity" not in p["checkpoint_restoration_errors"]):
            raise ValueError("Source reconstruction or live checkpoint restoration did not pass")
        episodes.append({"candidate_id": metadata["candidate_id"], "sha256": metadata["sha256"],
                         "source_episode_sha256": original["sha256"], "source_family_id": metadata["source_family_id"],
                         "split": metadata["split"], "scene_translation_m": delta.tolist(),
                         "physics_steps": len(indices), "steps": metadata["T"], "final_window_valid_substeps": int(mask[-1].sum()),
                         "end_condition": metadata["profile"]["end_condition"], "max_joint_command_change_rad": difference,
                         "fk_native_tcp_max_error": p["fk_native_tcp_max_error"], "ik_max_pose_error": p["ik_max_pose_error"],
                         "source_initial_state_errors": p["source_initial_state_errors"],
                         "checkpoint_restoration_errors": p["checkpoint_restoration_errors"]})
    if len({tuple(ep["scene_translation_m"]) for ep in episodes}) != len(episodes):
        raise ValueError("Batch repeated a translated scene")
    return {"schema_version": "robotwin-native-augmentation-audit.v1", "status": "passed",
            "dataset_sha256": manifest["sha256"], "source_dataset_sha256": source_manifest["sha256"],
            "task_id": manifest["task_id"], "accepted_episodes": len(episodes), "episodes": episodes}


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
