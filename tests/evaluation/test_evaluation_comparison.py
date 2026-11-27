"""Synthetic frozen/ledger evidence, without native execution or model claims."""
from copy import deepcopy
import json
import sqlite3
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.evaluation.comparison.service import EvaluationComparisonService, SCHEMA
from local_platform.evaluation_protocols import digest, expand_plan, get_protocol
from local_platform.integration.bindings import digest as integration_digest
from local_platform.integration import make_evaluation_protocol, resolve_binding
from local_platform.protocol_execution.history_contract import PROFILE, REFERENCE_PROFILE, reference_scope, seed_binding
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.runs.repository import Store


def _sealed(value):
    return {**value, "sha256": digest(value)}


@pytest.fixture
def saved(tmp_path):
    store = Store(tmp_path)
    ProtocolExecutionService(SimpleNamespace(store=store, directory=tmp_path), None)
    comparison = EvaluationComparisonService(store)

    def create(identifier, *, profile=PROFILE, reference_seed=None, overrides=None,
               runtime_version="fixture-v1", implementation="e" * 64, blocked=False, model_id=None):
        protocol = get_protocol(profile)
        plan = expand_plan(profile, configuration_ids=[protocol["configurations"][0]["id"]],
            overrides={"initial_state_indices": [7, 19], "max_steps": 2, **(overrides or {})})
        model_id = model_id or "model-" + identifier
        model = {"id": model_id, "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY"}
        value = {"schema_version": "protocol-execution-binding.v1", "source_kind": "protocol_cases",
            "request": {"plan_id": "plan-" + plan["sha256"], "model_id": model_id, "capture": False,
                "reference_seed": reference_seed}, "plan_id": "plan-" + plan["sha256"], "plan_name": "Saved fixture",
            "model_id": model_id, "model_name": model_id, "capture": False, "plan": plan,
            "protocol_snapshot": protocol, "planner_sha256": "d" * 64, "model": model,
            "fixed_model": {"model_id": model_id, "model_manifest_sha256": digest(model_id),
                "weights_sha256": digest(identifier), "runtime": {"python": "private-model-python"},
                "protocol": {}, "protocol_sha256": digest({})},
            "runtime": {"python": "frozen-python", "python_version": "3.fixture", "versions": {"fixture": runtime_version},
                "source_path": "/saved/assets", "runtime_identity": _sealed({"schema_version": "libero-protocol-execution-runtime.v1",
                    "source_identity": {"assets": {"sha256": "b" * 64}}, "versions": {"fixture": runtime_version},
                    "sources": {"fixture.py": "c" * 64}, "python_executable_sha256": "a" * 64}), "task_availability": {}},
            "implementation_sha256": implementation,
            "admission": {c["id"]: {"reasons": ["missing asset"] if blocked else []} for c in plan["configurations"]},
            "case_admission": {}}
        identity_sha = digest(value)
        value.update(id=identifier, created_at="2026-11-02T00:00:00Z")
        with store.db:
            store.db.execute("INSERT INTO protocol_executions VALUES(?,?,?,?,?,?,?,?,?)",
                (identifier, value["plan_id"], model_id, 0, identity_sha, value["created_at"], json.dumps(value), digest(value), 0))
        return value

    def attempt(value, index=0, *, status="succeeded", success=True, ordinal=1, deleted=False, missing_evidence=False):
        case = value["plan"]["cases"][index]
        config = value["plan"]["configurations"][0]
        run_id = f"{value['id']}-{index}-{ordinal}"
        result = None
        if status in {"succeeded", "failed"}:
            # Explicit fabricated historical evidence, not execution admission.
            profile = value["plan"]["protocol"]["id"]
            seeds = seed_binding(case, profile, value["request"].get("reference_seed"))
            task = {"id": config["task_id"], "benchmark_id": "libero", "suite": config["groups"]["suite"]}
            options = {"benchmark_id": "libero", "episodes": 1, "seed": seeds["policy_seed"],
                       "max_steps": config["max_steps"], "init_state_index": case["scenario"]["init_state_index"],
                       "robot_id": config["robot_id"], "control_mode": config["controller"]}
            integration = resolve_binding(value["model"], task, options)
            protocol = make_evaluation_protocol(value["model"], task, options, binding=integration)
            protocol.update(warmup_steps=config["warmup_steps"], warmup_action=config["warmup_action"],
                protocol_execution={"profile_id": profile, "protocol_sha256": case["protocol_sha256"],
                    "configuration_sha256": case["configuration_sha256"], "case_id": case["case_id"],
                    "seed_binding": seeds, "warmup_scored": False, "success_after_warmup_scored": profile == PROFILE,
                    **reference_scope(profile)})
            fixed = {"protocol": protocol, "integration_plan": integration}
            success = success if status == "succeeded" else False
            episode = {"case_id": case["case_id"], "configuration_id": case["configuration_id"], "task_id": case["task_id"],
                "episode_index": case["episode_index"], "eval_seed": case["eval_seed"], "init_state_index": case["scenario"]["init_state_index"],
                "initial_state_file_sha256": case["scenario"]["initial_state_file_sha256"],
                "task_definition_sha256": config["task_definition"]["sha256"], "reference_state_sha256": digest(case["scenario"]),
                "policy_seed": fixed["protocol"]["seed"], "execution_seed_binding": fixed["protocol"]["protocol_execution"]["seed_binding"],
                "warmup_control_steps": config["warmup_steps"], "warmup_simulation_time_seconds": config["warmup_steps"] / 20,
                "success": success, "outcome": "SUCCESS" if success else "TASK_FAILURE" if status == "succeeded" else "EXECUTION_ERROR",
                "steps": 2, "termination": "success" if success else "step_limit" if status == "succeeded" else "policy_error",
                "rpc_elapsed_ns": 123, "prediction_compute_ns": 100, "error": None if status == "succeeded" else {"type": "RuntimeError", "detail": "policy disconnected"},
                "trace": {"path": "policy-actions.jsonl", "sha256": "f" * 64, "size_bytes": 100, "rows": 2}}
            if value["plan"]["protocol"]["id"] == REFERENCE_PROFILE:
                episode.update({field: {"sha256": "f" * 64, "dtype": "<f8", "shape": [3], "values": [1., 2., 3.]}
                    for field in ("restored_full_state", "initial_full_state")})
            result = {"schema_version": "libero-protocol-execution-result.v1", "execution_status": "completed" if status == "succeeded" else "failed",
                "success": success, "case_id": case["case_id"], "configuration_id": case["configuration_id"],
                "plan_sha256": value["plan"]["sha256"], "classification": value["plan"]["classification"],
                "episodes": [episode], "runtime_identity": value["runtime"]["runtime_identity"],
                "provenance": {key: value["fixed_model"][key] for key in ("model_id", "model_manifest_sha256", "weights_sha256")},
                "integration_plan": fixed["integration_plan"], "policy_protocol": fixed["protocol"],
                "frozen_case": case, "frozen_configuration": config, "frozen_protocol": value["plan"]["protocol"],
                **reference_scope(value["plan"]["protocol"]["id"]), "elapsed_seconds": .5,
                "policy_config": {"endpoint": "private-rpc", "token": "super-secret"},
                "renders": {"before_png_base64": "forbidden-base64"}}
            if missing_evidence:
                for field in ("reference_state_sha256", "execution_seed_binding"):
                    del episode[field]
                del result["policy_protocol"]
        with store.db:
            if not deleted:
                store.db.execute("INSERT INTO runs VALUES(?,?,?,?)", (run_id, status, "created", "{}"))
            store.db.execute("INSERT INTO protocol_case_attempts VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (value["id"], case["case_id"], ordinal, run_id, status, "created", "started", "finished" if status in {"succeeded", "failed", "cancelled"} else None,
                    json.dumps(result) if result else None, "operator cancelled" if status == "cancelled" else None, int(deleted)))
            store.db.execute("UPDATE protocol_executions SET started=1 WHERE id=?", (value["id"],))
        return run_id, result

    yield SimpleNamespace(store=store, service=comparison, create=create, attempt=attempt)
    store.db.close()


