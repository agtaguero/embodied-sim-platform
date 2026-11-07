#!/usr/bin/env python3
"""Independent native OpenPI/LIBERO trace QA. No platform imports or updates."""
from __future__ import annotations

import argparse
import collections
import dataclasses
import hashlib
import importlib.metadata
import json
import logging
import math
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import traceback
import types

from _pi05_common import (BASELINE_ID, CAMERAS, ROOT, STATE_FIELDS, TASK, compare_traces,
                          official_functions, preflight, read_json, read_packet, sha256,
                          verify_assets, verify_comparison_identity, write_packet)

HERE = Path(__file__).resolve().parent
SHIMS = [
    "Compile unmodified Args, eval_libero, _get_libero_env and _quat2axisangle AST nodes from the frozen official example.",
    "Restrict the native suite to task index 0 and one initial-state trial; task order index remains 0.",
    "Native environment horizon 531 aligns the frozen case; the official example retains its 520-step scoring limit plus 10 warmup steps.",
    "Copy native images unchanged; copy position/quaternion/gripper observations to float32 at the transport boundary before official preprocessing.",
    "Replace only WebsocketClientPolicy transport with bounded, pickle-free local NPZ pipes to the native create_trained_policy process.",
    "Set native Policy RNG to jax.random.key(42), replacing its default key(0), before the first infer; no preliminary inference.",
    "Cast native action chunks to float32 and clip [-1,1] once; record raw chunks as well. Pass float32 commands to native env.step; warmup stays float64.",
    "Disable example video encoding and tqdm presentation; preserve and hash the complete executed trace, native states and raw model chunks instead.",
    "Seed Python/NumPy/Torch/environment with 42; use isolated LIBERO configuration and a verified local tokenizer in an output-local official cache.",
]


def save(path, value):
    Path(path).write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")


def source_hashes():
    return {name: sha256(HERE / name) for name in
            ("_pi05_common.py", "pi05_reference.py", "pi05_reference_policy.py")}


