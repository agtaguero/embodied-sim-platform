#!/usr/bin/env python3
"""Differential native test against the pinned benchmark's actual metric function.

Run with the installed LIBERO Python. No model is loaded: an identical finite
action tape isolates benchmark behavior from policy inference. This is not a
model score or model qualification. Native state and pixels are checked at every
transition, including two successive saved-state resets in one environment.
"""
from __future__ import annotations

import argparse
import ast
import gc
import hashlib
import json
from pathlib import Path
import random
import sys
import time
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))


def run(source, output, steps=600, episodes=2):
    import numpy as np
    import torch
    from local_platform.evaluation_protocols import expand_plan
    from local_platform.protocol_execution.contract import BENCHMARK_PROFILE, REFERENCE_SOURCE_FILES, execution_conditions
    from local_platform.integration import resolve_binding, make_evaluation_protocol
    from local_platform.protocol_execution.native import create_adapter, runtime_identity
    from local_platform.runners import libero as runner
    from local_platform.vla.checkpoint_bridge import SOURCE_ACTION_PROFILE

    source, output = Path(source).resolve(), Path(output).resolve()
    output.mkdir(parents=True, exist_ok=False)
    seed = 10000
    task = runner.TASK_ENTRIES[0]
    plan = expand_plan(BENCHMARK_PROFILE, task_ids=[task["id"]], overrides={"episodes": episodes, "max_steps": steps})
    config = plan["configurations"][0]
    model = {"id": "differential-tape", "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY"}
    fixed = {"model_id": model["id"], "model_manifest_sha256": "a" * 64, "weights_sha256": "b" * 64}
    def bind(case):
        options = {"benchmark_id": "libero", "episodes": 1, "seed": seed, "max_steps": steps,
                   "init_state_index": case["scenario"]["init_state_index"], "robot_id": "Panda", "control_mode": "OSC_POSE"}
        task_info = {"id": task["id"], "benchmark_id": "libero", "suite": config["groups"]["suite"]}
        integration = resolve_binding(model, task_info, options)
        protocol = make_evaluation_protocol(model, task_info, options, binding=integration)
        protocol.update(warmup_steps=5, warmup_action=[0.] * 7,
                        protocol_execution=execution_conditions(case, config, BENCHMARK_PROFILE),
                        native_camera_size=128, policy_lifecycle="task_session")
        return {**fixed, "integration_plan": integration, "protocol": protocol}
    identity = runtime_identity(str(source))
    runner._configure_source(output, str(source))
    from libero.libero import benchmark
    from libero.libero.envs import OffScreenRenderEnv, DummyVectorEnv
    suite, index, native_task = runner.native_task(benchmark, task)

    def control_seed():
        random.seed(seed); np.random.seed(seed); torch.manual_seed(seed)

    def command(n):
        # Continuous gripper values exercise the old generic sign conversion bug.
        return np.asarray([.15 * np.sin(n / 13), .12 * np.cos(n / 17), -.04,
                           .07 * np.sin(n / 19), 0., .03, .25 * np.sin(n / 11)], dtype=np.float32)

    def instrument(env, records):
        native_step, native_reset, native_state = env.step, env.reset, env.set_init_state
        def reset():
            records.append({"event": "reset"})
            return native_reset()
        def set_state(state):
            obs = native_state(state)
            records.append({"event": "set_init_state", "state": hashlib.sha256(np.asarray(state, dtype="<f8").tobytes()).hexdigest()})
            return obs
        def step(action):
            obs, reward, done, info = native_step(action)
            records.append({"event": "step", "action": np.asarray(action).tolist(), "done": bool(done),
                "reward": float(reward), "state": hashlib.sha256(np.asarray(env.sim.get_state().flatten(), dtype="<f8").tobytes()).hexdigest(),
                "images": {key: hashlib.sha256(obs[key].tobytes()).hexdigest()
                           for key in ("agentview_image", "robot0_eye_in_hand_image")}})
            return obs, reward, done, info
        env.reset, env.set_init_state, env.step = reset, set_state, step
        return env

    official = []
    class Policy:
        def get_action(self, data):
            action = command(self.counter)
            self.counter += 1
            return np.asarray([action])
    class Algo:
        policy = Policy()
        def eval(self): pass
        def reset(self): self.policy.counter = 0
    class Timer:
        def __enter__(self): self.start = time.monotonic(); return self
        def __exit__(self, *args): pass
        def get_elapsed_time(self): return time.monotonic() - self.start
    metric_path = source / "libero/lifelong/metric.py"
    raw = metric_path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != REFERENCE_SOURCE_FILES["libero/lifelong/metric.py"]:
        raise ValueError("Pinned official metric source changed")
    # Execute the exact upstream function body, bypassing unrelated training
    # imports; observation conversion is deliberately identity for the fixed tape.
    function = next(node for node in ast.parse(raw).body if isinstance(node, ast.FunctionDef) and node.name == "evaluate_one_task_success")
    namespace = {"np": np, "torch": torch, "os": __import__("os"), "time": time, "gc": gc, "Timer": Timer,
                 "DummyVectorEnv": DummyVectorEnv, "raw_obs_to_tensor_obs": lambda obs, *_: obs,
                 "OffScreenRenderEnv": lambda **kw: instrument(OffScreenRenderEnv(**kw), official)}
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(metric_path), "exec"), namespace)
    cfg = NS(lifelong=NS(algo="Multitask"), eval=NS(use_mp=False, num_procs=1, n_eval=episodes, max_steps=steps),
             data=NS(img_h=128, img_w=128), bddl_folder=str(source / "libero/libero/bddl_files"),
             init_states_folder=str(source / "libero/libero/init_files"))
    control_seed()
    expected_rate = namespace[function.name](cfg, Algo(), native_task, None, 0)

    actual, outcomes = [], []
    control_seed()
    adapter = None
    try:
        for case in plan["cases"]:
            policy = bind(case)
            if adapter is None:
                adapter = create_adapter(case, config, policy["integration_plan"], policy["protocol"], output, identity)
                instrument(adapter.env, actual)
            else:
                adapter.protocol = policy["protocol"]
            adapter.reset(seed, 0)
            success = False
            for n in range(steps):
                transition = adapter.step({"source": {"profile": SOURCE_ACTION_PROFILE, "values": command(n).tolist()}})
                if transition.success:
                    success = True
                    break
            outcomes.append(success)
    finally:
        if adapter is not None:
            adapter.close()
    mismatch = next((i for i, (a, b) in enumerate(zip(official, actual)) if a != b), None)
    passed = mismatch is None and len(official) == len(actual) and sum(outcomes) / episodes == expected_rate
    report = {"schema": "libero-benchmark-native-differential.v1", "passed": passed,
        "reference": str(metric_path), "reference_sha256": hashlib.sha256(raw).hexdigest(),
        "runtime_identity": identity, "profile": BENCHMARK_PROFILE, "task_id": task["id"],
        "seed": seed, "episodes": episodes, "scored_step_limit": steps, "native_camera": [128, 128],
        "official_transitions": len(official), "platform_transitions": len(actual), "first_mismatch": mismatch,
        "official_success_rate": expected_rate, "platform_success_rate": sum(outcomes) / episodes,
        "model_forward_executed": False, "official_model_score": False,
        "official_evidence_sha256": hashlib.sha256(json.dumps(official, sort_keys=True).encode()).hexdigest(),
        "platform_evidence_sha256": hashlib.sha256(json.dumps(actual, sort_keys=True).encode()).hexdigest()}
    (output / "result.json").write_text(json.dumps(report, indent=2) + "\n")
    if not passed:
        (output / "mismatch.json").write_text(json.dumps({"official": official[mismatch] if mismatch is not None else None,
            "platform": actual[mismatch] if mismatch is not None else None}, indent=2) + "\n")
        raise ValueError("Native benchmark differential failed; see result.json")
    print(json.dumps({key: report[key] for key in ("passed", "episodes", "scored_step_limit", "platform_transitions")}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--steps", type=int, default=600)
    parser.add_argument("--episodes", type=int, default=2)
    args = parser.parse_args()
    run(args.source, args.output, args.steps, args.episodes)
