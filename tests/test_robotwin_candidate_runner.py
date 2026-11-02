"""Fault-injected orchestration tests; these are not native/model acceptance."""
import numpy as np
import pytest

from local_platform.robotwin_execution import runner
from local_platform.robotwin_execution.ledger import RoboTwinAdmissionLedger
from local_platform.robotwin_execution.policy import PolicyError


class BoundaryError(RuntimeError):
    def __init__(self, stage, *, cleanup_error=None):
        super().__init__(stage)
        self.stage, self.cleanup_error = stage, cleanup_error
        self.unstable = False


class Native:
    task_id = "stack_blocks_two"
    identity = {"synthetic": True, "task_id": task_id}

    def __init__(self, *, fail=None, close_error=False, success=False):
        self.returned_actions, self.fail, self.closed = 0, fail, False
        self.close_error, self.success = close_error, success

    def expert(self, seed, slot):
        return {"plan_success": self.fail != "expert", "check_success": True, "episode_info": {"info": {}}}

    def reset(self, seed, slot, info):
        if self.fail in {"setup", "instruction", "qualification"}:
            raise BoundaryError(self.fail)
        return {"instruction": "stack both blocks", "step_lim": 2, "eval_success": False, "take_action_cnt": 0}

    def observation(self):
        if self.fail == "observation":
            raise BoundaryError("observation")
        return {"joint_action": {"left_arm": np.zeros(6), "right_arm": np.ones(6),
                                 "left_gripper": .2, "right_gripper": .8},
                "observation": {name: {"rgb": np.zeros((2, 2, 3), dtype=np.uint8)}
                                for name in ("head_camera", "left_camera", "right_camera")}}

    def step(self, action):
        if self.fail == "first_action":
            raise BoundaryError("take_action")
        self.returned_actions += 1
        if self.fail in {"after_return", "evidence"}:
            raise BoundaryError("observation" if self.fail == "after_return" else "evidence")
        return {"eval_success": self.success, "take_action_cnt": self.returned_actions,
                "physics_steps": 50 * self.returned_actions}

    def close(self):
        self.closed = True
        if self.close_error:
            raise RuntimeError("teardown failed")


class Policy:
    def __init__(self, *, fail=False):
        self.count, self.fail, self.restored = 0, fail, False

    def export_state(self):
        return {"identity_sha256": "c" * 64, "rng": {"implementation": "threefry2x32", "key_data": [0, self.count]}, "forward_count": self.count}

    def restore_state(self, value):
        if self.count:
            raise PolicyError("Only a fresh process may restore state")
        self.count, self.restored = value["forward_count"], True

    def prepare_case(self, **metadata):
        pass

    def reset(self):
        pass

    def predict_chunk(self, observation):
        self.count += 1
        if self.fail:
            raise PolicyError("uncertain EOF")
        return np.zeros((50, 14), dtype=np.float32)


@pytest.fixture
def bound(tmp_path):
    ledger = RoboTwinAdmissionLedger(tmp_path / "ledger.sqlite3")
    state = ledger.bind(execution_id="execution", configuration_id="stack_blocks_two:easy", eval_seed=0,
                        protocol_sha256="a" * 64, configuration_sha256="b" * 64,
                        model_sha256="c" * 64, runtime_sha256=runner.hashlib.sha256(runner._json(Native.identity)).hexdigest(), max_steps=2)
    return ledger, state["stream_id"], tmp_path / "results"


@pytest.mark.parametrize("success", [False, True])
def test_native_completed_failure_is_counted_once_and_preserves_policy_cursor(bound, success):
    ledger, stream, root = bound
    native, policy = Native(success=success), Policy()
    first = runner.run_candidate(ledger, stream, native, policy, root)
    assert first["counted"] and first["success"] is success and native.closed
    assert len(first["images"]) == 6
    assert first["state"]["next_seed"] == 100001 and first["state"]["next_slot"] == 1
    fresh = Policy()
    runner.run_candidate(ledger, stream, Native(), fresh, root)
    assert fresh.restored and fresh.count == 2
    assert [slot["candidate_seed"] for slot in ledger.slots(stream)] == [100000, 100001]


@pytest.mark.parametrize("failure,outcome", [("expert", "expert_invalid"), ("setup", "setup_error"),
                                            ("observation", "zero_action_error"), ("first_action", "zero_action_error")])
def test_excluded_candidates_advance_seed_without_filling_slot(bound, failure, outcome):
    ledger, stream, root = bound
    result = runner.run_candidate(ledger, stream, Native(fail=failure), Policy(), root)
    assert result["outcome"] == outcome and not result["counted"]
    assert result["state"]["next_seed"] == 100001 and result["state"]["next_slot"] == 0