def _complete(saved, value, successes=(True, False)):
    for index, success in enumerate(successes):
        saved.attempt(value, index, success=success)


def _rewrite(saved, value):
    with saved.store.db:
        saved.store.db.execute("UPDATE protocol_executions SET document=?,sha256=?,identity_sha256=? WHERE id=?",
            (json.dumps(value), digest(value), digest({k: v for k, v in value.items() if k not in {"id", "created_at"}}), value["id"]))


def _rewrite_result(saved, run_id, result):
    with saved.store.db:
        saved.store.db.execute("UPDATE protocol_case_attempts SET result=? WHERE run_id=?", (json.dumps(result), run_id))


@pytest.mark.parametrize("status", ["unstarted", "blocked", "queued", "running", "failed", "cancelled", "succeeded"])
def test_exact_protocol_choice_matches_existing_list_summary(saved, status):
    value = saved.create("historical", blocked=status == "blocked", profile=REFERENCE_PROFILE, reference_seed=71)
    if status not in {"unstarted", "blocked"}:
        saved.attempt(value, 0, status="failed", deleted=True)
        saved.attempt(value, 0, ordinal=2, success=False)
        saved.attempt(value, 1, status=status, deleted=True)
    executions = ProtocolExecutionService(SimpleNamespace(store=saved.store, directory=saved.store.directory),
                                         SimpleNamespace(_page=lambda *_: None))
    listed = executions.list()["items"][0]
    choice = saved.service.execution_choice(value["id"])
    assert choice == {key: listed[key] for key in choice}
    assert choice["reference_seed"] == 71
    assert choice["counts"]["failed"] == (1 if status == "failed" else 0)
    assert choice["progress"]["successes"] == (1 if status == "succeeded" else 0)
    assert not {"cases", "result", "model", "runtime", "plan"}.intersection(choice)


