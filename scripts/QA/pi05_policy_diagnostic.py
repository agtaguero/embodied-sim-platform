#!/usr/bin/env python3
"""Exact preprocessing comparison and bounded two-forward native diagnostic.

The CPU comparison executes the platform's two original preprocessing function
bodies and the official example loop over a fixed tensor fixture. The GPU path
loads only the official model, once, and never runs an environment.
"""
from __future__ import annotations

import argparse
import collections
import dataclasses
import importlib.metadata
import json
import logging
import math
import os
from pathlib import Path
import shutil
import sys
import types

from _pi05_common import BASELINE_ID, CAMERAS, ROOT, STATE_FIELDS, official_functions, preflight, read_json, sha256
from pi05_capture_initial_input import tensor_difference


def official_example_inputs(raw, instruction):
    """Capture the unchanged official loop's first model input, without physics.

    The fixture environment below only returns supplied tensors. This is a CPU
    preprocessing probe, never an environment evaluation or success metric.
    """
    import numpy as np
    source = ROOT / ".runtimes/sources/openpi-source"
    sys.path.insert(0, str(source / "packages/openpi-client/src"))
    from openpi_client import image_tools
    captured = {}

    class FixtureEnv:
        def __init__(self, **_kwargs):
            self.steps = 0
        def seed(self, _seed):
            pass
        def reset(self):
            return {key: value.copy() for key, value in raw.items()}
        def set_init_state(self, _state):
            return self.reset()
        def step(self, _action):
            self.steps += 1
            return self.reset(), 0., self.steps > 10, {}

    class FixtureSuite:
        n_tasks = 1
        def get_task(self, _index):
            return types.SimpleNamespace(language=instruction, problem_folder="", bddl_file="fixture-only")
        def get_task_init_states(self, _index):
            return [None]

    class CaptureClient:
        def infer(self, inputs):
            if captured:
                raise ValueError("Preprocessing fixture unexpectedly requested a second inference")
            captured.update({key: value.copy() if isinstance(value, np.ndarray) else value for key, value in inputs.items()})
            return {"actions": np.zeros((10, 7), dtype=np.float32)}

    logger = logging.Logger("qa_preprocessing_only")
    logger.disabled = True
    module = types.ModuleType("qa_official_preprocess_capture")
    module.__dict__.update(np=np, math=math, dataclasses=dataclasses, collections=collections, logging=logger,
        pathlib=__import__("pathlib"), benchmark=types.SimpleNamespace(get_benchmark_dict=lambda: {"libero_10": FixtureSuite}),
        get_libero_path=lambda _key: ".", OffScreenRenderEnv=FixtureEnv, image_tools=image_tools,
        _websocket_client_policy=types.SimpleNamespace(WebsocketClientPolicy=lambda *_args: CaptureClient()),
        tqdm=types.SimpleNamespace(tqdm=lambda iterator: iterator), imageio=types.SimpleNamespace(mimwrite=lambda *_args, **_kwargs: None),
        LIBERO_DUMMY_ACTION=[0.] * 6 + [-1.], LIBERO_ENV_RESOLUTION=256)
    sys.modules[module.__name__] = module
    try:
        official_functions(source / "examples/libero/main.py", {"Args", "eval_libero", "_get_libero_env", "_quat2axisangle"}, module.__dict__)
        # '.' already exists; the original loop's output mkdir creates nothing.
        args = module.Args(task_suite_name="libero_10", num_trials_per_task=1, seed=42, video_out_path=".")
        module.eval_libero(args)
        if not captured:
            raise ValueError("Official example did not reach its preprocessing boundary")
        return captured, module._quat2axisangle(raw["robot0_eef_quat"].copy()), image_tools
    finally:
        sys.modules.pop(module.__name__, None)


