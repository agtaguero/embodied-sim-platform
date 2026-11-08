"""A benchmark task owns one environment and one model RNG stream.

Case artifacts keep their existing format. Recovery executes and checks the
completed prefix without publishing replacement scores, then continues the
first unfinished case. A mismatch stops the stream instead of changing samples.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import random
import signal
import sys
from types import SimpleNamespace

from . import worker
from .contract import BENCHMARK_PROFILE, MAX_REQUEST_BYTES
from .native import create_adapter, full_state_snapshot
from local_platform.evaluation_limits import MAX_ACTION_TRACE_BYTES


def atomic_json(path, value):
    path = Path(path)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w") as stream:
        json.dump(value, stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
        stream.flush()
        import os
        os.fsync(stream.fileno())
    temporary.replace(path)


def verify_replay(previous, current, previous_trace, current_trace):
    """Compare native evidence, excluding transport IDs and elapsed wall time."""
    old, new = previous["episodes"][0], current["episodes"][0]
    if previous["execution_status"] != "completed" or current["execution_status"] != "completed":
        raise ValueError("Only completed benchmark cases may be reconstructed")
    fields = ("case_id", "success", "native_success", "steps", "termination", "reward", "init_state_index",
              "initial_observation", "final_observation", "reference_state_sha256", "restored_full_state",
              "initial_full_state", "warmup_transitions", "simulation_time_seconds")
    for key in fields:
        if old.get(key) != new.get(key):
            raise ValueError("Completed benchmark prefix differs at episode." + key)
    keys = ("step", "observation_summary", "action", "native_success", "native_done", "state_after",
            "simulation_time_seconds", "physics_steps", "chunk_offset", "prediction_horizon", "execution_horizon")
    from itertools import zip_longest
    with Path(previous_trace).open("rb") as left, Path(current_trace).open("rb") as right:
        digest, size = hashlib.sha256(), 0
        for before, after in zip_longest(left, right):
            if before is None or after is None:
                raise ValueError("Completed benchmark prefix action count changed")
            digest.update(before)
            size += len(before)
            if size > MAX_ACTION_TRACE_BYTES:
                raise ValueError("Replay trace exceeds its bounded artifact budget")
            a, b = json.loads(before), json.loads(after)
            if any(a.get(key) != b.get(key) for key in keys):
                raise ValueError("Completed benchmark prefix action/observation changed")
        if digest.hexdigest() != old["trace"]["sha256"] or size != old["trace"]["size_bytes"]:
            raise ValueError("Persisted completed benchmark trace changed")


def replay_client(previous, trace_path):
    """Replay committed commands; never re-infer already-scored model actions."""
    raw = Path(trace_path).read_bytes()
    trace = previous["episodes"][0]["trace"]
    if (len(raw) > MAX_ACTION_TRACE_BYTES or len(raw) != trace["size_bytes"]
            or hashlib.sha256(raw).hexdigest() != trace["sha256"]):
        raise ValueError("Persisted completed benchmark trace changed")
    rows = [json.loads(row) for row in raw.splitlines()]

    class ReplayClient:
        def __init__(self, *args): self.index = 0
        def describe(self, **kwargs): return None
        def open_episode(self, *args, **kwargs): return "replay"
        def act_observation(self, context, env, episode, sequence, observation, **kwargs):
            if self.index >= len(rows):
                raise ValueError("Replay requested more commands than the committed prefix")
            row = rows[self.index]
            if (row["step"] != sequence or worker.observation_summary(observation, 128) != row["observation_summary"]):
                raise ValueError("Native replay observation differs before action " + str(sequence))
            self.index += 1
            from local_platform.integration.bindings import OUTPUT_PROFILE
            return SimpleNamespace(action_profile=OUTPUT_PROFILE, action=row["semantic_action"],
                payload_sha256=row["observation_payload_sha256"], inference_seq=row["inference_seq"],
                chunk_id=row["chunk_id"], chunk_offset=row["chunk_offset"],
                prediction_horizon=row["prediction_horizon"], execution_horizon=row["execution_horizon"],
                prediction_compute_ns=0)
        def close_episode(self, *args, **kwargs):
            if self.index != len(rows):
                raise ValueError("Replay ended before all committed commands were consumed")
        def close(self): pass
    return ReplayClient


def _prune_replay(directory):
    """Only remove this invocation's scratch files after successful comparison."""
    files = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or path.is_symlink():
            raise ValueError("Unexpected replay artifact")
        files.append({"path": path.name, "size_bytes": path.stat().st_size,
                      "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    atomic_json(directory.parent / (directory.name + "-cleanup.json"), {"files": files,
                "reason": "verified completed-prefix replay; original case evidence retained"})
    for item in files:
        (directory / item["path"]).unlink()
    directory.rmdir()


def execute_stream(request, output, *, execute_case=None, adapter_factory=None):
    from local_platform.runners.libero import asset_hash_session
    # inputs(), adapter construction and end-of-case checks share this scope.
    # They still rescan paths/metadata and reject content drift. Nothing is
    # cached between task processes or later resume invocations.
    with asset_hash_session():
        return _execute_stream(request, output, execute_case=execute_case, adapter_factory=adapter_factory)


