#!/usr/bin/env python3
"""Capture one real raw LIBERO observation for offline adapter validation."""
import hashlib
import json
from pathlib import Path
import sys

ROOT = next(
    parent for parent in Path(__file__).resolve().parents
    if (parent / ".sim-platform-root").is_file()
    or ((parent / "local_platform").is_dir() and (parent / "scripts").is_dir())
)
sys.path.insert(0, str(ROOT))


def main():
    import numpy as np
    from local_platform.runners.libero import source_identity, _configure_source
    output = ROOT / ".local-data/vla-fixtures"
    output.mkdir(parents=True, exist_ok=True)
    source = source_identity()
    _configure_source(output, source["source_path"])
    from libero.libero import benchmark
    from libero.libero.envs import OffScreenRenderEnv
    suite = benchmark.get_benchmark_dict()["libero_10"](task_order_index=0)
    task = suite.get_task(0)
    env = OffScreenRenderEnv(bddl_file_name=str(suite.get_task_bddl_file_path(0)),
                            camera_heights=256, camera_widths=256,
                            camera_names=["agentview", "robot0_eye_in_hand"],
                            control_freq=20, initialization_noise=None, horizon=600)
    try:
        env.seed(42)
        env.reset()
        obs = env.set_init_state(suite.get_task_init_states(0)[0])
        for _ in range(10):
            obs, _, _, _ = env.step(np.array([0., 0., 0., 0., 0., 0., -1.]))
        values = {}
        for key in ("agentview_image", "robot0_eye_in_hand_image", "robot0_eef_pos", "robot0_eef_quat", "robot0_gripper_qpos"):
            value = np.asarray(obs[key], dtype=np.uint8 if key.endswith("image") else np.float32)
            assert np.isfinite(value).all()
            values[key] = np.ascontiguousarray(value)
        path = output / "libero10-task0-init0.npz"
        np.savez_compressed(path, **values)
        report = {"task_id": task.name, "instruction": task.language, "seed": 42, "init_state_index": 0,
                  "warmup_steps": 10, "warmup_action": [0, 0, 0, 0, 0, 0, -1],
                  "image_convention": "Native robosuite OpenGL raw rows; adapter owns orientation transforms",
                  "source_revision": source["revision"], "file": path.name,
                  "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                  "tensors": {name: {"shape": list(value.shape), "dtype": str(value.dtype)} for name, value in values.items()}}
        (output / "libero10-task0-init0.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        print(json.dumps(report, ensure_ascii=False))
    finally:
        env.close()


if __name__ == "__main__":
    main()
