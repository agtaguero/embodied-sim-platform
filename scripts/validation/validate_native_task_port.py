#!/usr/bin/env python3
"""Read-only audit of published original-asset Panda/PushCube task ports."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def audit(directory):
    from local_platform.generation.dataset import iter_episodes, read_manifest
    manifest = read_manifest(directory)
    if manifest.get("native_success_verified") is not True or manifest["status"] != "READY":
        raise ValueError("A complete native-verified dataset is required")
    records = []
    for metadata, arrays in iter_episodes(directory, manifest):
        provenance, profile, count = metadata["provenance"], metadata["profile"], metadata["T"]
        if (metadata["task_id"] != "PushCube-v1" or profile.get("task_variant") != "native_asset_port.v1"
                or profile.get("official_benchmark_score") is not False):
            raise ValueError("This audit is only for explicitly marked original-asset PushCube ports")
        if provenance["physics_steps"] != count * 5 or provenance["render_physics_steps"] != 0:
            raise ValueError("Physical stepping or rendering timing differs from the native contract")
        np.testing.assert_array_equal(arrays["sim_time_ns"], np.arange(count + 1) * 50_000_000)
        action = arrays["command__environment_action"]
        drives = arrays["command__joint_drive_target"]
        if action.shape != (count, 8) or drives.shape != (count, 9):
            raise ValueError("Native command dimensions differ")
        np.testing.assert_array_equal(drives[:, :7], action[:, :7])
        finger = (np.clip(action[:, 7], -1, 1) + 1) * .025 - .01
        np.testing.assert_allclose(drives[:, 7:], np.column_stack((finger, finger)), rtol=0, atol=1e-14)
        if arrays["obs__qpos"].shape != (count + 1, 9) or arrays["obs__qvel"].shape != (count + 1, 9):
            raise ValueError("Measured native robot observations are not T+1 by nine joints")
        cube = arrays["state__cube_pose_world_wxyz"][:, :3]
        goal = arrays["state__goal_position_world_m"]
        reached = (np.linalg.norm(cube[:, :2] - goal[:, :2], axis=1) < .1) & (cube[:, 2] < .025)
        if not np.isfinite(cube).all() or reached[:-1].any() or not reached[-1]:
            raise ValueError("Measured states do not first satisfy the source success predicate at termination")
        if metadata["quality"].get("native_success") is not True:
            raise ValueError("Native success was not verified")
        image = arrays["obs__rgb_base_camera"]
        if image.shape != (count + 1, 128, 128, 3) or image.dtype != np.uint8 or np.array_equal(image[0], image[-1]):
            raise ValueError("Native RGB is missing, misaligned or unchanged")
        if provenance["backend_id"] == "isaacsim":
            if provenance["active_physics_engine"] != "physx" or provenance["state_overwrites_after_reset"] != 0:
                raise ValueError("Isaac state ownership differs")
            gains = provenance["measured_physx_pd_gains"]
            np.testing.assert_allclose(gains["kp"], np.full((1, 9), 1000.), rtol=1e-5)
            np.testing.assert_allclose(gains["kd"], np.full((1, 9), 100.), rtol=1e-5)
            error = provenance["max_measured_link_vs_original_fk_position_error_m"]
            if not np.isfinite(error) or error > .0005:
                raise ValueError("Measured PhysX link geometry differs from the original joint chain")
        elif provenance["backend_id"] != "mujoco":
            raise ValueError("Unknown native port backend")
        records.append({"episode_sha256": metadata["sha256"], "steps": count,
                        "asset_sha256": provenance["native_port_asset_sha256"],
                        "measured_link_error_m": provenance.get("max_measured_link_vs_original_fk_position_error_m"),
                        "final_xy_error_m": float(np.linalg.norm(cube[-1, :2] - goal[-1, :2]))})
    if not records or len(records) != manifest["accepted_episodes"]:
        raise ValueError("Published episode count differs")
    return {"schema_version": "native-task-port-audit.v1", "status": "passed",
            "dataset_sha256": manifest["sha256"], "accepted_episodes": len(records),
            "commands": sum(record["steps"] for record in records), "episodes": records}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    from local_platform.generation.dataset import atomic_json
    result = audit(args.directory)
    if args.report.exists():
        raise ValueError("Use a new audit report path; historical reports are preserved")
    atomic_json(args.report, result)
    print({key: result[key] for key in ("status", "accepted_episodes", "commands")})