def test_exact_source_finds_later_page_without_runtime_or_writes(saved, monkeypatch):
    value = saved.create("a-old-history")
    _complete(saved, value)
    for index in range(12):
        saved.create(f"z-recent-{index:02}")
    executions = ProtocolExecutionService(SimpleNamespace(store=saved.store, directory=saved.store.directory),
                                         SimpleNamespace(_page=lambda *_: None))
    assert value["id"] not in {item["id"] for item in executions.list(limit=10)["items"]}
    expected = executions.list(offset=12, limit=1)["items"][0]
    before, changes = list(saved.store.db.iterdump()), saved.store.db.total_changes

    def forbidden(*args, **kwargs):
        pytest.fail("Exact history lookup consulted live services or scanned a list")

    for name in ("__init__", "list"):
        monkeypatch.setattr(ProtocolExecutionService, name, forbidden)
    monkeypatch.setattr("local_platform.evaluation_protocols.get_protocol", forbidden)
    monkeypatch.setattr("subprocess.run", forbidden)
    monkeypatch.setattr(saved.service, "current_choices", forbidden)
    # No result document, including private camera data, is decoded in Python.
    original_loads = json.loads
    def compact_only(raw, *args, **kwargs):
        assert "forbidden-base64" not in raw
        return original_loads(raw, *args, **kwargs)
    monkeypatch.setattr(json, "loads", compact_only)
    choice = saved.service.execution_choice(value["id"])
    assert choice == {key: expected[key] for key in choice}
    assert before == list(saved.store.db.iterdump()) and changes == saved.store.db.total_changes


@pytest.mark.parametrize("mutation", ["missing", "binding", "ledger", "result"])
def test_exact_source_rejects_missing_or_corrupt_history(saved, mutation):
    value = saved.create("historical")
    run_id, _ = saved.attempt(value)
    with saved.store.db:
        if mutation == "binding":
            saved.store.db.execute("UPDATE protocol_executions SET document='{}' WHERE id=?", (value["id"],))
        elif mutation == "ledger":
            saved.store.db.execute("UPDATE protocol_case_attempts SET case_id='unknown' WHERE run_id=?", (run_id,))
        elif mutation == "result":
            saved.store.db.execute("UPDATE protocol_case_attempts SET result='{}' WHERE run_id=?", (run_id,))
    with pytest.raises(HTTPException) as error:
        saved.service.execution_choice("missing" if mutation == "missing" else value["id"])
    assert error.value.status_code == (404 if mutation == "missing" else 409)


@pytest.mark.parametrize("profile,seed", [(PROFILE, None), (REFERENCE_PROFILE, 71)])
def test_complete_comparison_preserves_denominator_task_failure_and_models(saved, profile, seed):
    left, right = [saved.create(name, profile=profile, reference_seed=seed) for name in ("left", "right")]
    _complete(saved, left, (True, True))
    _complete(saved, right)
    result = saved.service.compare([left["id"], right["id"]])
    assert result["schema_version"] == SCHEMA
    assert result["same_conditions"] and result["score_comparison_available"]
    assert result["pairwise"] == [{"left_execution_id": "left", "right_execution_id": "right", "success_rate_difference": .5}]
    item = result["executions"][1]
    assert item["results_complete"] and item["task_failures"] == 1 and item["progress"]["success_rate"] == .5
    assert item["denominators"]["protocol_expected_cases"] == 6500 and item["progress"]["denominator"] == 2
    assert item["group_summaries"]["tasks"][0]["progress"] == item["progress"]
    assert len(item["cases"]) == 2 and item["cases"][1]["result"]["episodes"][0]["outcome"] == "TASK_FAILURE"
    assert item["official_benchmark_score"] is False and result["official_score_available"] is False
    assert result["sha256"] == digest({k: v for k, v in result.items() if k != "sha256"})


