"""Real SQLite ordering and recovery checks; no native engines are required."""
from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import subprocess
import sys

import pytest

from local_platform.evaluation_protocols import digest, expand_plan, get_protocol
from local_platform.robocasa_execution.contract import PROFILES, execution_contract
from local_platform.robocasa_execution.ledger import LedgerError, RoboCasaLedger


def contract(*, episodes=2, seeds=None):
    protocol = get_protocol(PROFILES[0])
    ids = [item["id"] for item in protocol["configurations"][:2]]
    value = execution_contract(expand_plan(PROFILES[0], configuration_ids=ids,
                                         overrides={"episodes": episodes, "eval_seeds": seeds or [7]}))
    # The horizon is part of the frozen case identity carried to the ledger.
    return value


def bind(ledger, value=None, **overrides):
    values = {"execution_id": "execution-a", "seed": 7, "contract": value or contract(),
              "model_sha256": "a" * 64, "runtime_sha256": "b" * 64}
    values.update(overrides)
    return ledger.bind(**values)


def begin(ledger, stream, name="attempt-1", **overrides):
    values = {"attempt_id": name, "owner_id": "worker-1", "expected_sequence": ledger.context(stream)["sequence"]}
    values.update(overrides)
    return ledger.begin(stream, **values)


def finish(ledger, token, **overrides):
    values = {"outcome": "success", "steps": 1, "success": True,
              "metadata": {"roles": {"initial_state": "case/initial.json", "policy_rng": "case/policy.json"}},
              "references": [{"path": "case/initial.json", "sha256": "c" * 64, "size_bytes": 27},
                             {"path": "case/policy.json", "sha256": "d" * 64, "size_bytes": 41}],
              "key": "finish-" + token["attempt_id"]}
    values.update(overrides)
    return ledger.finish(token, **values)


def reseal(value):
    value["sha256"] = digest({k: v for k, v in value.items() if k != "sha256"})
    return value


def test_reopen_keeps_binding_order_and_original_idempotency_response(tmp_path):
    path = tmp_path / "ledger.sqlite3"
    ledger = RoboCasaLedger(path)
    frozen = contract(seeds=[7, 8])
    stream = bind(ledger, frozen)
    state = ledger.context(stream)
    assert state["cursor"] == state["sequence"] == 0
    assert state["status"] == "ready" and state["last_completed"] is None
    assert [case["eval_seed"] for case in state["cases"]] == [7] * 4
    assert state["binding"]["contract_sha256"] == frozen["sha256"]
    assert bind(ledger, frozen, seed=8) != stream
    token = begin(ledger, stream)
    result = finish(ledger, token)
    reopened = RoboCasaLedger(path)
    assert bind(reopened, frozen) == stream
    assert reopened.begin(stream, attempt_id="attempt-1", owner_id="worker-1", expected_sequence=0) == token
    assert finish(reopened, token) == result
    state = reopened.context(stream)
    assert (state["cursor"], state["sequence"], state["status"]) == (1, 2, "ready")
    assert state["last_completed"] == result
    assert result["case_id"] == frozen["cases"][0]["case_id"] and result["case_index"] == 0
    assert result["references"][0]["path"] == "case/initial.json"
    begin(reopened, stream, "attempt-2")
    assert finish(reopened, token) == result
    assert reopened.completed(stream) == [result]


@pytest.mark.parametrize("field,value", [("model_sha256", "c" * 64), ("runtime_sha256", "d" * 64)])
def test_execution_identity_is_immutable(tmp_path, field, value):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    bind(ledger)
    with pytest.raises(LedgerError, match="immutable"):
        bind(ledger, **{field: value})
    with pytest.raises(LedgerError, match="immutable"):
        bind(ledger, contract(episodes=1))


