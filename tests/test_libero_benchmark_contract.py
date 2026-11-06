"""Benchmark defaults and native actions must not inherit model-author recipes."""
from copy import deepcopy
import hashlib
import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.evaluation_protocols import expand_plan, get_protocol
from local_platform.protocol_execution.contract import BENCHMARK_PROFILE, execution_conditions
from local_platform.protocol_execution.native import BenchmarkLiberoAdapter
from local_platform.protocol_execution.task_worker import verify_replay
from local_platform.vla.checkpoint_bridge import SOURCE_ACTION_PROFILE


def test_benchmark_defaults_and_custom_full_state_coverage_are_distinct():
    descriptor = get_protocol(BENCHMARK_PROFILE)
    task = descriptor["configurations"][0]["id"]
    plan = expand_plan(BENCHMARK_PROFILE, task_ids=[task])
    config = plan["configurations"][0]
    assert (config["episodes"], config["max_steps"], config["warmup_steps"], config["camera_height"]) == (20, 600, 5, 128)
    assert config["warmup_action"] == [0.] * 7
    assert [c["scenario"]["init_state_index"] for c in plan["cases"]] == list(range(20))
    assert plan["classification"] == "official_subset"
    conditions = execution_conditions(plan["cases"][0], config, BENCHMARK_PROFILE)
    assert not conditions["success_after_warmup_scored"]
    assert conditions["seed_binding"]["rule"] == "task_session_seed_once"
    assert conditions["seed_binding"]["policy_seed"] == 10000
    full = expand_plan(BENCHMARK_PROFILE, task_ids=[task], overrides={"episodes": 50})
    assert full["classification"] == "custom"
    assert [c["scenario"]["init_state_index"] for c in full["cases"]] == list(range(50))


def test_benchmark_native_command_keeps_fractional_gripper_and_native_done():
    adapter = object.__new__(BenchmarkLiberoAdapter)
    actual = []
    def step(action):
        actual.append(action.copy())
        adapter.env.sim.data.time += .05
        return {"native": 1}, 0., False, {}
    adapter.env = NS(step=step, sim=NS(data=NS(time=0.)), env=NS(model_timestep=.002))
    adapter.time_origin, adapter.steps = 0., 0
    raw = [0.1, -.2, .3, -.4, .5, -.6, .25]
    result = adapter.step({"source": {"profile": SOURCE_ACTION_PROFILE, "values": raw}})
    np.testing.assert_array_equal(actual[0], np.asarray(raw, dtype=np.float32))
    assert not result.success and not result.terminated and result.command[-1] == .25


def test_replay_rejects_changed_actions_even_when_success_is_identical(tmp_path):
    row = {"step": 1, "action": [.1] * 7, "observation_summary": {"hash": "a"}, "state_after": [1.]}
    raw = (json.dumps(row) + "\n").encode()
    left, right = tmp_path / "old.jsonl", tmp_path / "new.jsonl"
    left.write_bytes(raw); right.write_bytes(raw)
    episode = {"case_id": "case-1", "steps": 1, "success": False, "native_success": False,
               "trace": {"sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}}
    previous = {"execution_status": "completed", "episodes": [episode]}
    current = deepcopy(previous)
    verify_replay(previous, current, left, right)
    row["action"][0] = .2
    right.write_text(json.dumps(row) + "\n")
    with pytest.raises(ValueError, match="action/observation changed"):
        verify_replay(previous, current, left, right)
    right.write_bytes(raw)
    left.write_bytes(raw.replace(b'0.1', b'0.2'))
    right.write_bytes(left.read_bytes())
    with pytest.raises(ValueError, match="trace changed"):
        verify_replay(previous, current, left, right)


def test_task_stream_reuses_environment_and_keeps_replay_runtime_outside_case(tmp_path, monkeypatch):
    import sys
    from local_platform.protocol_execution import task_worker as stream
    seeds, constructed, closed = [], [], []
    monkeypatch.setitem(sys.modules, "torch", NS(manual_seed=lambda seed: seeds.append(seed)))
    cases = [{"case_id": f"case-{n}", "configuration_id": "task", "eval_seed": 10000,
              "scenario": {"init_state_index": n}} for n in range(2)]
    protocol = {"initial_state_indices": [0], "protocol_execution": {"seed_binding": {"policy_seed": 10000}}}
    def inputs(request):
        case = next(case for case in cases if case["case_id"] == request["case_id"])
        return ({"cases": cases}, case, {}, {"id": BENCHMARK_PROFILE}, {}, {},
                {**protocol, "initial_state_indices": [case["scenario"]["init_state_index"]]}, {})
    monkeypatch.setattr(stream.worker, "inputs", inputs)
    def factory(case, config, integration, protocol, directory, identity):
        constructed.append(directory)
        (directory / "libero-config").mkdir()
        (directory / "unused-datasets").mkdir()
        return NS(initial_states=[np.asarray([0.]), np.asarray([1.])], protocol=protocol,
                  close=lambda: closed.append(True))
    def result(case_id):
        raw = b'{"step":1,"action":[0.25]}\n'
        return raw, {"execution_status": "completed", "episodes": [{"case_id": case_id,
            "trace": {"path": "policy-actions.jsonl", "sha256": hashlib.sha256(raw).hexdigest(), "size_bytes": len(raw)}}]}
    prior_raw, prior = result("case-0")
    prior_path = tmp_path / "prior.jsonl"; prior_path.write_bytes(prior_raw)
    used = []
    def execute_case(request, adapter_factory, keep_adapter, client_factory=None):
        assert keep_adapter
        _, case, config, _, _, integration, protocol, identity = inputs(request)
        directory = __import__("pathlib").Path(request["output_dir"])
        directory.mkdir(exist_ok=True)
        used.append(adapter_factory(case, config, integration, protocol, directory, identity))
        raw, report = result(case["case_id"])
        (directory / "policy-actions.jsonl").write_bytes(raw)
        return report
    request = {"schema_version": "libero-protocol-task-execution-request.v1", "policy_config": {},
        "tasks": [{"case_id": case["case_id"], "output_dir": str(tmp_path / ("replay" if n == 0 else "pending")),
                   "policy_identity": {"integration_plan": {}}, "replay_result": prior if n == 0 else None,
                   "replay_trace_path": str(prior_path) if n == 0 else None}
                  for n, case in enumerate(cases)]}
    progress = stream.execute_stream(request, tmp_path, execute_case=execute_case, adapter_factory=factory)
    assert progress["status"] == "completed"
    assert progress["replayed_case_ids"] == ["case-0"] and progress["completed_case_ids"] == ["case-1"]
    assert len(constructed) == 1 and seeds == [10000] and closed == [True]
    assert used[0] is used[1]
    assert (tmp_path / "native-environment/libero-config").is_dir()
    assert not (tmp_path / "replay").exists() and prior_path.read_bytes() == prior_raw