def _execute_stream(request, output, *, execute_case=None, adapter_factory=None):
    import numpy as np
    import torch
    execute_case = execute_case or worker.execute
    output = Path(output)
    if request.get("schema_version") != "libero-protocol-task-execution-request.v1":
        raise ValueError("Unknown benchmark task stream request")
    tasks = request.get("tasks")
    if not isinstance(tasks, list) or not 1 <= len(tasks) <= 50:
        raise ValueError("A benchmark task stream requires 1..50 ordered saved states")
    requests, frozen_cases, seeds = [], [], []
    seen_pending = False
    for item in tasks:
        case_request = {key: deepcopy(value) for key, value in request.items() if key != "tasks"}
        case_request.update(schema_version="libero-protocol-execution-request.v1", case_id=item["case_id"],
                            output_dir=item["output_dir"])
        config = case_request["policy_config"]
        config["model_identity"] = item["policy_identity"]
        config["integration_plan"] = item["policy_identity"]["integration_plan"]
        case_request["integration_plan"] = config["integration_plan"]
        frozen, case, configuration, descriptor, _, _, protocol, identity = worker.inputs(case_request)
        if descriptor["id"] != BENCHMARK_PROFILE:
            raise ValueError("Task session only supports the benchmark-owned profile")
        if item.get("replay_result") is not None:
            if seen_pending:
                raise ValueError("Recovery must be a contiguous completed prefix")
            case_request.update(capture=False, capture_mode="none", replay_prefix=True)
        else:
            seen_pending = True
        requests.append(case_request)
        frozen_cases.append(case)
        seeds.append(protocol["protocol_execution"]["seed_binding"]["policy_seed"])
    first = frozen_cases[0]
    selected = [case for case in frozen["cases"] if case["configuration_id"] == first["configuration_id"]
                and case["eval_seed"] == first["eval_seed"]]
    if frozen_cases != selected or len(set(seeds)) != 1:
        raise ValueError("Task stream must preserve its complete ordered case set and one seed")
    random.seed(seeds[0])
    np.random.seed(seeds[0])
    torch.manual_seed(seeds[0])
    # Seed before construction, exactly once; reset() never rewinds these streams.
    adapter = None

    def persistent(case, configuration, integration, protocol, directory, identity):
        nonlocal adapter
        if adapter is None:
            runtime_dir = output / "native-environment"
            runtime_dir.mkdir(exist_ok=True)
            adapter = (adapter_factory or create_adapter)(case, configuration, integration, protocol, runtime_dir, identity)
        else:
            adapter.protocol = protocol
            state = adapter.initial_states[case["scenario"]["init_state_index"]]
            adapter.frozen_reference_state_sha256 = full_state_snapshot(state)["sha256"]
        return adapter

    progress = {"status": "running", "completed_case_ids": [], "replayed_case_ids": [], "error": None,
                "active_case_id": None, "replay_active_case_id": None}
    atomic_json(output / "progress.json", progress)
    try:
        for item, case_request in zip(tasks, requests):
            replay = item.get("replay_result") is not None
            progress.update(active_case_id=None if replay else item["case_id"],
                            replay_active_case_id=item["case_id"] if replay else None)
            atomic_json(output / "progress.json", progress)
            kwargs = {"adapter_factory": persistent, "keep_adapter": True}
            if replay:
                kwargs["client_factory"] = replay_client(item["replay_result"], item["replay_trace_path"])
            result = execute_case(case_request, **kwargs)
            directory = Path(item["output_dir"])
            if item.get("replay_result") is not None:
                atomic_json(directory / "replay-result.json", result)
                verify_replay(item["replay_result"], result, item["replay_trace_path"],
                              directory / result["episodes"][0]["trace"]["path"])
                _prune_replay(directory)
                progress["replayed_case_ids"].append(item["case_id"])
            else:
                atomic_json(directory / "result.json", result)
                if result["execution_status"] == "completed":
                    progress["completed_case_ids"].append(item["case_id"])
                else:
                    progress["failed_case_id"] = item["case_id"]
            if result["execution_status"] != "completed":
                raise RuntimeError("Benchmark stream stopped after execution error: " + str(result["episodes"][0].get("error")))
            progress.update(active_case_id=None, replay_active_case_id=None)
            atomic_json(output / "progress.json", progress)
        progress["status"] = "completed"
    except BaseException as exc:
        progress.update(status="failed", error={"type": type(exc).__name__, "detail": str(exc)[:1000]})
    finally:
        progress.update(active_case_id=None, replay_active_case_id=None)
        if adapter is not None:
            try:
                adapter.close()
            except Exception as exc:
                progress.update(status="failed", error={"type": type(exc).__name__, "detail": str(exc)[:1000]})
        atomic_json(output / "progress.json", progress)
    return progress


def main():
    if sys.platform == "linux":
        import ctypes
        parent = os.getppid()
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise RuntimeError("Cannot install task-worker parent-death signal")
        if parent != os.getppid():
            raise SystemExit("Parent exited")
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", required=True)
    parser.add_argument("--output-dir", required=True)
    args = parser.parse_args()
    def interrupted(signum, frame):
        raise InterruptedError("Benchmark task stream interrupted")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    request = worker.read_json(args.request, MAX_REQUEST_BYTES)
    result = execute_stream(request, args.output_dir)
    print(json.dumps({"status": result["status"], "completed": len(result["completed_case_ids"])}), flush=True)
    return 0 if result["status"] == "completed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