def cpu_preflight(baseline):
    identity = preflight(baseline)
    assets = verify_assets(baseline)
    fixture = ROOT / ".local-data/vla-fixtures/libero10-task0-init0.npz"
    if sha256(fixture) != "542af1fa36eb26418d53960304fb1037ad777db83fa53b0b4b260c4fa214ac75":
        raise ValueError("Frozen CPU preprocessing fixture changed")
    outputs = {}
    for name in ("libero", "policy-pi05"):
        env = {**os.environ, "CUDA_VISIBLE_DEVICES": "", "PYTHONDONTWRITEBYTECODE": "1",
               "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
        result = subprocess.run([str(ROOT / ".runtimes/envs" / name / "bin/python"),
            str(HERE / "pi05_reference_policy.py"), "--preprocess-only", str(fixture)],
            env=env, text=True, capture_output=True, check=True, timeout=60)
        outputs[name] = json.loads(result.stdout)
    if outputs["libero"]["tensors"] != outputs["policy-pi05"]["tensors"]:
        raise ValueError("Official preprocessing differs across the two isolated interpreters")
    return {"kind": "cpu_preflight_only", "identity": identity, "assets": assets,
            "fixture_sha256": sha256(fixture), "cross_interpreter_preprocessing": outputs,
            "preprocessing_exact_match": True, "qa_source_sha256": source_hashes(),
            "gpu_started": False, "shims": SHIMS}


def load_trace(path):
    with Path(path).open() as stream:
        return [json.loads(line) for line in stream if line.strip()]


def compare(baseline, reference):
    baseline_result = read_json(baseline / "result.json")
    summary = read_json(reference / "reference-summary.json")
    comparison_identity = verify_comparison_identity(baseline, baseline_result, summary)
    if sha256(baseline / "policy-actions.jsonl") != baseline_result["provenance"]["action_trace"]["sha256"]:
        raise ValueError("Baseline trace hash changed")
    if sha256(reference / "reference-actions.jsonl") != summary["reference_trace_sha256"]:
        raise ValueError("Reference trace hash changed")
    report = compare_traces(load_trace(baseline / "policy-actions.jsonl"), load_trace(reference / "reference-actions.jsonl"),
        expected_warmup=baseline_result["episodes"][0]["state_after_warmup_sha256"],
        actual_warmup=summary.get("state_after_warmup_sha256"))
    report.update(baseline_run=baseline.name, reference_directory=str(reference),
                  verified_comparison_identity=comparison_identity,
                  reference_summary_sha256=sha256(reference / "reference-summary.json"))
    for field in ("steps", "reward", "success", "terminated", "truncated", "reference_state_sha256"):
        expected, actual = baseline_result["episodes"][0][field], summary.get(field)
        if expected != actual:
            report["differences"].append({"field": "episode." + field, "expected": expected, "actual": actual})
    if summary.get("errors"):
        report["differences"].append({"field": "reference_execution_error", "actual": summary["errors"]})
    report["within_tolerance"] = not report["differences"]
    report["exact_numeric_equal"] &= report["within_tolerance"]
    report["first_difference"] = next(iter(report["differences"]), None)
    save(reference / "comparison.json", report)
    return report


def run(baseline, output):
    import numpy as np
    import yaml

    if sys.version_info[:2] != (3, 10):
        raise ValueError("Run the native driver with .runtimes/envs/libero/bin/python (Python 3.10)")
    output.mkdir(parents=True, exist_ok=False)
    summary = {"kind": "independent_official_reference", "errors": [], "shims": SHIMS,
               "qa_source_sha256": source_hashes(), "policy_seed": 42,
               "steps": 0, "reward": 0., "success": False, "terminated": False, "truncated": False}
    environment = None
    process = None
    policy_log = None
    trace = (output / "reference-actions.jsonl").open("x")
    chunks = (output / "reference-chunks.jsonl").open("x")
    events = []
    rows = []
    try:
        summary["identity"] = preflight(baseline, verify_weight_bytes=True)
        summary["assets"] = verify_assets(baseline)
        expected = read_json(baseline / "result.json")
        versions = {name: importlib.metadata.version(name) for name in expected["provenance"]["versions"]}
        if versions != expected["provenance"]["versions"]:
            raise ValueError("Native environment package versions differ from the baseline")
        summary["environment_versions"] = versions
        source = ROOT / ".runtimes/sources/libero-source"
        package = source / "libero/libero"
        config = output / "libero-config"
        config.mkdir()
        (output / "unused-datasets").mkdir()
        paths = {"benchmark_root": str(package), "bddl_files": str(package / "bddl_files"),
                 "init_states": str(package / "init_files"), "assets": str(package / "assets"),
                 "datasets": str(output / "unused-datasets")}
        (config / "config.yaml").write_text(yaml.safe_dump(paths))
        os.environ.update(LIBERO_CONFIG_PATH=str(config), MUJOCO_GL="egl",
                          NUMBA_CACHE_DIR=str(output / "numba-cache"), PYTHONDONTWRITEBYTECODE="1")
        sys.dont_write_bytecode = True
        sys.path.insert(0, str(source))
        sys.path.insert(0, str(ROOT / ".runtimes/sources/openpi-source/packages/openpi-client/src"))
        import torch
        import libero.libero as native_libero
        from libero.libero import benchmark
        from libero.libero.envs.env_wrapper import OffScreenRenderEnv
        from openpi_client import image_tools
        if Path(native_libero.__file__).resolve().parent != package or Path(native_libero.config_file) != config / "config.yaml":
            raise ValueError("Native LIBERO import or configuration origin differs")
        random.seed(42)
        np.random.seed(42)
        torch.manual_seed(42)
        suite = benchmark.get_benchmark_dict()["libero_10"](task_order_index=0)
        task = suite.get_task(0)
        if task.name != TASK:
            raise ValueError("Native task0 identity differs")
        summary["instruction"] = task.language

        class OneTaskSuite:
            n_tasks = 1
            def get_task(self, index):
                if index != 0:
                    raise ValueError("QA is limited to task0")
                return suite.get_task(index)
            def get_task_init_states(self, index):
                states = suite.get_task_init_states(index)
                if len(states) != 50:
                    raise ValueError("Native reference state count differs")
                return states

        class ObservedEnv:
            def __init__(self, **kwargs):
                self.native = OffScreenRenderEnv(**kwargs, horizon=531)
                self.steps = 0
                self.latest = None
                low, high = self.native.env.action_spec
                if not np.array_equal(low, -np.ones(7)) or not np.array_equal(high, np.ones(7)):
                    raise ValueError("Native command bounds differ")
                summary["physics_time_step_seconds"] = float(self.native.env.model_timestep)
                summary["native_environment_kwargs"] = {**{k: str(v) if isinstance(v, Path) else v for k, v in kwargs.items()}, "horizon": 531}
            def boundary(self, observation):
                result = {}
                for key, shape in zip((*CAMERAS, *STATE_FIELDS), ((256, 256, 3), (256, 256, 3), (3,), (4,), (2,))):
                    value = np.asarray(observation[key])
                    if value.shape != shape or not np.isfinite(value).all():
                        raise ValueError("Invalid native observation: " + key)
                    if key in CAMERAS and value.dtype != np.uint8:
                        raise ValueError("Camera output is not uint8")
                    result[key] = np.array(value, dtype=np.uint8 if key in CAMERAS else np.float32, order="C", copy=True)
                self.latest = {key: value.copy() for key, value in result.items()}
                return result
            def seed(self, seed):
                return self.native.seed(seed)
            def reset(self):
                return self.boundary(self.native.reset())
            def set_init_state(self, state):
                fixed = np.asarray(state, dtype="<f8")
                summary["reference_state_sha256"] = hashlib.sha256(fixed.tobytes()).hexdigest()
                if summary["reference_state_sha256"] != expected["episodes"][0]["reference_state_sha256"]:
                    raise ValueError("Reference initial state differs")
                observation = self.native.set_init_state(fixed.copy())
                self.before_warmup = float(self.native.sim.data.time)
                return self.boundary(observation)
            def step(self, action):
                try:
                    command = np.asarray(action, dtype=np.float64 if self.steps < 10 else np.float32)
                    if command.shape != (7,) or not np.isfinite(command).all() or np.any(np.abs(command) > 1):
                        raise ValueError("Invalid environment command")
                    observation, reward, done, info = self.native.step(command)
                    self.steps += 1
                    if self.steps == 10:
                        self.origin = float(self.native.sim.data.time)
                        summary["state_after_warmup_sha256"] = hashlib.sha256(np.asarray(self.native.get_sim_state(), dtype="<f8").tobytes()).hexdigest()
                        summary["warmup_simulation_time_seconds"] = self.origin - self.before_warmup
                        summary["success_after_warmup"] = bool(self.native.check_success())
                    elif self.steps > 10:
                        number = self.steps - 10
                        row = {"step": number, "action": command.tolist(), "chunk_offset": (number - 1) % 5,
                               "prediction_horizon": 10, "execution_horizon": 5, "reward": float(reward),
                               "native_done": bool(done), "native_success": bool(self.native.check_success()),
                               "simulation_time_seconds": float(self.native.sim.data.time) - self.origin,
                               "state_after": np.concatenate([np.asarray(observation[key]) for key in STATE_FIELDS]).tolist()}
                        rows.append(row)
                        trace.write(json.dumps(row, allow_nan=False) + "\n")
                        trace.flush()
                        if number % 20 == 0 or done:
                            print(json.dumps({"type": "reference_progress", "step": number, "reward": row["reward"], "native_done": bool(done)}), flush=True)
                    return self.boundary(observation), reward, done, info
                except Exception as exc:
                    events.append(type(exc).__name__ + ": " + str(exc))
                    raise

        policy_log = (output / "policy.log").open("xb")
        process = subprocess.Popen([str(ROOT / ".runtimes/envs/policy-pi05/bin/python"), "-u",
            str(HERE / "pi05_reference_policy.py"), "--baseline", str(baseline), "--output", str(output)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=policy_log, bufsize=0,
            start_new_session=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
        ready, _ = read_packet(process.stdout, timeout=1800)
        if ready.get("status") != "ready":
            raise RuntimeError("Native policy failed to initialize: " + str(ready))
        summary["native_policy"] = ready
        summary["raw_chunk_clipped_elements"] = 0

        class PipeClient:
            def infer(self, element):
                try:
                    arrays = {key: value for key, value in element.items() if key != "prompt"}
                    if "first_input" not in summary:
                        # Record the exact arrays before transport; no recasting,
                        # preprocessing, RNG use or additional model call here.
                        raw_path = output / "first-raw-observation.npz"
                        prepared_path = output / "first-prepared-observation.npz"
                        np.savez(raw_path, **environment.latest)
                        np.savez(prepared_path, **arrays)
                        def fingerprints(values):
                            return {key: {"dtype": str(value.dtype), "shape": list(value.shape),
                                "sha256": hashlib.sha256(value.tobytes()).hexdigest()} for key, value in values.items()}
                        summary["first_input"] = {"instruction": element["prompt"],
                            "raw": {"file": raw_path.name, "sha256": sha256(raw_path), "tensors": fingerprints(environment.latest)},
                            "prepared": {"file": prepared_path.name, "sha256": sha256(prepared_path), "tensors": fingerprints(arrays)}}
                    arrays.update({"raw/" + key: value for key, value in environment.latest.items()})
                    write_packet(process.stdin, {"operation": "infer", "prompt": element["prompt"]}, arrays)
                    metadata, values = read_packet(process.stdout, timeout=300)
                    if metadata.get("status") != "prediction":
                        raise RuntimeError("Native policy inference failed: " + str(metadata))
                    raw = values["raw_actions"]
                    if raw.shape != (10, 7) or not np.isfinite(raw).all():
                        raise ValueError("Native action chunk is malformed")
                    commands = np.ascontiguousarray(np.clip(np.asarray(raw, dtype=np.float32), -1., 1.))
                    summary["raw_chunk_clipped_elements"] += int(np.count_nonzero(np.abs(raw) > 1))
                    chunks.write(json.dumps({**metadata, "raw_actions": raw.tolist(), "environment_commands": commands.tolist()}, allow_nan=False) + "\n")
                    chunks.flush()
                    return {"actions": commands}
                except Exception as exc:
                    events.append(type(exc).__name__ + ": " + str(exc))
                    raise

        def env_factory(**kwargs):
            nonlocal environment
            if environment is not None:
                raise RuntimeError("QA requested more than one native environment")
            environment = ObservedEnv(**kwargs)
            return environment

        def omit_video(path, frames, fps):
            summary["omitted_video"] = {"file": Path(path).name, "frames": len(frames), "fps": fps}

        namespace = {"__name__": "__qa_frozen_official_libero__", "np": np, "math": math,
                     "dataclasses": dataclasses, "collections": collections, "logging": logging, "pathlib": __import__("pathlib"),
                     "benchmark": types.SimpleNamespace(get_benchmark_dict=lambda: {"libero_10": OneTaskSuite}),
                     "get_libero_path": native_libero.get_libero_path, "OffScreenRenderEnv": env_factory,
                     "image_tools": image_tools, "_websocket_client_policy": types.SimpleNamespace(WebsocketClientPolicy=lambda *_: PipeClient()),
                     "tqdm": types.SimpleNamespace(tqdm=lambda value: value), "imageio": types.SimpleNamespace(mimwrite=omit_video),
                     "LIBERO_DUMMY_ACTION": [0.] * 6 + [-1.], "LIBERO_ENV_RESOLUTION": 256}
        # dataclasses resolves annotations through its defining module.
        module = types.ModuleType(namespace["__name__"])
        module.__dict__.update(namespace)
        sys.modules[module.__name__] = module
        official_functions(ROOT / ".runtimes/sources/openpi-source/examples/libero/main.py",
                           {"Args", "eval_libero", "_get_libero_env", "_quat2axisangle"}, module.__dict__)
        args = module.Args(task_suite_name="libero_10", num_trials_per_task=1, seed=42,
                           num_steps_wait=10, replan_steps=5, resize_size=224, video_out_path=str(output / "video-omitted"))
        module.eval_libero(args)
        if events:
            raise RuntimeError("Official example caught an execution error: " + "; ".join(events))
        if not rows or (not rows[-1]["native_done"] and len(rows) != 520):
            raise RuntimeError("Reference ended before native termination or the fixed horizon")
        if any(name.startswith("local_platform") for name in sys.modules):
            raise RuntimeError("Reference unexpectedly imported platform implementation")
    except BaseException as exc:
        summary["errors"].append(type(exc).__name__ + ": " + str(exc))
        traceback.print_exc()
    finally:
        if environment is not None:
            try:
                environment.native.close()
            except Exception as exc:
                summary["errors"].append("Native close failed: " + str(exc))
        if process is not None:
            try:
                if process.poll() is None:
                    write_packet(process.stdin, {"operation": "close"})
                    process.wait(timeout=30)
                if process.returncode != 0:
                    summary["errors"].append("Policy child exit: " + str(process.returncode))
            except (BrokenPipeError, subprocess.TimeoutExpired, OSError):
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGTERM)
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.wait(timeout=10)
                summary["errors"].append("Policy child required forced cleanup")
        if policy_log is not None:
            policy_log.close()
        trace.close()
        chunks.close()
        summary.update(steps=len(rows), reward=sum(row["reward"] for row in rows),
                       success=bool(rows and rows[-1]["native_success"]),
                       terminated=bool(rows and (rows[-1]["native_done"] or rows[-1]["native_success"])),
                       truncated=len(rows) == 520 and not (rows[-1]["native_done"] or rows[-1]["native_success"]) if rows else False,
                       reference_trace_sha256=sha256(output / "reference-actions.jsonl"),
                       reference_chunks_sha256=sha256(output / "reference-chunks.jsonl"))
        save(output / "reference-summary.json", summary)
    return compare(baseline, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("preflight", "run", "compare"))
    parser.add_argument("--baseline", type=Path, default=ROOT / ".local-data/runs" / BASELINE_ID)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reference", type=Path)
    args = parser.parse_args()
    baseline = args.baseline.resolve()
    if args.command == "preflight":
        report = cpu_preflight(baseline)
        if args.output:
            if args.output.exists():
                raise ValueError("CPU evidence path already exists")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            save(args.output, report)
        print(json.dumps(report, indent=2))
        return 0
    if args.command == "run":
        if args.output is None:
            parser.error("run requires a new --output directory")
        report = run(baseline, args.output.resolve())
    else:
        if args.reference is None:
            parser.error("compare requires --reference")
        report = compare(baseline, args.reference.resolve())
    print(json.dumps({key: value for key, value in report.items() if key != "differences"}, indent=2))
    return 0 if report["within_tolerance"] else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    raise SystemExit(main())
