#!/usr/bin/env python3
"""Capture one fresh native first input; no model import or scored rollout."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import random
import sys

from _pi05_common import BASELINE_ID, CAMERAS, ROOT, STATE_FIELDS, TASK, official_functions, preflight, read_json, sha256, verify_assets
from pi05_reference_policy import prepare_functions


def tensor_difference(expected, actual):
    import numpy as np
    metadata = lambda x: {"shape": list(x.shape), "dtype": str(x.dtype), "sha256": hashlib.sha256(x.tobytes()).hexdigest()}
    if expected.shape != actual.shape or expected.dtype != actual.dtype:
        return {"equal": False, "expected": metadata(expected), "actual": metadata(actual)}
    delta = np.abs(expected.astype(np.float64) - actual.astype(np.float64))
    return {"equal": bool(np.array_equal(expected, actual)), "expected": metadata(expected), "actual": metadata(actual),
            "different_elements": int(np.count_nonzero(expected != actual)),
            "max_absolute_difference": float(delta.max()), "mean_absolute_difference": float(delta.mean())}


def comparison_exit_code(report):
    return 0 if all(report.get(key) is True for key in
                    ("all_raw_equal", "all_prepared_equal", "warmup_state_matches_baseline")) else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, default=ROOT / ".local-data/runs" / BASELINE_ID)
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 10):
        raise ValueError("Use the isolated LIBERO Python 3.10")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    identity = preflight(args.baseline)
    assets = verify_assets(args.baseline)
    package = ROOT / ".runtimes/sources/libero-source/libero/libero"
    config = output / "libero-config"
    config.mkdir()
    (output / "unused-datasets").mkdir()
    (config / "config.yaml").write_text(json.dumps({"benchmark_root": str(package), "bddl_files": str(package / "bddl_files"),
        "init_states": str(package / "init_files"), "assets": str(package / "assets"), "datasets": str(output / "unused-datasets")}))
    os.environ.update(LIBERO_CONFIG_PATH=str(config), MUJOCO_GL="egl", NUMBA_CACHE_DIR=str(output / "numba-cache"),
                      MPLCONFIGDIR=str(output / "matplotlib-config"))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / ".runtimes/sources/libero-source"))
    import numpy as np
    import torch
    import libero.libero as native_libero
    from libero.libero import benchmark
    from libero.libero.envs.env_wrapper import OffScreenRenderEnv
    from robosuite import macros
    if Path(native_libero.__file__).resolve().parent != package:
        raise ValueError("Native source origin differs")
    random.seed(42)
    np.random.seed(42)
    torch.manual_seed(42)
    suite = benchmark.get_benchmark_dict()["libero_10"](task_order_index=0)
    task = suite.get_task(0)
    if task.name != TASK:
        raise ValueError("Native task0 differs")
    states = suite.get_task_init_states(0)
    namespace = {"np": np, "math": math, "pathlib": __import__("pathlib"), "get_libero_path": native_libero.get_libero_path,
                 "OffScreenRenderEnv": lambda **kwargs: OffScreenRenderEnv(**kwargs, horizon=531)}
    official_functions(ROOT / ".runtimes/sources/openpi-source/examples/libero/main.py", {"_get_libero_env"}, namespace)
    env, instruction = namespace["_get_libero_env"](task, 256, 42)
    try:
        env.reset()
        initial = np.asarray(states[0], dtype="<f8")
        obs = env.set_init_state(initial.copy())
        for _ in range(10):
            obs, _, _, _ = env.step(np.asarray([0.] * 6 + [-1.], dtype=np.float64))
        warmup = hashlib.sha256(np.asarray(env.get_sim_state(), dtype="<f8").tobytes()).hexdigest()
        raw = {key: np.array(obs[key], dtype=np.uint8 if key in CAMERAS else np.float32, order="C", copy=True)
               for key in (*CAMERAS, *STATE_FIELDS)}
        prepare = prepare_functions()
        prepared = prepare(raw, instruction)
        fixture = ROOT / ".local-data/vla-fixtures/libero10-task0-init0.npz"
        if sha256(fixture) != "542af1fa36eb26418d53960304fb1037ad777db83fa53b0b4b260c4fa214ac75":
            raise ValueError("Frozen fixture identity differs")
        with np.load(fixture, allow_pickle=False) as values:
            expected_raw = {key: values[key].copy() for key in raw}
        expected_prepared = prepare(expected_raw, instruction)
        np.savez(output / "raw-observation.npz", **raw)
        np.savez(output / "prepared-observation.npz", **{k:v for k,v in prepared.items() if k != "prompt"})
        raw_comparison = {key: tensor_difference(expected_raw[key], raw[key]) for key in raw}
        prepared_comparison = {key: tensor_difference(expected_prepared[key], value) for key, value in prepared.items() if key != "prompt"}
        report = {"kind": "fresh_reference_first_input_capture", "historical_reference_first_input_was_not_recorded": True,
                  "model_loaded": False, "scored_rollout_steps": 0, "warmup_steps": 10, "identity": identity, "assets": assets,
                  "capture_script_sha256": sha256(__file__), "instruction": instruction, "image_convention": macros.IMAGE_CONVENTION,
                  "reference_state_sha256": hashlib.sha256(initial.tobytes()).hexdigest(), "state_after_warmup_sha256": warmup,
                  "raw_comparison": raw_comparison, "prepared_comparison": prepared_comparison,
                  "all_raw_equal": all(x["equal"] for x in raw_comparison.values()),
                  "all_prepared_equal": all(x["equal"] for x in prepared_comparison.values()),
                  "fixture_sha256": sha256(fixture), "native_environment": {
                      "camera_names": env.env.camera_names, "camera_heights": env.env.camera_heights,
                      "camera_widths": env.env.camera_widths, "control_freq": env.env.control_freq,
                      "horizon": env.env.horizon, "physics_timestep": env.env.model_timestep},
                  "artifacts": {name: {"sha256": sha256(output / name), "path": str(output / name)}
                                for name in ("raw-observation.npz", "prepared-observation.npz")}}
        expected_warmup = read_json(args.baseline / "result.json")["episodes"][0]["state_after_warmup_sha256"]
        report["warmup_state_matches_baseline"] = warmup == expected_warmup
        (output / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
        print(json.dumps({key:report[key] for key in ("all_raw_equal", "all_prepared_equal", "warmup_state_matches_baseline", "raw_comparison", "prepared_comparison")}, indent=2))
        return comparison_exit_code(report)
    finally:
        env.close()


if __name__ == "__main__":
    raise SystemExit(main())