def test_report_stable_read_only_and_omits_media_and_private_rpc(saved, monkeypatch):
    left, right = [saved.create(name) for name in ("left", "right")]
    _complete(saved, left)
    _complete(saved, right)
    before = list(saved.store.db.iterdump())
    changes = saved.store.db.total_changes
    def forbidden(*args, **kwargs):
        pytest.fail("Historical comparison must not inspect current admission or start native code")
    monkeypatch.setattr("local_platform.evaluation_protocols.get_protocol", forbidden)
    monkeypatch.setattr("subprocess.run", forbidden)
    one = saved.service.compare(["left", "right"])
    assert one == saved.service.compare(["left", "right"])
    assert before == list(saved.store.db.iterdump()) and saved.store.db.total_changes == changes
    serialized = json.dumps(one)
    assert all(private not in serialized for private in ("super-secret", "private-rpc", "forbidden-base64", "private-model-python"))
    assert "policy-actions.jsonl" in serialized and "rpc_elapsed_ns" in serialized


@pytest.mark.parametrize("status", ["queued", "running", "failed", "cancelled", "unstarted", "blocked"])
def test_partial_or_abnormal_results_keep_original_denominator(saved, status):
    left = saved.create("left")
    right = saved.create("right", blocked=status == "blocked")
    _complete(saved, left)
    if status not in {"blocked", "unstarted"}:
        saved.attempt(right, 0, success=True)
        saved.attempt(right, 1, status=status)
    report = saved.service.compare(["left", "right"])
    item = report["executions"][1]
    assert not report["score_comparison_available"] and not report["pairwise"]
    assert item["progress"]["denominator"] == len(item["cases"]) == 2
    assert item["progress"]["success_rate"] is None and not item["results_complete"]
    assert item["group_summaries"]["tasks"][0]["progress"]["success_rate"] is None


def test_latest_attempt_only_with_deleted_run_keeps_history_and_evidence(saved):
    left, right = [saved.create(name) for name in ("left", "right")]
    _complete(saved, left)
    saved.attempt(right, 0, status="failed", deleted=True)
    saved.attempt(right, 0, status="cancelled", ordinal=2, deleted=True)
    saved.attempt(right, 0, success=True, ordinal=3, deleted=True)
    saved.attempt(right, 1, success=False)
    report = saved.service.compare(["left", "right"])
    case = report["executions"][1]["cases"][0]
    assert report["score_comparison_available"]
    assert case["run_deleted"] and not case["run_record_available"] and case["result"]["success"]
    assert [a["status"] for a in case["attempts"]] == ["failed", "cancelled", "succeeded"]
    assert case["attempts"][0]["result"]["episodes"][0]["error"]["detail"] == "policy disconnected"
    assert case["attempts"][1]["error"] == "operator cancelled"


@pytest.mark.parametrize("change,expected", [
    ({"runtime_version": "changed"}, "runtime_identity_sha256"),
    ({"implementation": "f" * 64}, "implementation_sha256"),
    ({"overrides": {"max_steps": 3}}, "case_set_sha256"),
    ({"overrides": {"initial_state_indices": [7, 18]}}, "case_set_sha256"),
    ({"overrides": {"eval_seeds": [88]}}, "case_set_sha256"),
    ({"profile": REFERENCE_PROFILE, "reference_seed": 71}, "protocol"),
])
def test_distinct_conditions_keep_full_parallel_cases_without_delta(saved, change, expected):
    left, right = saved.create("left"), saved.create("right", **change)
    _complete(saved, left)
    _complete(saved, right)
    report = saved.service.compare(["left", "right"])
    assert not report["same_conditions"] and not report["score_comparison_available"] and not report["pairwise"]
    assert expected in {item["field"] for item in report["differences"]}
    assert all(len(item["cases"]) == 2 and item["progress"]["success_rate"] == .5 for item in report["executions"])


@pytest.mark.parametrize("difference", ["execution_horizon", "image_size", "actual_initial_state"])
def test_actual_policy_and_initial_state_differences_are_conditions(saved, difference):
    left, right = saved.create("left"), saved.create("right")
    _complete(saved, left)
    for index in range(2):
        run_id, result = saved.attempt(right, index)
        if difference == "actual_initial_state":
            result["episodes"][0]["reference_state_sha256"] = "a" * 64
        else:
            result["integration_plan"][difference] = 1 if difference == "execution_horizon" else [224, 224]
            result["integration_plan"]["sha256"] = integration_digest({k: v for k, v in result["integration_plan"].items() if k != "sha256"})
            result["policy_protocol"]["integration_plan_sha256"] = result["integration_plan"]["sha256"]
        _rewrite_result(saved, run_id, result)
    report = saved.service.compare(["left", "right"])
    assert not report["same_conditions"] and not report["pairwise"]
    assert "cases" in {item["field"] for item in report["differences"]}


