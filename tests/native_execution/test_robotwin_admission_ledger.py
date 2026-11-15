"""Native serial selection and crash recovery without simulator/model imports."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import sqlite3

import pytest

from local_platform.robotwin_execution.ledger import (
    LedgerError, LedgerLimitError, RoboTwinAdmissionLedger, SEED_MAX, STAGES,
)


def binding(**changes):
    return {"execution_id": "execution-1", "configuration_id": "task:easy", "eval_seed": 0,
            "protocol_sha256": "1" * 64, "configuration_sha256": "2" * 64,
            "model_sha256": "3" * 64, "runtime_sha256": "4" * 64,
            "max_steps": 400, **changes}


@pytest.fixture
def ledger(tmp_path):
    value = RoboTwinAdmissionLedger(tmp_path / "platform.sqlite3")
    stream = value.bind(**binding())["stream_id"]
    return value, stream


def begin(ledger, stream, label, **kwargs):
    return ledger.begin_candidate(stream, run_id="run-" + label, key="begin-" + label, **kwargs)


def stage(ledger, token, name, **kwargs):
    key = f"stage-{token['candidate_seed']}-{token['attempt']}-{name}"
    return ledger.record_stage(token, name, key=key, **kwargs)


def admitted(ledger, token):
    stage(ledger, token, "expert_validated", metadata={"plan_success": True, "check_success": True})
    stage(ledger, token, "evaluation_ready", metadata={"instruction_sha256": "a" * 64})
    stage(ledger, token, "policy_prepared")
    stage(ledger, token, "policy_reset")
    stage(ledger, token, "rollout_started")


def finish(ledger, token, outcome, **kwargs):
    return ledger.finish_candidate(token, outcome, key=f"finish-{token['candidate_seed']}-{token['attempt']}", **kwargs)


def test_binding_freezes_100_configurations_of_100_slots(tmp_path):
    ledger = RoboTwinAdmissionLedger(tmp_path / "platform.sqlite3")
    streams = [ledger.bind(**binding(configuration_id=f"task-{index // 2}:{'easy' if index % 2 == 0 else 'hard'}"))
               for index in range(100)]
    assert len({item["stream_id"] for item in streams}) == 100
    assert sum(item["missing_slots"] for item in streams) == 10000
    assert all(item["binding"]["slots"] == 100 and item["next_seed"] == 100000 for item in streams)
    assert ledger.bind(**binding(configuration_id="task-0:easy")) == streams[0]
    for name in ("protocol_sha256", "configuration_sha256", "model_sha256", "runtime_sha256"):
        with pytest.raises(LedgerError, match="immutable"):
            ledger.bind(**binding(configuration_id="task-0:easy", **{name: "a" * 64}))


def test_skipped_candidates_preserve_slot_and_candidate_order(ledger):
    value, stream = ledger
    first = begin(value, stream, "first")
    finish(value, first, "expert_invalid")
    second = begin(value, stream, "second")
    stage(value, second, "expert_validated", metadata={"plan_success": True, "check_success": True})
    finish(value, second, "setup_error", metadata={"error_type": "UnStableError"})
    third = begin(value, stream, "third")
    admitted(value, third)
    finish(value, third, "task_result", returned_actions=400, success=False)
    assert [first["candidate_seed"], second["candidate_seed"], third["candidate_seed"]] == [100000, 100001, 100002]
    assert [first["slot_index"], second["slot_index"], third["slot_index"]] == [0, 0, 0]
    slot = value.slots(stream)[0]
    assert slot["candidate_seed"] == 100002 and slot["success"] == 0 and slot["slot_index"] == 0
    assert begin(value, stream, "fourth")["candidate_seed"] == 100003


def test_later_slot_cannot_invent_candidate_without_preceding_admission(ledger):
    value, stream = ledger
    with pytest.raises(LedgerError, match="preceding serial admission"):
        begin(value, stream, "later", slot_index=7)
    assert not value.attempts(stream)
    assert value.state(stream)["next_seed"] == 100000


def test_failures_and_post_action_exceptions_are_final_counted_slots(ledger):
    value, stream = ledger
    first = begin(value, stream, "ordinary-fail")
    admitted(value, first)
    finish(value, first, "task_result", returned_actions=400)
    second = begin(value, stream, "rollout-error")
    admitted(value, second)
    result = finish(value, second, "rollout_error", returned_actions=1,
                    metadata={"error_type": "PolicyError"})
    assert result["counted"] and result["state"]["completed_slots"] == 2
    assert [slot["success"] for slot in value.slots(stream)] == [0, 0]
    with pytest.raises(LedgerError, match="Only stopped"):
        value.resume(stream, key="must-not-retry-until-success")
    with pytest.raises(LedgerError, match="terminal candidate"):
        value.finish_candidate(first, "task_result", returned_actions=1, success=True, key="change-to-success")


def test_five_zero_return_errors_abort_without_reset_on_skipped_candidates(ledger):
    value, stream = ledger
    zero_seeds = []
    for index in range(5):
        token = begin(value, stream, f"zero-{index}")
        admitted(value, token)
        zero_seeds.append(token["candidate_seed"])
        result = finish(value, token, "zero_action_error",
                        metadata={"native_take_action_cnt": 1, "first_call_raised_after_physics": True})
        assert not result["counted"]
        if index < 4:
            rejected = begin(value, stream, f"expert-{index}")
            finish(value, rejected, "expert_unstable")
            rejected = begin(value, stream, f"setup-{index}")
            stage(value, rejected, "expert_validated", metadata={"plan_success": True, "check_success": True})
            finish(value, rejected, "setup_unstable")
    state = value.state(stream)
    assert state["status"] == "halted" and state["halt_reason"] == "zero_action_limit"
    assert state["zero_action_streak"] == 5 and state["next_seed"] == zero_seeds[-1]
    assert state["missing_slots"] == 100 and not value.slots(stream)
    with pytest.raises(LedgerError, match="cannot bypass"):
        value.resume(stream, key="cannot-clear-protocol-abort")


def test_counted_failure_resets_zero_return_streak(ledger):
    value, stream = ledger
    token = begin(value, stream, "zero")
    admitted(value, token)
    finish(value, token, "zero_action_error")
    token = begin(value, stream, "counted-failure")
    admitted(value, token)
    result = finish(value, token, "rollout_error", returned_actions=1)
    assert result["state"]["zero_action_streak"] == 0


@pytest.mark.parametrize("outcome,target_stage", [("prepare_error", "evaluation_ready"), ("reset_error", "policy_prepared")])
def test_escaping_prepare_reset_errors_halt_same_candidate_and_keep_attempts(ledger, outcome, target_stage):
    value, stream = ledger
    token = begin(value, stream, "broken")
    for name in STAGES[1:STAGES.index(target_stage) + 1]:
        stage(value, token, name, metadata={"plan_success": True, "check_success": True} if name == "expert_validated" else {})
    state = finish(value, token, outcome)["state"]
    assert state["status"] == "halted" and state["next_seed"] == token["candidate_seed"]
    value.resume(stream, key="explicit-recovery")
    replay = begin(value, stream, "replay")
    assert replay["candidate_seed"] == token["candidate_seed"] and replay["attempt"] == 2
    assert len(value.attempts(stream)) == 2 and not value.slots(stream)


def test_swallowed_optional_prepare_error_is_evidence_not_halt(ledger):
    value, stream = ledger
    token = begin(value, stream, "optional-hook")
    stage(value, token, "expert_validated", metadata={"plan_success": True, "check_success": True})
    stage(value, token, "evaluation_ready")
    stage(value, token, "policy_prepared", metadata={"optional_hook_exception_handled": True})
    stage(value, token, "policy_reset")
    stage(value, token, "rollout_started")
    assert finish(value, token, "task_result", returned_actions=2, success=True)["counted"]


@pytest.mark.parametrize("reason", ["interrupted", "cancelled"])
def test_restart_interruption_is_uncertain_and_preserves_same_seed(ledger, reason):
    value, stream = ledger
    token = begin(value, stream, "uncertain")
    admitted(value, token)
    # No finalized trace exists: a killed take_action may or may not have moved.
    reopened = RoboTwinAdmissionLedger(value.path)
    state = reopened.interrupt(stream, key="recovery-fence", reason=reason,
                               metadata={"owner_verified_processes_exited": True})
    assert state["next_seed"] == token["candidate_seed"] and state["completed_slots"] == 0
    with pytest.raises(LedgerError, match="explicit resume"):
        begin(reopened, stream, "before-resume")
    reopened.resume(stream, key="resume")
    replay = begin(reopened, stream, "after-resume")
    assert replay["candidate_seed"] == token["candidate_seed"] and replay["attempt"] == 2
    with pytest.raises(LedgerError, match="Stale"):
        value.finish_candidate(token, "task_result", returned_actions=2, key="late-worker-write")
    admitted(reopened, replay)
    finish(reopened, replay, "task_result", returned_actions=3)
    assert reopened.state(stream)["completed_slots"] == 1
    assert [attempt["status"] for attempt in reopened.attempts(stream)] == ["interrupted", "counted"]


def test_replaying_completed_operation_is_idempotent_after_next_candidate(ledger):
    value, stream = ledger
    token = begin(value, stream, "one")
    assert begin(value, stream, "one") == token
    admitted(value, token)
    result = finish(value, token, "task_result", returned_actions=2, success=True)
    begin(value, stream, "two")
    before = value.state(stream)
    assert finish(value, token, "task_result", returned_actions=2, success=True) == result
    assert value.state(stream) == before and len(value.slots(stream)) == 1
    with pytest.raises(LedgerError, match="different request"):
        finish(value, token, "task_result", returned_actions=3, success=True)


def test_concurrent_writers_cannot_allocate_two_candidates(ledger):
    value, stream = ledger

    def allocate(index):
        try:
            return begin(RoboTwinAdmissionLedger(value.path), stream, str(index))
        except LedgerError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(allocate, range(2)))
    assert sum(result is not None for result in results) == 1
    assert len(value.attempts(stream)) == 1


def test_expert_and_rollout_evidence_cannot_skip_admission(ledger):
    value, stream = ledger
    token = begin(value, stream, "invalid-stage")
    with pytest.raises(LedgerError, match="frozen order"):
        stage(value, token, "evaluation_ready")
    with pytest.raises(LedgerError, match="plan_success"):
        stage(value, token, "expert_validated", metadata={"plan_success": True, "check_success": False})
    with pytest.raises(LedgerError, match="recorded native stage"):
        finish(value, token, "task_result", returned_actions=1, success=True)
    admitted(value, token)
    for outcome, actions in (("zero_action_error", 1), ("rollout_error", 0)):
        with pytest.raises(LedgerError):
            value.finish_candidate(token, outcome, returned_actions=actions, key=outcome)
    with pytest.raises(LedgerError, match="horizon"):
        finish(value, token, "task_result", returned_actions=401)


def test_events_are_ordered_paged_bounded_and_artifacts_are_references(ledger):
    value, stream = ledger
    token = begin(value, stream, "refs")
    reference = {"path": "runs/example/expert.json", "sha256": "b" * 64, "size_bytes": 123}
    stage(value, token, "expert_validated", metadata={"plan_success": True, "check_success": True}, references=[reference])
    with pytest.raises(LedgerError, match="8192"):
        stage(value, token, "evaluation_ready", metadata={"trace": "x" * 8192})
    with pytest.raises(LedgerError, match="never inline"):
        stage(value, token, "evaluation_ready", references=[{**reference, "trace": []}])
    first = value.events(stream, limit=2)
    second = value.events(stream, after=first[-1]["sequence"], limit=2)
    assert [item["sequence"] for item in first + second] == [1, 2, 3]
    assert second[0]["document"]["references"] == [reference]
    with pytest.raises(LedgerError):
        value.events(stream, limit=201)


def test_event_capacity_rolls_back_instead_of_losing_a_candidate(tmp_path):
    value = RoboTwinAdmissionLedger(tmp_path / "platform.sqlite3")
    stream = value.bind(**binding(max_events=2))["stream_id"]
    token = begin(value, stream, "last-event")
    before = value.state(stream)
    with pytest.raises(LedgerLimitError):
        stage(value, token, "expert_validated", metadata={"plan_success": True, "check_success": True})
    assert value.state(stream) == before
    assert value.attempts(stream)[0]["stage"] == "candidate_started"


def test_all_100_counted_slots_complete_once_and_never_retry_failures(ledger):
    value, stream = ledger
    for index in range(100):
        token = begin(value, stream, str(index), slot_index=index)
        admitted(value, token)
        finish(value, token, "task_result", returned_actions=1, success=index % 2 == 0)
    state = value.state(stream)
    assert state["status"] == "complete" and state["completed_slots"] == 100 and state["missing_slots"] == 0
    assert sum(slot["success"] for slot in value.slots(stream)) == 50
    with pytest.raises(LedgerError):
        begin(value, stream, "one-too-many")
    with pytest.raises(LedgerError):
        value.resume(stream, key="repeat-final-failures")


def test_eval_seed_is_explicit_and_uint32_space_never_wraps(tmp_path):
    value = RoboTwinAdmissionLedger(tmp_path / "platform.sqlite3")
    state = value.bind(**binding(eval_seed=1))
    assert state["next_seed"] == 200000
    with pytest.raises(LedgerError, match="candidate start"):
        value.bind(**binding(eval_seed=SEED_MAX // 100000))


def test_candidate_token_rejects_bool_numeric_aliases(ledger):
    value, stream = ledger
    token = begin(value, stream, "strict-token")
    with pytest.raises(LedgerError, match="slot_index"):
        value.record_stage({**token, "slot_index": False}, "expert_validated", key="invalid-token",
                           metadata={"plan_success": True, "check_success": True})
    assert value.attempts(stream)[0]["stage"] == "candidate_started"


def test_candidate_exhaustion_halts_without_wrapping_or_dropping_slots(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.robotwin_execution.ledger.SEED_MAX", 100001)
    value = RoboTwinAdmissionLedger(tmp_path / "platform.sqlite3")
    stream = value.bind(**binding())["stream_id"]
    finish(value, begin(value, stream, "last-minus-one"), "expert_invalid")
    finish(value, begin(value, stream, "last"), "expert_invalid")
    state = value.state(stream)
    assert state["status"] == "halted" and state["halt_reason"] == "seed_exhausted"
    assert state["next_seed"] == 100002 and state["missing_slots"] == 100
    with pytest.raises(LedgerError, match="cannot bypass"):
        value.resume(stream, key="no-wrap")


def test_run_deletion_does_not_delete_admission_and_digests_detect_corruption(ledger):
    value, stream = ledger
    token = begin(value, stream, "independent-run")
    admitted(value, token)
    finish(value, token, "task_result", returned_actions=1)
    with sqlite3.connect(value.path) as db:
        db.execute("CREATE TABLE runs(id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO runs VALUES(?)", (token["run_id"],))
        db.execute("DELETE FROM runs WHERE id=?", (token["run_id"],))
    assert len(RoboTwinAdmissionLedger(value.path).slots(stream)) == 1
    with sqlite3.connect(value.path) as db:
        db.execute("UPDATE robotwin_admission_events SET document='{}' WHERE stream_id=? AND sequence=1", (stream,))
    with pytest.raises(LedgerError, match="digest changed"):
        value.events(stream)


def test_begin_rng_refs_are_atomic_idempotent_and_available_for_same_seed_recovery(ledger):
    value, stream = ledger
    reference = {"path": "policy/start-rng.json", "sha256": "a" * 64, "size_bytes": 321}
    assert value.cursor_context(stream)["current_attempt"] is None
    token = begin(value, stream, "rng-start", metadata={"policy_state": "start"}, references=[reference])
    assert begin(value, stream, "rng-start", metadata={"policy_state": "start"}, references=[reference]) == token
    with pytest.raises(LedgerError, match="different request"):
        begin(value, stream, "rng-start", references=[{**reference, "sha256": "b" * 64}])
    value.interrupt(stream, key="kill", metadata={"processes_exited": True})
    value.resume(stream, key="restore-start-rng")
    context = RoboTwinAdmissionLedger(value.path).cursor_context(stream)
    assert context["current_attempt"]["status"] == "interrupted"
    assert context["current_attempt"]["begin_document"]["references"] == [reference]
    assert context["current_attempt"] == context["latest_attempt"]
    assert context["previous_finish"] is None


def test_context_finds_prior_advanced_candidate_end_rng_and_current_attempt_start(ledger):
    value, stream = ledger
    start = {"path": "policy/start.json", "sha256": "a" * 64, "size_bytes": 321}
    end = {"path": "policy/end.json", "sha256": "b" * 64, "size_bytes": 321}
    token = begin(value, stream, "prior", references=[start])
    admitted(value, token)
    finish(value, token, "zero_action_error", references=[end])
    context = value.cursor_context(stream)
    assert context["current_attempt"] is None
    assert context["previous_finish"]["token"] == token
    assert context["previous_finish"]["references"] == [end]
    second = begin(value, stream, "current", references=[end])
    value.interrupt(stream, key="second-kill")
    context = value.cursor_context(stream)
    assert context["current_attempt"]["begin_document"]["token"] == second
    assert context["current_attempt"]["begin_document"]["references"] == [end]
    assert context["previous_finish"]["token"] == token


@pytest.mark.parametrize("outcome", ["task_result", "expert_invalid"])
def test_finalized_candidate_and_cleanup_halt_commit_together(ledger, outcome):
    value, stream = ledger
    token = begin(value, stream, "cleanup")
    if outcome == "task_result":
        admitted(value, token)
    result = finish(value, token, outcome, returned_actions=1 if outcome == "task_result" else 0,
                    post_candidate_halt="cleanup_error")
    assert result["state"]["status"] == "halted" and result["state"]["halt_reason"] == "cleanup_error"
    assert result["state"]["next_seed"] == token["candidate_seed"] + 1
    assert result["counted"] is (outcome == "task_result")
    assert value.cursor_context(stream)["previous_finish"]["post_candidate_halt"] == "cleanup_error"
    with pytest.raises(LedgerError, match="explicit resume"):
        begin(value, stream, "unsafe-next")
    value.resume(stream, key="confirmed-cleanup")
    next_token = begin(value, stream, "safe-next")
    assert next_token["candidate_seed"] == token["candidate_seed"] + 1
    assert next_token["slot_index"] == int(outcome == "task_result")


def test_last_slot_cleanup_failure_stays_visible_and_resume_finishes_without_extra_slot(ledger):
    value, stream = ledger
    for index in range(100):
        token = begin(value, stream, f"cleanup-final-{index}")
        admitted(value, token)
        finish(value, token, "task_result", returned_actions=1,
               post_candidate_halt="cleanup_error" if index == 99 else None)
    state = value.state(stream)
    assert state["status"] == "halted" and state["halt_reason"] == "cleanup_error"
    assert state["completed_slots"] == 100 and state["missing_slots"] == 0
    state = value.resume(stream, key="cleanup-confirmed-final")
    assert state["status"] == "complete" and len(value.slots(stream)) == 100
    with pytest.raises(LedgerError):
        begin(value, stream, "cannot-add-101")


def test_cursor_context_is_one_read_snapshot_during_concurrent_commit(ledger, monkeypatch):
    value, stream = ledger
    original = value._state
    allocated = []

    def state_then_concurrent_begin(db, identifier):
        result = original(db, identifier)
        if not allocated:
            allocated.append(begin(RoboTwinAdmissionLedger(value.path), stream, "between-reads"))
        return result

    monkeypatch.setattr(value, "_state", state_then_concurrent_begin)
    context = value.cursor_context(stream)
    assert context["state"]["status"] == "ready" and context["latest_attempt"] is None
    assert RoboTwinAdmissionLedger(value.path).cursor_context(stream)["current_attempt"]["run_id"] == "run-between-reads"


def test_old_begin_idempotency_and_event_without_new_refs_remain_readable(ledger):
    value, stream = ledger
    token = begin(value, stream, "historical")
    with sqlite3.connect(value.path) as db:
        row = db.execute("SELECT sequence,document FROM robotwin_admission_events WHERE stream_id=? AND kind='candidate_started'", (stream,)).fetchone()
        old = json.loads(row[1])
        old.pop("metadata")
        old.pop("references")
        raw = json.dumps(old, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        db.execute("UPDATE robotwin_admission_events SET document=?,sha256=? WHERE stream_id=? AND sequence=?",
                   (raw, hashlib.sha256(raw.encode()).hexdigest(), stream, row[0]))
    reopened = RoboTwinAdmissionLedger(value.path)
    assert begin(reopened, stream, "historical") == token
    assert reopened.cursor_context(stream)["current_attempt"]["begin_document"] == old


def test_expected_sequence_rejects_stale_rng_after_rejection_keeps_same_slot(ledger):
    value, stream = ledger
    first_context = value.cursor_context(stream)
    second_context = RoboTwinAdmissionLedger(value.path).cursor_context(stream)
    sequence = first_context["state"]["sequence"]
    assert second_context["state"]["sequence"] == sequence
    token = begin(value, stream, "context-owner", expected_sequence=sequence)
    finish(value, token, "expert_invalid")
    state = value.state(stream)
    assert state["next_slot"] == second_context["state"]["next_slot"] == 0
    assert state["next_seed"] != second_context["state"]["next_seed"]
    with pytest.raises(LedgerError, match="cursor sequence changed"):
        begin(value, stream, "stale-rng", expected_sequence=second_context["state"]["sequence"])
    assert value.state(stream) == state and len(value.attempts(stream)) == 1
    refreshed = value.cursor_context(stream)
    next_token = begin(value, stream, "refreshed-rng", expected_sequence=refreshed["state"]["sequence"])
    assert next_token["candidate_seed"] == state["next_seed"]


def test_expected_sequence_replay_remains_idempotent_after_cursor_advances(ledger):
    value, stream = ledger
    sequence = value.cursor_context(stream)["state"]["sequence"]
    token = begin(value, stream, "cas-replay", expected_sequence=sequence)
    finish(value, token, "expert_invalid")
    state = value.state(stream)
    assert begin(value, stream, "cas-replay", expected_sequence=sequence) == token
    assert value.state(stream) == state
    with pytest.raises(LedgerError, match="expected_sequence"):
        begin(value, stream, "bool-cas", expected_sequence=True)