@pytest.mark.parametrize("mutation,match", [
    (lambda c: c.update(schema="unsupported"), "schema"),
    (lambda c: c["cases"][0].update(max_steps=1), "horizon"),
    (lambda c: c["cases"][0].update(case_id=c["cases"][1]["case_id"]), "Duplicate"),
    (lambda c: c["cases"].reverse(), "order"),
    (lambda c: c["task_order"].reverse(), "order"),
    (lambda c: c["cases"][0]["scenario"].update(slot_index=1), "index"),
    (lambda c: c["cases"][0]["scenario"].update(resolution="synthetic_seed"), "reset slot"),
    (lambda c: c["cases"][0].update(eval_seed=8), "seeds"),
    (lambda c: c.update(eval_seeds=[7, 7]), "seed order"),
    (lambda c: c["cases"].pop(), "count"),
    (lambda c: c.update(numpy_seed_scope="per_case"), "RNG"),
    (lambda c: c.update(model_rng_scope="per_case"), "RNG"),
    (lambda c: c.update(discarded_constructor_resets_per_task=0), "reset semantics"),
])
def test_binding_rejects_resealed_invalid_contract(tmp_path, mutation, match):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    value = contract()
    mutation(value)
    with pytest.raises(LedgerError, match=match):
        bind(ledger, reseal(value))


def test_binding_rejects_digest_changes_missing_seed_and_skipped_slot(tmp_path):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    value = contract()
    value["cases"][0]["task_id"] = "other"
    with pytest.raises(LedgerError, match="digest"):
        bind(ledger, value)
    with pytest.raises(LedgerError, match="absent"):
        bind(ledger, seed=8)
    value = contract()
    value["cases"][1]["episode_index"] = 2
    value["cases"][1]["scenario"]["slot_index"] = 2
    with pytest.raises(LedgerError, match="prefix order"):
        bind(ledger, reseal(value))