def test_missing_actual_evidence_never_equates_two_unknowns(saved):
    for name in ("left", "right"):
        value = saved.create(name)
        for index in range(2):
            saved.attempt(value, index, missing_evidence=True)
    report = saved.service.compare(["left", "right"])
    assert not report["conditions_complete"] and not report["same_conditions"] and not report["pairwise"]
    assert all(report["condition_issues"].values())
    assert all(item["progress"]["success_rate"] == 1 for item in report["executions"])


@pytest.mark.parametrize("field", ["runtime_identity", "execution_horizon", "prediction_horizon",
                                  "input_profile", "observation_mapping", "action_mapping"])
def test_missing_actual_runtime_or_core_integration_never_equates_two_unknowns(saved, field):
    for name in ("left", "right"):
        value = saved.create(name)
        for index in range(2):
            run_id, result = saved.attempt(value, index)
            if field == "runtime_identity":
                del result[field]
            else:
                del result["integration_plan"][field]
                result["integration_plan"]["sha256"] = integration_digest(
                    {key: item for key, item in result["integration_plan"].items() if key != "sha256"})
                result["policy_protocol"]["integration_plan_sha256"] = result["integration_plan"]["sha256"]
            _rewrite_result(saved, run_id, result)
    report = saved.service.compare(["left", "right"])
    assert not report["conditions_complete"] and not report["same_conditions"] and not report["pairwise"]
    assert all(report["condition_issues"].values())
    assert all(item["progress"]["success_rate"] == 1 for item in report["executions"])


def test_explicit_native_failure_cannot_claim_success(saved):
    left, right = saved.create("left"), saved.create("right")
    _complete(saved, left)
    run_id, result = saved.attempt(right, 0, success=True)
    saved.attempt(right, 1)
    result["episodes"][0]["native_success"] = False
    _rewrite_result(saved, run_id, result)
    with pytest.raises(HTTPException) as error:
        saved.service.compare(["left", "right"])
    assert error.value.status_code == 409 and "原生成功证据" in error.value.detail


def test_future_protocol_records_remain_visible_without_claiming_known_conditions(saved):
    for name in ("left", "right"):
        value = saved.create(name, blocked=True)
        protocol = get_protocol("robodojo-simulation42.v1")
        value["protocol_snapshot"] = protocol
        value["plan"] = expand_plan(protocol["id"], configuration_ids=[protocol["configurations"][0]["id"]], overrides={"episodes": 2})
        value["admission"] = {c["id"]: {"reasons": ["future execution adapter unavailable"]} for c in value["plan"]["configurations"]}
        value["runtime"] = None
        value["fixed_model"] = None
        _rewrite(saved, value)
    report = saved.service.compare(["left", "right"])
    assert not report["same_conditions"] and not report["conditions_complete"] and not report["pairwise"]
    assert all(item["cases"] and item["progress"]["success_rate"] is None for item in report["executions"])
    assert all(item["protocol"]["benchmark_id"] == "robodojo" for item in report["executions"])


def test_case_sets_are_never_reduced_to_intersection(saved):
    left = saved.create("left")
    right = saved.create("right", overrides={"initial_state_indices": [7]})
    _complete(saved, left)
    saved.attempt(right, 0)
    report = saved.service.compare(["left", "right"])
    assert [item["progress"]["denominator"] for item in report["executions"]] == [2, 1]
    assert [len(item["cases"]) for item in report["executions"]] == [2, 1]
    assert not report["same_conditions"] and not report["pairwise"]


def test_reference_explicit_seed_is_actual_execution_condition(saved):
    left = saved.create("left", profile=REFERENCE_PROFILE, reference_seed=17)
    right = saved.create("right", profile=REFERENCE_PROFILE, reference_seed=18)
    _complete(saved, left)
    _complete(saved, right)
    report = saved.service.compare(["left", "right"])
    assert left["plan"]["case_set_sha256"] == right["plan"]["case_set_sha256"]
    assert not report["same_conditions"] and not report["pairwise"]
    assert "reference_seed" in {item["field"] for item in report["differences"]}