def compare_preprocessing():
    import numpy as np
    fixture = ROOT / ".local-data/vla-fixtures/libero10-task0-init0.npz"
    metadata = read_json(fixture.with_suffix(".json"))
    if sha256(fixture) != "542af1fa36eb26418d53960304fb1037ad777db83fa53b0b4b260c4fa214ac75":
        raise ValueError("Fixed native fixture changed")
    with np.load(fixture, allow_pickle=False) as values:
        raw = {key: values[key].copy() for key in (*CAMERAS, *STATE_FIELDS)}
    native, native_axis_angle, image_tools = official_example_inputs(raw, metadata["instruction"])
    platform_source = ROOT / "local_platform/vla/pi05.py"
    namespace = {"np": np, "math": math}
    # Only these exact CPU function bodies are executed. No Adapter, Runner,
    # platform module initialization, model identity code or RPC is imported.
    official_functions(platform_source, {"_prepare_observation", "_axis_angle"}, namespace)
    platform = namespace["_prepare_observation"](raw, metadata["instruction"], image_tools)
    tensors = {key: tensor_difference(native[key], platform[key]) for key in native if key != "prompt"}
    axis = tensor_difference(native_axis_angle, namespace["_axis_angle"](raw["robot0_eef_quat"]))
    report = {"kind": "platform_vs_official_cpu_preprocessing", "fixture_sha256": sha256(fixture),
        "platform_source_sha256": sha256(platform_source),
        "official_example_sha256": sha256(ROOT / ".runtimes/sources/openpi-source/examples/libero/main.py"),
        "diagnostic_source_sha256": sha256(__file__),
        "method": "Original platform _prepare_observation/_axis_angle AST bodies versus unchanged official eval_libero loop over the same tensor fixture; no model or native environment.",
        "versions": {name: importlib.metadata.version(name) for name in ("numpy", "pillow")},
        "tensor_comparison": tensors, "quaternion": {"dtype": str(raw["robot0_eef_quat"].dtype), "xyzw": raw["robot0_eef_quat"].tolist()},
        "axis_angle": {"comparison": axis, "official": native_axis_angle.tolist(), "platform": namespace["_axis_angle"](raw["robot0_eef_quat"]).tolist()},
        "prompt_equal": native["prompt"] == platform["prompt"],
        "all_exactly_equal": all(item["equal"] for item in tensors.values()) and axis["equal"] and native["prompt"] == platform["prompt"]}
    return report, native