def test_exception_after_native_return_consumes_failed_slot(bound):
    ledger, stream, root = bound
    result = runner.run_candidate(ledger, stream, Native(fail="after_return"), Policy(), root)
    assert result["outcome"] == "rollout_error" and result["counted"]
    assert result["returned_actions"] == 1 and not result["success"]


@pytest.mark.parametrize("failure", ["instruction", "qualification", "evidence"])
def test_non_rollout_contract_or_evidence_failure_halts_same_candidate(bound, failure):
    ledger, stream, root = bound
    native = Native(fail=failure)
    result = runner.run_candidate(ledger, stream, native, Policy(), root)
    assert not result["counted"] and native.closed
    assert result["state"]["status"] == "halted" and result["state"]["next_seed"] == 100000


def test_uncertain_policy_transport_cannot_be_counted_or_skip_seed(bound):
    ledger, stream, root = bound
    result = runner.run_candidate(ledger, stream, Native(), Policy(fail=True), root)
    assert result["outcome"] == "worker_error" and not result["counted"]
    ledger.resume(stream, key="explicit-after-old-process-exit")
    fresh = Policy()
    retried = runner.run_candidate(ledger, stream, Native(), fresh, root)
    assert retried["token"]["candidate_seed"] == 100000 and retried["token"]["attempt"] == 2
    assert fresh.count == 1  # Starts from original pre-candidate RNG, not uncertain count=1.


def test_cleanup_failure_is_atomic_with_counted_slot_and_next_seed(bound):
    ledger, stream, root = bound
    result = runner.run_candidate(ledger, stream, Native(close_error=True), Policy(), root)
    assert result["counted"] and result["state"]["status"] == "halted"
    assert result["state"]["next_slot"] == 1 and result["state"]["next_seed"] == 100001
    ledger.resume(stream, key="cleanup-confirmed")
    assert ledger.state(stream)["next_seed"] == 100001


def test_trace_write_failure_is_infrastructure_halt_even_after_native_success(bound, monkeypatch):
    ledger, stream, root = bound
    original = runner._json

    def disk_failure(value):
        if isinstance(value, dict) and "chunk_offset" in value:
            raise OSError("trace device failed")
        return original(value)

    monkeypatch.setattr(runner, "_json", disk_failure)
    native = Native(success=True)
    result = runner.run_candidate(ledger, stream, native, Policy(), root)
    assert native.closed and result["outcome"] == "worker_error" and not result["counted"]
    assert result["returned_actions"] == 1


def test_policy_cursor_tamper_blocks_dispatch_before_any_native_action(bound):
    ledger, stream, root = bound
    first = runner.run_candidate(ledger, stream, Native(), Policy(), root)
    from pathlib import Path
    cursor = next(item for item in first["references"] if Path(item["path"]).name == "policy-after.json")
    Path(cursor["path"]).write_text("{}")
    with pytest.raises(ValueError, match="digest"):
        runner.run_candidate(ledger, stream, Native(), Policy(), root)
    assert ledger.state(stream)["status"] == "ready" and len(ledger.slots(stream)) == 1


def test_existing_rng_stream_cannot_start_a_different_configuration(bound):
    ledger, stream, root = bound
    policy, native = Policy(), Native()
    policy.count = 3
    with pytest.raises(ValueError, match="initial policy RNG"):
        runner.run_candidate(ledger, stream, native, policy, root)
    assert native.closed and ledger.state(stream)["status"] == "ready"


def test_result_to_ledger_crash_recovers_counted_failure_without_model_replay(bound, monkeypatch):
    ledger, stream, root = bound
    finish = ledger.finish_candidate
    monkeypatch.setattr(ledger, "finish_candidate", lambda *a, **kw: (_ for _ in ()).throw(OSError("process crashed before commit")))
    with pytest.raises(OSError):
        runner.run_candidate(ledger, stream, Native(), Policy(), root)
    assert ledger.state(stream)["status"] == "running"
    monkeypatch.setattr(ledger, "finish_candidate", finish)
    recovered = runner.recover_finished_candidate(ledger, stream, root)
    assert recovered["recovered_without_model_replay"] and recovered["counted"] and not recovered["success"]
    assert ledger.state(stream)["next_slot"] == 1
    assert runner.recover_finished_candidate(ledger, stream, root) is None


def test_cancellation_preserves_same_seed_and_original_rng_on_explicit_resume(bound):
    ledger, stream, root = bound
    native = Native()
    stopped = runner.run_candidate(ledger, stream, native, Policy(), root,
                                   cancelled=lambda: native.returned_actions == 1)
    assert stopped["outcome"] == "cancelled" and not stopped["counted"]
    assert stopped["state"]["next_seed"] == 100000
    ledger.resume(stream, key="old-worker-confirmed-exited")
    resumed = runner.run_candidate(ledger, stream, Native(), Policy(), root)
    assert resumed["token"]["attempt"] == 2 and resumed["counted"]