def test_capture_difference_is_visible_and_suppresses_delta(saved):
    left, right = saved.create("left"), saved.create("right")
    right["capture"] = right["request"]["capture"] = True
    with saved.store.db:
        saved.store.db.execute("UPDATE protocol_executions SET capture=1 WHERE id='right'")
    _rewrite(saved, right)
    _complete(saved, left)
    _complete(saved, right)
    report = saved.service.compare(["left", "right"])
    assert not report["same_conditions"] and not report["pairwise"]
    assert "capture" in {item["field"] for item in report["differences"]}


def test_incomplete_runtime_identity_is_unknown_even_with_valid_digest(saved):
    for name in ("left", "right"):
        value = saved.create(name)
        value["runtime"]["runtime_identity"] = _sealed({})
        _rewrite(saved, value)
        _complete(saved, value)
    report = saved.service.compare(["left", "right"])
    assert not report["conditions_complete"] and not report["same_conditions"]


@pytest.mark.parametrize("mode", ["binding_digest", "plan_digest", "duplicate_case", "missing_case", "unknown_ledger_case", "ordinal_gap", "bad_result_case", "bad_result_seed", "missing_result", "bad_runtime_digest"])
def test_corrupt_records_fail_closed(saved, mode):
    left, right = saved.create("left"), saved.create("right")
    _complete(saved, left)
    run_id, result = saved.attempt(right)
    saved.attempt(right, 1)
    if mode == "binding_digest":
        with saved.store.db:
            saved.store.db.execute("UPDATE protocol_executions SET sha256=? WHERE id='right'", ("0" * 64,))
    elif mode in {"plan_digest", "duplicate_case", "missing_case", "bad_runtime_digest"}:
        if mode == "plan_digest":
            right["plan"]["sha256"] = "0" * 64
        elif mode == "bad_runtime_digest":
            right["runtime"]["runtime_identity"]["sha256"] = "0" * 64
        else:
            if mode == "duplicate_case":
                right["plan"]["cases"][1] = deepcopy(right["plan"]["cases"][0])
            else:
                right["plan"]["cases"].pop()
                right["plan"]["requested_cases"] = right["plan"]["effective_case_denominator"] = 1
            right["plan"]["case_set_sha256"] = digest([c["case_id"] for c in right["plan"]["cases"]])
            right["plan"]["sha256"] = digest({k: v for k, v in right["plan"].items() if k != "sha256"})
        _rewrite(saved, right)
    elif mode in {"unknown_ledger_case", "ordinal_gap", "missing_result"}:
        field, value = {"unknown_ledger_case": ("case_id", "unknown"), "ordinal_gap": ("ordinal", 2), "missing_result": ("result", None)}[mode]
        with saved.store.db:
            saved.store.db.execute(f"UPDATE protocol_case_attempts SET {field}=? WHERE run_id=?", (value, run_id))
    else:
        if mode == "bad_result_case":
            result["case_id"] = "wrong"
        else:
            result["episodes"][0]["policy_seed"] += 1
        _rewrite_result(saved, run_id, result)
    with pytest.raises(HTTPException) as error:
        saved.service.compare(["left", "right"])
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as streamed_error:
        saved.service.compare(["left", "right"], case_sink=lambda *args: None)
    assert streamed_error.value.status_code == 409


@pytest.mark.parametrize("ids", [[], ["one"], ["same", "same"], ["a", "b", "c", "d", "e"], ["", "b"], [None, "b"], "ab"])
def test_ids_validate_before_snapshot(saved, ids):
    with pytest.raises(HTTPException) as error:
        saved.service.compare(ids)
    assert error.value.status_code == 422


def test_missing_execution_is_404_and_four_are_supported(saved):
    with pytest.raises(HTTPException) as error:
        saved.service.compare(["missing", "other"])
    assert error.value.status_code == 404
    for name in ("a", "b", "c", "d"):
        _complete(saved, saved.create(name))
    report = saved.service.compare(["a", "b", "c", "d"])
    assert len(report["pairwise"]) == 6 and report["score_comparison_available"]


def test_binding_and_ledger_share_one_snapshot_during_concurrent_write(saved, monkeypatch):
    for name in ("left", "right"):
        _complete(saved, saved.create(name))
    original = saved.service.compare(["left", "right"])
    connect = sqlite3.connect
    changed = False
    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        def update_after_binding_read(sql):
            nonlocal changed
            if "FROM protocol_case_attempts" in sql and not changed:
                changed = True
                row = saved.store.db.execute("SELECT run_id,result FROM protocol_case_attempts WHERE execution_id='right' ORDER BY case_id LIMIT 1").fetchone()
                result = json.loads(row["result"])
                result["success"] = result["episodes"][0]["success"] = not result["success"]
                result["episodes"][0]["outcome"] = "SUCCESS" if result["success"] else "TASK_FAILURE"
                _rewrite_result(saved, row["run_id"], result)
        db.set_trace_callback(update_after_binding_read)
        return db
    monkeypatch.setattr("local_platform.evaluation.comparison.service.sqlite3.connect", traced)
    assert saved.service.compare(["left", "right"]) == original
    assert changed
    assert saved.service.compare(["left", "right"])["sha256"] != original["sha256"]