def native_forwards(output, baseline, reference, inputs):
    import numpy as np
    identity = preflight(baseline, verify_weight_bytes=True)
    checkpoint = ROOT / ".models/pi05-libero"
    source = ROOT / ".runtimes/sources/openpi-source"
    cache = output / "official-openpi-cache"
    token = cache / "big_vision/paligemma_tokenizer.model"
    token.parent.mkdir(parents=True)
    shutil.copyfile(checkpoint / "tokenizer/paligemma_tokenizer.model", token)
    if sha256(token) != sha256(checkpoint / "tokenizer/paligemma_tokenizer.model"):
        raise ValueError("Local tokenizer copy differs")
    os.environ.update(OPENPI_DATA_HOME=str(cache), XLA_PYTHON_CLIENT_PREALLOCATE="false", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
    def audit(event, args):
        if event == "socket.connect" and isinstance(args[1], tuple):
            raise RuntimeError("Network is disabled for the fixed diagnostic")
    sys.addaudithook(audit)
    sys.path.insert(0, str(source / "src"))
    import jax
    import openpi
    from openpi.policies import policy_config
    from openpi.training import config
    if not Path(openpi.__file__).resolve().is_relative_to(source / "src"):
        raise ValueError("Native OpenPI source origin differs")
    device = jax.devices("gpu")[0]
    report = {"kind": "two_native_forwards_same_fixture_reset_seed42", "identity": identity, "device": str(device),
              "diagnostic_source_sha256": sha256(__file__), "policy_loads": 1, "model_implementation": "official create_trained_policy(pi05_libero)",
              "versions": {name: importlib.metadata.version(name) for name in ("jax", "jaxlib", "flax", "orbax-checkpoint", "numpy", "transformers", "pillow")},
              "selected_environment": {key:os.environ.get(key) for key in ("XLA_FLAGS", "CUDA_VISIBLE_DEVICES", "JAX_DEFAULT_MATMUL_PRECISION", "XLA_PYTHON_CLIENT_PREALLOCATE")},
              "forwards": []}
    with jax.default_device(device):
        policy = policy_config.create_trained_policy(config.get_config("pi05_libero"), checkpoint)
        for index in range(2):
            policy._rng = jax.random.key(42)
            before = np.asarray(jax.random.key_data(policy._rng)).tolist()
            observation = {key: value.copy() if isinstance(value, np.ndarray) else value for key, value in inputs.items()}
            raw = np.asarray(policy.infer(observation)["actions"])
            if raw.shape != (10, 7) or not np.isfinite(raw).all():
                raise ValueError("Native prediction is not finite H10 x 7")
            commands = np.ascontiguousarray(np.clip(np.asarray(raw, dtype=np.float32), -1., 1.))
            np.savez(output / f"forward-{index+1}.npz", raw_actions=raw, commands=commands)
            report["forwards"].append({"index": index+1, "seed":42, "rng_before":before,
                "rng_after":np.asarray(jax.random.key_data(policy._rng)).tolist(), "raw_dtype":str(raw.dtype),
                "raw_actions":raw.tolist(), "commands":commands.tolist(), "artifact_sha256":sha256(output / f"forward-{index+1}.npz")})
    baseline_result = read_json(baseline / "result.json")
    base = np.asarray(baseline_result["provenance"]["policy_validation"]["actual_forward_action_chunk"], dtype=np.float32)
    reference_summary = read_json(reference / "reference-summary.json")
    if sha256(reference / "reference-chunks.jsonl") != reference_summary["reference_chunks_sha256"]:
        raise ValueError("Historical independent reference chunk file changed")
    with (reference / "reference-chunks.jsonl").open() as stream:
        original = json.loads(stream.readline())
    historical = np.asarray(original["environment_commands"], dtype=np.float32)
    historical_raw = np.asarray(original["raw_actions"], dtype=original["raw_dtype"])
    first, second = [np.asarray(item["commands"], dtype=np.float32) for item in report["forwards"]]
    report["comparisons"] = {"first_vs_second_commands":tensor_difference(first, second),
        "first_vs_second_raw":tensor_difference(np.asarray(report["forwards"][0]["raw_actions"]), np.asarray(report["forwards"][1]["raw_actions"])),
        "first_vs_baseline_H10":tensor_difference(base, first), "second_vs_baseline_H10":tensor_difference(base, second),
        "first_vs_reference_H10":tensor_difference(historical, first), "second_vs_reference_H10":tensor_difference(historical, second),
        "first_raw_vs_reference_H10":tensor_difference(historical_raw, np.asarray(report["forwards"][0]["raw_actions"]))}
    report["baseline_result_sha256"] = sha256(baseline / "result.json")
    report["historical_reference_chunks_sha256"] = sha256(reference / "reference-chunks.jsonl")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("cpu", "forward"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, default=ROOT / ".local-data/runs" / BASELINE_ID)
    parser.add_argument("--reference", type=Path, default=ROOT / ".local-data/qa/pi05-reference-task0-init0")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    identity = preflight(args.baseline)
    report, inputs = compare_preprocessing()
    report["identity"] = identity
    (output / "preprocessing.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2), flush=True)
    if not report["all_exactly_equal"]:
        raise SystemExit("CPU preprocessing differs; native forward deliberately not started")
    if args.mode == "forward":
        if sys.version_info[:2] != (3, 11):
            raise ValueError("Use .runtimes/envs/policy-pi05/bin/python for the native model")
        result = native_forwards(output, args.baseline, args.reference, inputs)
        (output / "forwards.json").write_text(json.dumps(result, indent=2) + "\n")
        print(json.dumps(result["comparisons"], indent=2))


if __name__ == "__main__":
    main()