def test_only_one_concurrent_begin_owns_the_cursor(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = RoboCasaLedger(path)
    stream = bind(ledger)

    def claim(index):
        try:
            return RoboCasaLedger(path).begin(stream, attempt_id=f"attempt-{index}", owner_id=f"owner-{index}",
                                             expected_sequence=0)
        except LedgerError:
            return None

    with ThreadPoolExecutor(max_workers=8) as executor:
        claims = list(executor.map(claim, range(8)))
    tokens = [token for token in claims if token is not None]
    assert len(tokens) == 1
    assert ledger.context(stream)["active_attempt"]["token"] == tokens[0]
    assert len(ledger.attempts(stream)) == 1


@pytest.mark.parametrize("field,value", [("owner_id", "other"), ("attempt_id", "other"),
                                        ("case_index", 1), ("case_id", "other"), ("epoch", 2),
                                        ("nonce", "f" * 32)])
def test_every_token_identity_is_fenced(tmp_path, field, value):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    stream = bind(ledger)
    token = begin(ledger, stream)
    with pytest.raises(LedgerError, match="token"):
        finish(ledger, dict(token, **{field: value}))
    assert ledger.context(stream)["cursor"] == 0
    assert finish(ledger, token)["completed"]


def test_token_cannot_cross_stream_and_begin_reuse_cannot_change_owner(tmp_path):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    first = bind(ledger)
    second = bind(ledger, execution_id="execution-b")
    token = begin(ledger, first)
    begin(ledger, second)
    with pytest.raises(LedgerError, match="token"):
        finish(ledger, dict(token, stream_id=second))
    with pytest.raises(LedgerError, match="different begin"):
        ledger.begin(first, attempt_id="attempt-1", owner_id="other", expected_sequence=0)
    with pytest.raises(LedgerError, match="sequence"):
        ledger.begin(first, attempt_id="new", owner_id="worker-1", expected_sequence=0)
    with pytest.raises(LedgerError, match="active"):
        begin(ledger, first, "new")


@pytest.mark.parametrize("outcome", ["cancelled", "error", "budget_exhausted"])
def test_interruptions_preserve_case_and_do_not_count_as_task_failure(tmp_path, outcome):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    stream = bind(ledger)
    old = begin(ledger, stream)
    result = finish(ledger, old, outcome=outcome, steps=8, success=False)
    state = ledger.context(stream)
    assert state["cursor"] == 0 and state["status"] == "interrupted"
    assert state["active_attempt"] is state["last_completed"] is None
    assert not result["completed"] and ledger.completed(stream) == []
    new = begin(ledger, stream, "retry")
    assert new["case_id"] == old["case_id"] and new["epoch"] > old["epoch"]
    with pytest.raises(LedgerError, match="token"):
        finish(ledger, old, key="late")
    horizon = state["cases"][0]["max_steps"]
    finish(ledger, new, outcome="task_failure", steps=horizon, success=False)
    assert ledger.context(stream)["cursor"] == 1
    assert [record["outcome"] for record in ledger.attempts(stream)] == [outcome, "task_failure"]


@pytest.mark.parametrize("outcome,steps,success", [("success", 0, True), ("success", 901, True),
    ("task_failure", 899, False), ("task_failure", 901, False), ("task_failure", 900, True),
    ("cancelled", 901, False), ("cancelled", 0, True), ("error", -1, False), ("error", True, False)])
def test_invalid_outcomes_never_advance(tmp_path, outcome, steps, success):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    stream = bind(ledger)
    token = begin(ledger, stream)
    with pytest.raises(LedgerError):
        finish(ledger, token, outcome=outcome, steps=steps, success=success)
    assert ledger.context(stream)["sequence"] == 1 and ledger.context(stream)["cursor"] == 0


def test_recovery_records_interruption_and_fences_orphan_callback(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = RoboCasaLedger(path)
    stream = bind(ledger)
    first = begin(ledger, stream)
    finish(ledger, first)
    old = begin(ledger, stream, "abandoned")
    ledger = RoboCasaLedger(path)
    recovery = {"abandoned_attempt_id": "abandoned", "expected_sequence": 3,
                "key": "recover-1", "reason": "exclusive lease held; previous process exited"}
    state = ledger.recover(stream, **recovery)
    assert (state["cursor"], state["sequence"], state["status"]) == (1, 4, "interrupted")
    interrupted = ledger.attempts(stream)[-1]
    assert interrupted["outcome"] == "interrupted" and interrupted["steps"] is None
    assert ledger.context(stream)["last_completed"]["case_index"] == 0
    new = begin(ledger, stream, "retry")
    assert new["case_index"] == 1
    assert ledger.recover(stream, **recovery) == state
    with pytest.raises(LedgerError, match="different request"):
        ledger.recover(stream, **dict(recovery, reason="changed"))
    with pytest.raises(LedgerError, match="token"):
        finish(ledger, old)
    with pytest.raises(LedgerError, match="target"):
        ledger.recover(stream, **dict(recovery, key="different"))
    assert len(ledger.completed(stream)) == 1


def test_idempotency_reuse_rejects_changed_request_and_cross_operation(tmp_path):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    stream = bind(ledger)
    token = begin(ledger, stream)
    finish(ledger, token, key="one")
    with pytest.raises(LedgerError, match="different request"):
        finish(ledger, token, steps=2, key="one")
    with pytest.raises(LedgerError, match="different request"):
        ledger.recover(stream, abandoned_attempt_id="attempt-1", expected_sequence=1, key="one", reason="stopped")


def test_final_completion_and_pagination_are_bounded(tmp_path):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    stream = bind(ledger)
    for index in range(4):
        finish(ledger, begin(ledger, stream, f"attempt-{index}"))
    state = ledger.context(stream)
    assert state["status"] == "completed" and state["cursor"] == 4
    with pytest.raises(LedgerError, match="completed"):
        begin(ledger, stream, "extra")
    assert [item["case_index"] for item in ledger.completed(stream, offset=1, limit=2)] == [1, 2]
    assert [item["case_index"] for item in ledger.attempts(stream, offset=2, limit=1000)] == [2, 3]
    assert ledger.completed(stream, offset=100) == []
    for method in (ledger.completed, ledger.attempts):
        for invalid in ({"offset": -1}, {"offset": True}, {"limit": 0}, {"limit": 1001}):
            with pytest.raises(LedgerError):
                method(stream, **invalid)


@pytest.mark.parametrize("path", ["/tmp/file", "../file", "a/../file", "a//b", "./file", "a/./b",
                                 "a\\b", "C:/file", "file\0", "a/", ""])
def test_artifact_references_cannot_escape_the_output_root(tmp_path, path):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    stream = bind(ledger)
    token = begin(ledger, stream)
    with pytest.raises(LedgerError):
        finish(ledger, token, references=[{"path": path, "sha256": "a" * 64, "size_bytes": 0}])
    assert ledger.context(stream)["cursor"] == 0


@pytest.mark.parametrize("values", [{"metadata": {"inline": "x" * 8193}}, {"metadata": {"value": float("nan")}},
    {"references": [{"path": "file", "sha256": "bad", "size_bytes": 1}]},
    {"references": [{"path": "file", "sha256": "a" * 64, "size_bytes": -1}]},
    {"references": [{"path": "file", "sha256": "a" * 64, "size_bytes": 1, "data": "inline"}]},
    {"references": [{"path": "file", "sha256": "a" * 64, "size_bytes": 1}] * 17}])
def test_evidence_is_bounded_finite_metadata(tmp_path, values):
    ledger = RoboCasaLedger(tmp_path / "ledger.db")
    stream = bind(ledger)
    with pytest.raises(LedgerError):
        finish(ledger, begin(ledger, stream), **values)


@pytest.mark.parametrize("table,column,query", [
    ("robocasa_streams", "binding", "SELECT binding FROM robocasa_streams"),
    ("robocasa_streams", "cases", "SELECT cases FROM robocasa_streams"),
    ("robocasa_attempts", "document", "SELECT document FROM robocasa_attempts"),
    ("robocasa_keys", "response", "SELECT response FROM robocasa_keys"),
])
def test_persisted_document_tampering_is_detected(tmp_path, table, column, query):
    path = tmp_path / "ledger.db"
    ledger = RoboCasaLedger(path)
    stream = bind(ledger)
    token = begin(ledger, stream)
    finish(ledger, token)
    with sqlite3.connect(path) as db:
        value = json.loads(db.execute(query).fetchone()[0])
        if isinstance(value, list):
            value.reverse()
        else:
            value["tampered"] = True
        db.execute(f"UPDATE {table} SET {column}=?", (json.dumps(value),))
    with pytest.raises(LedgerError, match="digest"):
        if table == "robocasa_keys":
            finish(ledger, token)
        else:
            ledger.context(stream)


def test_persisted_cursor_cannot_be_changed_to_skip_an_official_case(tmp_path):
    path = tmp_path / "ledger.db"
    ledger = RoboCasaLedger(path)
    stream = bind(ledger)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE robocasa_streams SET cursor=1")
    with pytest.raises(LedgerError, match="state digest"):
        ledger.context(stream)
    with pytest.raises(LedgerError, match="state digest"):
        ledger.begin(stream, attempt_id="attempt", owner_id="worker", expected_sequence=0)


@pytest.mark.parametrize("deleted", ["first", "last", "active"])
def test_missing_attempt_rows_cannot_silently_skip_replay(tmp_path, deleted):
    path = tmp_path / "ledger.db"
    ledger = RoboCasaLedger(path)
    stream = bind(ledger)
    for name in ("first", "last"):
        finish(ledger, begin(ledger, stream, name))
    begin(ledger, stream, "active")
    with sqlite3.connect(path) as db:
        db.execute("DELETE FROM robocasa_attempts WHERE attempt_id=?", (deleted,))
    with pytest.raises(LedgerError, match="missing"):
        ledger.context(stream)
    with pytest.raises(LedgerError, match="missing"):
        ledger.begin(stream, attempt_id="new", owner_id="worker", expected_sequence=5)


def test_import_does_not_load_native_or_ml_packages():
    subprocess.run([sys.executable, "-c", "import sys; import local_platform.robocasa_execution.ledger; "
                    "assert not {'robocasa','robosuite','mujoco','torch','jax','numpy'} & set(sys.modules)"], check=True)