@pytest.mark.parametrize("status", ["complete", "failed", "cancelled", "blocked", "unstarted"])
def test_case_sink_preserves_cases_summaries_and_canonical_condition_hashes(saved, status):
    left = saved.create("left")
    right = saved.create("right", blocked=status == "blocked")
    _complete(saved, left)
    if status == "complete":
        saved.attempt(right, 0, status="failed", deleted=True)
        saved.attempt(right, 0, status="cancelled", ordinal=2, deleted=True)
        saved.attempt(right, 0, success=True, ordinal=3, deleted=True)
        saved.attempt(right, 1, success=False)
    elif status in {"failed", "cancelled"}:
        saved.attempt(right, 0)
        saved.attempt(right, 1, status=status)
    expected = saved.service.compare(["left", "right"])
    collected, positions = {"left": [], "right": []}, []
    def collect(identifier, index, case):
        positions.append((identifier, index))
        collected[identifier].append(case)
    summary = saved.service.compare(["left", "right"], case_sink=collect)
    assert positions == [(identifier, index) for identifier in ("left", "right") for index in range(2)]
    assert summary["sha256"] == digest({key: item for key, item in summary.items() if key != "sha256"})
    for item in summary["executions"]:
        assert "cases" not in item and item.pop("case_count") == 2
        item["cases"] = collected[item["id"]]
    summary["sha256"] = digest({key: item for key, item in summary.items() if key != "sha256"})
    assert summary == expected


def test_streamed_condition_hash_is_identical_to_original_canonical_document(saved):
    from local_platform.evaluation.comparison.service import DENOMINATORS, _pick
    values = [saved.create(name, profile=REFERENCE_PROFILE, reference_seed=71) for name in ("left", "right")]
    for value in values:
        _complete(saved, value)
    report = saved.service.compare(["left", "right"])
    for value, item in zip(values, report["executions"]):
        plan, runtime = value["plan"], value["runtime"]
        original = {"protocol": plan["protocol"], "classification": plan["classification"],
            "comparison_scope": "reference_saved_protocol_cases", "capture": value["capture"],
            "denominators": {key: plan[key] for key in DENOMINATORS}, "plan_sha256": plan["sha256"],
            "case_set_sha256": plan["case_set_sha256"], "planner_sha256": value["planner_sha256"],
            "runtime_identity_sha256": runtime["runtime_identity"]["sha256"],
            "runtime_binding_sha256": digest(_pick(runtime, ("runtime_identity", "python", "python_version", "versions", "source_path"))),
            "implementation_sha256": value["implementation_sha256"], "reference_seed": 71,
            "cases": [case["conditions"] for case in item["cases"]]}
        assert item["conditions_sha256"] == digest(original)


def test_axis_differences_bound_preview_but_digest_every_unique_value(saved):
    for name in ("left", "right"):
        value = saved.create(name, overrides={"initial_state_indices": list(range(25))})
        for index in range(25):
            run_id, result = saved.attempt(value, index)
            result["episodes"][0]["reference_state_sha256"] = digest((name if index == 24 else "common", index))
            _rewrite_result(saved, run_id, result)
    captured = {name: [] for name in ("left", "right")}
    report = saved.service.compare(["left", "right"], case_sink=lambda name, index, case: captured[name].append(case))
    difference = next(item for item in report["differences"] if item["field"] == "cases.actual.reference_state_sha256")
    for name in captured:
        expected = [digest((name if index == 24 else "common", index)) for index in range(25)]
        assert difference["values"][name] == {"preview": expected[:20], "total": 25,
            "sha256": digest(expected), "truncated": True}
        assert len(captured[name]) == 25
    assert not report["same_conditions"] and not report["pairwise"]


