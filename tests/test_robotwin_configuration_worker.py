"""Synthetic configuration orchestration only; no simulator/model acceptance."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

import pytest

from local_platform.evaluation_protocols.planning import expand_plan
from local_platform.robotwin_execution import worker
from local_platform.robotwin_execution.ledger import RoboTwinAdmissionLedger
from test_robotwin_candidate_runner import Native, Policy


@pytest.fixture
def configured(tmp_path, monkeypatch):
    plan = expand_plan("robotwin-easy-hard.v2", task_ids=["stack_blocks_two"],
                       groups={"difficulty": ["easy"]}, overrides={"episodes": 2})
    config = plan["configurations"][0]
    plan_path = tmp_path / "plan.json"
    plan_path.write_text(json.dumps(plan))
    identity = {"synthetic": True, "task_id": config["task_id"], "difficulty": "easy",
                "protocol_sha256": plan["protocol"]["sha256"], "step_lim": config["max_steps"],
                "source_path": str(tmp_path)}
    python = Path(sys.executable)
    binding = {"schema": "synthetic-test-binding", "python": str(python.parent.resolve() / python.name),
               "python_executable_sha256": hashlib.sha256(python.read_bytes()).hexdigest()}
    model_sha = worker.binding_identity(binding)
    model_path = tmp_path / "model-binding.json"
    model_path.write_text(json.dumps(binding))
    database = tmp_path / "ledger.sqlite3"
    ledger = RoboTwinAdmissionLedger(database)
    state = ledger.bind(execution_id="synthetic-execution", configuration_id=config["id"], eval_seed=0,
                        protocol_sha256=plan["protocol"]["sha256"], configuration_sha256=config["sha256"],
                        model_sha256=model_sha, runtime_sha256=worker._digest(identity), max_steps=config["max_steps"])
    root = tmp_path / "streams" / state["stream_id"]
    output = tmp_path / "runs" / "test-run"
    root.mkdir(parents=True)
    output.mkdir(parents=True)
    request = {"schema": worker.SCHEMA, "run_id": output.name, "plan_path": str(plan_path),
               "plan_sha256": plan["sha256"], "configuration_id": config["id"], "eval_seed": 0,
               "requested_slots": 2, "ledger_path": str(database), "stream_id": state["stream_id"],
               "runtime_identity": identity, "model_binding_path": str(model_path), "model_sha256": model_sha,
               "model_python": binding["python"], "output_root": str(root), "run_output": str(output),
               "max_candidates": 4, "max_wall_seconds": 300, "candidate_wall_seconds": 60,
               "capture": False, "resume": False, "lease_fds": []}
    events, natives, policies = [], [], []

    class SyntheticNative(Native):
        def __init__(self, *args):
            super().__init__(success=False)
            self.identity = identity
            natives.append(self)

        def reset(self, seed, slot, info):
            events.append((seed, slot))
            return {**super().reset(seed, slot, info), "step_lim": config["max_steps"]}

        def step(self, action):
            result = super().step(action)
            return {**result, "take_action_cnt": config["max_steps"]}

    class SyntheticPolicy(Policy):
        def __init__(self, command, identity_sha256, **kwargs):
            super().__init__()
            self.command, self.options = command, kwargs
            policies.append(self)

        def export_state(self):
            return {**super().export_state(), "identity_sha256": model_sha}

        def close(self):
            self.closed = True

    monkeypatch.setattr(worker, "NativeRoboTwin", SyntheticNative)
    monkeypatch.setattr(worker, "JsonPolicyProcess", SyntheticPolicy)
    monkeypatch.setattr(worker, "runtime_identity", lambda *args: deepcopy(identity))
    return request, ledger, events, natives, policies


def test_selected_prefix_preserves_failures_and_official_denominator(configured):
    request, ledger, events, natives, policies = configured
    result = worker.execute(request)
    assert result["execution_status"] == "completed"
    assert result["official_denominator"] == 100 and result["summary"]["missing_official_slots"] == 98
    assert result["requested_slots"] == 2 and result["summary"]["successes"] == 0
    assert events == [(100000, 0), (100001, 1)]
    assert all(item.closed for item in natives + policies)
    assert policies[0].command[:5] == [request["model_python"], "-u", "-m", "local_platform.robotwin_execution.policy", "worker"]
    assert policies[0].options["bind_parent"] and policies[0].options["pass_fds"]
    worker.execute(request)
    assert len(events) == 2  # Completed failures cannot be replayed to success.


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(requested_slots=1),
    lambda r: r.update(model_command=[sys.executable, "-c", "print('unbound')"]),
    lambda r: r.update(plan_sha256="a" * 64),
    lambda r: r["runtime_identity"].update(step_lim=1),
    lambda r: r.update(model_python="/usr/bin/false"),
])
def test_unfrozen_selection_or_command_fails_before_model(configured, mutate):
    request, _, events, _, policies = configured
    mutate(request)
    with pytest.raises(ValueError):
        worker.execute(request)
    assert not events and not policies


def test_rejected_candidates_consume_cumulative_budget(configured, monkeypatch):
    request, ledger, events, natives, policies = configured
    original = worker.NativeRoboTwin

    def rejected(*args):
        value = original(*args)
        value.fail = "expert"
        return value

    monkeypatch.setattr(worker, "NativeRoboTwin", rejected)
    result = worker.execute(request)
    assert result["execution_status"] == "budget_exhausted"
    assert result["state"]["next_seed"] == 100004 and result["state"]["completed_slots"] == 0
    assert len(ledger.attempts(request["stream_id"])) == 4
    again = worker.execute(dict(request, resume=True))
    assert again["budget"]["used_candidates"] == 4 and len(natives) == 4
    with pytest.raises(ValueError, match="immutable"):
        worker.execute(dict(request, max_candidates=5))
    extended = worker.execute(dict(request, max_candidates=5, resume=True))
    assert extended["budget"]["used_candidates"] == 5
    with pytest.raises(ValueError, match="immutable"):
        worker.execute(dict(request, resume=True))


def test_killed_attempt_keeps_its_entire_wall_reservation(configured):
    request, *_ = configured
    request.update(max_wall_seconds=61)
    budget = worker.ConfigurationBudget(request)
    assert budget.reserve() == 60
    restarted = worker.ConfigurationBudget(request)
    assert restarted.reserve() == 1
    assert worker.ConfigurationBudget(request).reserve() is None
    assert restarted.state()["used_candidates"] == 2


def test_finished_result_is_reconciled_before_any_physical_replay(configured, monkeypatch):
    request, ledger, events, *_ = configured
    original = RoboTwinAdmissionLedger.finish_candidate
    calls = 0

    def crash(self, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("Synthetic result-to-ledger crash")
        return original(self, *args, **kwargs)

    monkeypatch.setattr(RoboTwinAdmissionLedger, "finish_candidate", crash)
    with pytest.raises(RuntimeError, match="Synthetic"):
        worker.execute(request)
    assert ledger.state(request["stream_id"])["status"] == "running"
    resumed = worker.execute(dict(request, resume=True))
    assert resumed["recovered_candidate"] and resumed["execution_status"] == "completed"
    assert events == [(100000, 0), (100001, 1)]


def test_uncertain_attempt_requires_explicit_same_seed_resume(configured, monkeypatch):
    request, ledger, events, *_ = configured
    original = worker.run_candidate

    def uncertain(*args, **kwargs):
        args[3].fail = True
        return original(*args, **kwargs)

    monkeypatch.setattr(worker, "run_candidate", uncertain)
    first = worker.execute(request)
    assert first["execution_status"] == "halted" and first["state"]["next_seed"] == 100000
    worker.execute(request)
    assert events == [(100000, 0)]
    monkeypatch.setattr(worker, "run_candidate", original)
    result = worker.execute(dict(request, resume=True))
    assert result["execution_status"] == "completed"
    assert events == [(100000, 0), (100000, 0), (100001, 1)]
    assert [row["attempt"] for row in ledger.attempts(request["stream_id"])] == [1, 2, 1]


def test_final_selected_slot_cleanup_error_cannot_report_completion(configured, monkeypatch):
    request, _, events, natives, _ = configured
    original = worker.NativeRoboTwin

    def fail_last_cleanup(*args):
        value = original(*args)
        value.close_error = len(natives) == 2
        return value

    monkeypatch.setattr(worker, "NativeRoboTwin", fail_last_cleanup)
    result = worker.execute(request)
    assert len(result["slots"]) == 2 and result["execution_status"] == "halted"
    assert result["state"]["halt_reason"] == "cleanup_error"
