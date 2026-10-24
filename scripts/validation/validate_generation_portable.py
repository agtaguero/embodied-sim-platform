#!/usr/bin/env python3
"""Run a real portable manipulation recipe, publish it, and check readback.

Use the selected engine's interpreter. Outputs are new evidence, not official
benchmark scores. No assets or environments are installed by this command.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", required=True, choices=("mujoco", "isaacsim"))
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--source-directory", type=Path)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--episodes", type=int, default=2)
    parser.add_argument("--max-candidates", type=int, default=6)
    args = parser.parse_args()
    os.environ.setdefault("MUJOCO_GL", "egl")
    os.environ.setdefault("OMNI_KIT_ACCEPT_EULA", "YES")
    from local_platform.generation.dataset import (atomic_json, digest, iter_episodes,
                                                  publish_dataset, read_episode, read_manifest)
    from local_platform.generation.portable import generate
    from local_platform.generation.portable.task import ROBOT_ID, TASK_ID, retarget_targets, task_identity
    method = "DEMO_AUGMENT" if args.source_directory else "SCRIPT_PLANNER"
    spec = {"request": {"seed": args.seed, "max_candidates": args.max_candidates,
        "target_episodes": args.episodes, "max_steps": 1000, "max_wall_seconds": 600,
        "max_bytes": 512*1024**2, "split": "TRAIN"},
        "recipe": {"id": f"portable.panda_push_cube.{args.engine}.{method.lower()}.v1",
                   "task_id": TASK_ID, "provider": f"portable_{args.engine}",
                   "backend_id": args.engine, "robot_id": ROBOT_ID, "control_mode": "joint_position",
                   "method": method},
        "execution": {"python": sys.executable, "python_version": sys.version.split()[0]}}
    if args.source_directory:
        manifest = read_manifest(args.source_directory)
        spec["source"] = {"dataset_id": manifest["id"], "directory": str(args.source_directory.resolve()), "manifest": manifest}
    spec["sha256"] = digest(spec)
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=False)
    atomic_json(output / "spec.json", spec)
    started = time.monotonic()
    result = generate(spec, output / "raw", lambda kind, **item: print(json.dumps({"type": kind, **item}), flush=True))
    atomic_json(output / "provider-result.json", result)
    paths = [c["episode_path"] for c in result["candidates"] if c["status"] == "accepted"]
    published = publish_dataset(output / "raw", output, {"id": "dataset", "task_id": TASK_ID,
        "status": "READY" if len(paths) >= args.episodes else "PARTIAL",
        "generation_id": spec["sha256"], "plan_sha256": spec["sha256"]}, paths)
    checks = []
    for metadata, arrays in iter_episodes(output / "dataset"):
        assert arrays["obs__rgb_overview"].shape[0] == metadata["T"]+1
        assert arrays["obs__rgb_overview"].std() > 1, "Native RGB cannot be blank"
        assert metadata["provenance"]["physics_steps"] == metadata["T"]*12
        assert metadata["quality"]["render_physics_steps"] == 0
        assert metadata["quality"]["native_success"] is True
        if method == "DEMO_AUGMENT":
            import numpy as np
            source_sha = metadata["provenance"]["source_episode_sha256"]
            entry = next(item for item in spec["source"]["manifest"]["episodes"] if item["sha256"] == source_sha)
            source_meta, source_arrays = read_episode(args.source_directory, entry["path"])
            assert np.linalg.norm(arrays["state__cube_position_m"][0]-source_arrays["state__cube_position_m"][0]) > .001
            assert not np.allclose(arrays["command__joint_position_target_rad"], source_arrays["command__joint_position_target_rad"])
            expected = retarget_targets(source_arrays["command__ee_target_world_m"],
                source_meta["provenance"]["scene"], metadata["provenance"]["scene"])
            np.testing.assert_allclose(arrays["command__ee_target_world_m"], expected, atol=1e-6)
        checks.append({"candidate_id": metadata["candidate_id"], "quality": metadata["quality"],
                       "provenance": metadata["provenance"], "array_sha256": metadata["array_sha256"]})
        if len(checks) == 1:
            from PIL import Image
            Image.fromarray(arrays["obs__rgb_overview"][0]).save(output / "initial.png")
            Image.fromarray(arrays["obs__rgb_overview"][-1]).save(output / "final.png")
    passed = len(checks) >= args.episodes
    report = {"passed": passed, "engine": args.engine, "method": method,
        "task_id": TASK_ID, "task_spec_sha256": task_identity(), "official_benchmark": False,
        "python": sys.executable, "mujoco_version": importlib.metadata.version("mujoco"),
        "elapsed_seconds": time.monotonic()-started, "dataset_sha256": published["sha256"],
        "accepted_episodes": len(checks), "candidates": len(result["candidates"]), "checks": checks}
    atomic_json(output / "validation.json", report)
    print(json.dumps({"validation": str(output / "validation.json"), "passed": passed}), flush=True)
    if not passed:
        raise RuntimeError("Portable generation did not reach its requested verified episode count")


if __name__ == "__main__":
    main()