def test_streaming_keeps_one_snapshot_through_callback_writes(saved):
    for name in ("left", "right"):
        _complete(saved, saved.create(name))
    expected = saved.service.compare(["left", "right"])
    captured = {name: [] for name in ("left", "right")}
    def collect(name, index, case):
        captured[name].append(case)
        if (name, index) == ("left", 0):
            with saved.store.db:
                saved.store.db.execute("DELETE FROM runs WHERE id='right-0-1'")
                saved.store.db.execute("UPDATE protocol_case_attempts SET run_deleted=1 WHERE run_id='right-0-1'")
    summary = saved.service.compare(["left", "right"], case_sink=collect)
    for item in summary["executions"]:
        item.pop("case_count")
        item["cases"] = captured[item["id"]]
    summary["sha256"] = digest({key: item for key, item in summary.items() if key != "sha256"})
    assert summary == expected
    assert saved.service.compare(["left", "right"])["sha256"] != expected["sha256"]


def test_case_cursor_uses_composite_index_and_never_fetches_all_results(saved, monkeypatch):
    for name in ("left", "right"):
        _complete(saved, saved.create(name))
    sql = """SELECT a.*, r.id IS NOT NULL AS run_exists
        FROM protocol_case_attempts a LEFT JOIN runs r ON r.id=a.run_id
        WHERE a.execution_id=? AND a.case_id=? ORDER BY a.ordinal"""
    query_plan = " ".join(row[3] for row in saved.store.db.execute("EXPLAIN QUERY PLAN " + sql, ("left", "unused")))
    assert "INDEX sqlite_autoindex_protocol_case_attempts_" in query_plan
    assert "(execution_id=? AND case_id=?)" in query_plan
    assert "USE TEMP B-TREE" not in query_plan
    connections = []
    class Cursor(sqlite3.Cursor):
        def fetchall(self):
            pytest.fail("Comparison must not materialize full source query results")
    class Connection(sqlite3.Connection):
        def execute(self, sql, parameters=()):
            if "SELECT a.*" in sql:
                assert "a.execution_id=? AND a.case_id=?" in sql
            return self.cursor(factory=Cursor).execute(sql, parameters)
    connect = sqlite3.connect
    def guarded(*args, **kwargs):
        result = connect(*args, **kwargs, factory=Connection)
        connections.append(result)
        return result
    monkeypatch.setattr("local_platform.evaluation.comparison.service.sqlite3.connect", guarded)
    saved.service.compare(["left", "right"], case_sink=lambda *args: None)
    assert len(connections) == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_sink_failure_propagates_and_closes_read_transaction(saved, monkeypatch):
    for name in ("left", "right"):
        _complete(saved, saved.create(name))
    connections, connect = [], sqlite3.connect
    def tracked(*args, **kwargs):
        db = connect(*args, **kwargs)
        connections.append(db)
        return db
    monkeypatch.setattr("local_platform.evaluation.comparison.service.sqlite3.connect", tracked)
    error = ValueError("consumer could not persist report")
    def fail(*args):
        raise error
    with pytest.raises(ValueError) as caught:
        saved.service.compare(["left", "right"], case_sink=fail)
    assert caught.value is error
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        connections[0].execute("SELECT 1")


def test_postgres_history_projects_typed_metrics_and_counts(postgres_credentials, monkeypatch, request):
    from threading import RLock
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.migration.importer import activate
    from local_platform.protocol_execution.api import mount_protocol_execution_api
    from local_platform.protocol_execution.history_controllers import live_controllers
    from local_platform.protocol_plans.service import ProtocolPlanService

    activate(postgres_credentials[0], empty=True)
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    history = request.getfixturevalue("saved")
    record = history.create("pe-history")
    history.attempt(record, index=0, success=False)
    history.attempt(record, index=0, ordinal=2, success=True)
    history.attempt(record, index=1, success=False)
    manager = SimpleNamespace(store=history.store, directory=history.store.directory, proc_lock=RLock())
    service = ProtocolExecutionService(manager, ProtocolPlanService)
    controller, _ = history.store.create({"protocol_execution_id": "pe-history", "protocol_task_controller": True}, {}, None)
    assert [run["id"] for run in live_controllers(service, "pe-history")] == [controller["id"]]
    app = FastAPI()
    mount_protocol_execution_api(app, service)
    with TestClient(app) as client:
        url = "/api/protocol-executions"
        assert client.get(url).json()["items"][0]["progress"]["successes"] == 1
        assert client.get(url + "/pe-history").json()["progress"]["successes"] == 1
        cases = client.get(url + "/pe-history/cases")
        assert cases.status_code == 200
        assert len(cases.json()["items"][0]["attempts"]) == 2
        latest = service._attempts("pe-history")[record["plan"]["cases"][0]["case_id"]][-1]["result"]
        assert latest["success"] is True and latest["episodes"][0]["success"] is True
        assert isinstance(latest["episodes"][0]["steps"], int) and "provenance" not in latest
