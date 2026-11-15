"""Metadata-only RoboCasa bridge tests; no simulator, GPU or model admission."""
import json
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, FastAPI
from fastapi.testclient import TestClient

from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.evaluation.comparison.service import EvaluationComparisonService
from local_platform.evaluation.comparison.reports import ComparisonReportStore
from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api
from local_platform.composed_evaluations.service import ComposedEvaluationService
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.robocasa_execution.ledger import STATE_FIELDS
from tests.native_execution.robocasa_history_fixture import history_run


@pytest.fixture
def bridge(robocasa_history_fixture_service):
    standard = ProtocolExecutionService(robocasa_history_fixture_service.manager, robocasa_history_fixture_service.plans)
    robocasa_history_fixture_service.test.model.update(manifest_sha256="a" * 64, weights_sha256="b" * 64)
    robocasa_history_fixture_service.manager.models = SimpleNamespace(model=robocasa_history_fixture_service.registry.model, list=lambda: [robocasa_history_fixture_service.test.model])
    return (ComposedEvaluationService(robocasa_history_fixture_service.manager, robocasa_history_fixture_service.plans, standard, robocasa=robocasa_history_fixture_service),
            EvaluationComparisonService(robocasa_history_fixture_service.store))


def pair(robocasa_history_fixture_service):
    return (robocasa_history_fixture_service.create(robocasa_history_fixture_service.test.payload), robocasa_history_fixture_service.create({**robocasa_history_fixture_service.test.payload, "capture": False}))


def attempt(robocasa_history_fixture_service, sid, outcome, *, owner="synthetic-worker"):
    state = robocasa_history_fixture_service.ledger.context(sid)
    token = robocasa_history_fixture_service.ledger.begin(sid, attempt_id=f"try-{state['sequence']}", owner_id=owner, expected_sequence=state["sequence"])
    if outcome == "running":
        return token
    if outcome == "interrupted":
        robocasa_history_fixture_service.ledger.recover(sid, abandoned_attempt_id=token["attempt_id"], expected_sequence=state["sequence"] + 1,
                               key=token["attempt_id"] + ":recover", reason="synthetic stopped-worker proof")
        return token
    horizon = state["cases"][state["cursor"]]["max_steps"]
    return robocasa_history_fixture_service.ledger.finish(token, outcome=outcome, steps=horizon if outcome == "task_failure" else 1,
                                 success=outcome == "success", key=token["attempt_id"] + ":finish", metadata={"synthetic_test": True})


def test_exact_robocasa_choice_matches_later_page_without_live_services(robocasa_history_fixture_service, bridge, monkeypatch):
    _, core = bridge
    first, _ = pair(robocasa_history_fixture_service)
    attempt(robocasa_history_fixture_service, first["streams"][0]["stream_id"], "success")
    expected = core.robocasa_choices(offset=1, limit=1)["items"][0]
    before, changes = list(robocasa_history_fixture_service.store.db.iterdump()), robocasa_history_fixture_service.store.db.total_changes

    def forbidden(*args, **kwargs):
        pytest.fail("Exact native history must not use current models, runtime or list scans")

    monkeypatch.setattr(robocasa_history_fixture_service.registry, "model", forbidden)
    for name in ("_bundle",):
        monkeypatch.setattr(robocasa_history_fixture_service, name, forbidden)
    monkeypatch.setattr(core, "robocasa_choices", forbidden)
    app = FastAPI()
    mount_evaluation_comparison_api(app, SimpleNamespace(core=core))
    with TestClient(app) as client:
        response = client.get("/api/protocol-comparison-sources/executions/" + expected["id"])
    assert response.status_code == 200 and response.json() == expected
    assert response.headers["cache-control"] == "no-store"
    assert before == list(robocasa_history_fixture_service.store.db.iterdump()) and changes == robocasa_history_fixture_service.store.db.total_changes
    with robocasa_history_fixture_service.store.db:
        robocasa_history_fixture_service.store.db.execute("UPDATE robocasa_executions SET document='{}' WHERE id=?", (expected["id"],))
    with pytest.raises(HTTPException) as error:
        core.execution_choice(expected["id"])
    assert error.value.status_code == 409


def test_ordered_prefix_interruption_retry_and_task_horizon_keep_denominators(robocasa_history_fixture_service, bridge):
    _, core = bridge
    first, second = pair(robocasa_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    for outcome in ("cancelled", "error", "budget_exhausted", "interrupted", "success", "task_failure", "running"):
        attempt(robocasa_history_fixture_service, sid, outcome)
    report = core.compare([first["id"], second["id"]])
    item = report["executions"][0]
    assert item["denominators"]["protocol_expected_cases"] == 2500
    assert item["denominators"]["reference_selected_cases"] == 100
    assert item["progress"] == {"completed_cases": 2, "finished_cases": 2, "successes": 1, "denominator": 8, "coverage": .25, "success_rate": None}
    assert item["counts"]["running"] == 1 and item["counts"]["READY"] == 5
    assert item["task_failures"] == 1
    completed = [case for case in item["cases"] if case["result"]]
    assert len(completed[0]["attempts"]) == 5
    assert [x["outcome"] for x in completed[0]["attempts"]] == ["cancelled", "error", "budget_exhausted", "interrupted", "success"]
    assert completed[1]["result"]["episodes"][0]["termination"] == "task_failure"
    assert item["reference_pipeline_conformance"] == "NOT_VERIFIED"
    assert not report["pairwise"] and not report["score_comparison_available"]
    assert any(x["field"] == "capture" for x in report["differences"])
    assert {case["conditions"]["seed_binding"]["kind"] for case in item["cases"]} == {"ordered_native_reset_stream"}


@pytest.mark.parametrize("outcome", ["cancelled", "error", "budget_exhausted", "interrupted"])
def test_stop_outcomes_never_consume_case_or_score(robocasa_history_fixture_service, bridge, outcome):
    _, core = bridge
    first, second = pair(robocasa_history_fixture_service)
    attempt(robocasa_history_fixture_service, first["streams"][0]["stream_id"], outcome)
    item = core.compare([first["id"], second["id"]])["executions"][0]
    assert item["progress"]["completed_cases"] == item["task_failures"] == 0
    assert item["progress"]["denominator"] == 8 and item["counts"]["READY"] == 7
    assert all(case["result"] is None for case in item["cases"])


@pytest.mark.parametrize("mutation", ["token", "outcome", "steps", "cursor", "binding", "plan", "runtime", "model", "case_set", "denominator"])
def test_frozen_reference_or_ledger_inconsistency_rejected_even_with_local_rehash(robocasa_history_fixture_service, bridge, mutation):
    _, core = bridge
    first, second = pair(robocasa_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    attempt(robocasa_history_fixture_service, sid, "task_failure")
    value = robocasa_history_fixture_service._load(first["id"])
    with robocasa_history_fixture_service.store.db:
        if mutation in {"plan", "runtime", "model"}:
            (robocasa_history_fixture_service.directory / first["id"] / value[mutation + "_reference"]["path"]).write_text("{}")
        elif mutation in {"case_set", "denominator"}:
            if mutation == "denominator":
                value["official_denominator"] -= 1
            else:
                value["streams"][0]["requested_cases"] += 1
            robocasa_history_fixture_service.store.db.execute("UPDATE robocasa_executions SET document=?,sha256=? WHERE id=?", (json.dumps(value), digest(value), first["id"]))
        elif mutation == "binding":
            robocasa_history_fixture_service.store.db.execute("UPDATE robocasa_streams SET binding='{}' WHERE id=?", (sid,))
        elif mutation == "cursor":
            row = dict(robocasa_history_fixture_service.store.db.execute("SELECT * FROM robocasa_streams WHERE id=?", (sid,)).fetchone());row["cursor"] = 2
            robocasa_history_fixture_service.store.db.execute("UPDATE robocasa_streams SET cursor=?,state_sha256=? WHERE id=?", (2, digest({k: row[k] for k in STATE_FIELDS}), sid))
        else:
            row = robocasa_history_fixture_service.store.db.execute("SELECT * FROM robocasa_attempts WHERE stream_id=?", (sid,)).fetchone();record=json.loads(row["document"])
            if mutation == "token":
                record["token"]["epoch"] = record["epoch"] = 9
            elif mutation == "outcome":
                record["outcome"] = "error"
            else:
                record["steps"] -= 1
            robocasa_history_fixture_service.store.db.execute("UPDATE robocasa_attempts SET document=?,sha256=? WHERE stream_id=?", (json.dumps(record),digest(record),sid))
    with pytest.raises(HTTPException) as error:
        core.compare([first["id"], second["id"]])
    assert error.value.status_code == 409


@pytest.mark.parametrize("split", ["pretrain", "target"])
def test_complete_2500_plan_page_export_and_history_ignore_current_runtime(robocasa_history_fixture_service, bridge, monkeypatch, split):
    _, core = bridge
    protocol = get_protocol(f"robocasa-target50-{split}.v2")
    plan = robocasa_history_fixture_service.plans.create({"name": "full 2500 metadata fixture", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
    robocasa_history_fixture_service.test.payload["plan_id"] = plan["id"]
    first, second = pair(robocasa_history_fixture_service)
    assert first["requested_cases"] == 2500
    monkeypatch.setattr(robocasa_history_fixture_service.registry, "model", lambda *_args, **_kw: pytest.fail("history queried current model"))
    reports = ComparisonReportStore(core, robocasa_history_fixture_service.manager.directory / "reports")
    snapshot = reports.create([first["id"], second["id"]])
    page = reports.cases(snapshot["id"], first["id"], offset=2490, limit=10)
    assert page["total"] == 2500 and len(page["items"]) == 10 and all(c["status"] == "READY" for c in page["items"])
    stream, _ = reports.open_export(snapshot["id"])
    with stream:
        report = json.load(stream)
    assert len(report["executions"][0]["case_refs"]) == 2500
    assert report["executions"][0]["progress"]["denominator"] == 2500
    groups = report["executions"][0]["group_summaries"]["suites"]
    assert [(group["id"], group["progress"]["denominator"]) for group in groups] == [
        ("atomic_seen", 900), ("composite_seen", 800), ("composite_unseen", 800)]
    assert all(group["progress"]["coverage"] == 0 and group["progress"]["success_rate"] is None
               for group in groups)
    app = FastAPI();mount_evaluation_comparison_api(app, reports)
    with TestClient(app) as client:
        page = client.get('/api/protocol-comparison-sources/robocasa-native?offset=1&limit=1').json()
        assert page["total"] == 2 and len(page["items"]) == 1
        assert page["items"][0]["source_kind"] == "robocasa_native_stream"
        assert client.get('/api/protocol-comparison-sources/robocasa-native?limit=101').status_code == 422


def test_official_task_groups_keep_partial_coverage_failures_and_retry_denominators(robocasa_history_fixture_service, bridge):
    _, core = bridge
    protocol = get_protocol("robocasa-target50-pretrain.v2")
    task_ids = {}
    for config in protocol["configurations"]:
        task_ids.setdefault(config["groups"]["task_group"], config["id"])
    plan = robocasa_history_fixture_service.plans.create({"name": "Three task groups, synthetic outcomes", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
        "configuration_ids": list(task_ids.values()), "overrides": {"episodes": 2}}})
    robocasa_history_fixture_service.test.payload["plan_id"] = plan["id"]
    first, second = pair(robocasa_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    for outcome in ("success", "task_failure", "cancelled"):
        attempt(robocasa_history_fixture_service, sid, outcome)
    partial = core.compare([first["id"], second["id"]])["executions"][0]
    groups = {group["id"]: group for group in partial["group_summaries"]["suites"]}
    assert set(groups) == {"atomic_seen", "composite_seen", "composite_unseen"}
    assert {group["progress"]["denominator"] for group in groups.values()} == {2}
    assert groups["atomic_seen"]["task_failures"] == 1
    assert groups["atomic_seen"]["progress"]["success_rate"] == .5
    assert groups["composite_seen"]["counts"]["cancelled"] == 1
    assert groups["composite_seen"]["progress"]["completed_cases"] == 0
    assert groups["composite_seen"]["progress"]["success_rate"] is None
    assert groups["composite_unseen"]["progress"]["success_rate"] is None
    assert partial["progress"]["success_rate"] is None

    for outcome in ("task_failure", "task_failure", "success", "success"):
        attempt(robocasa_history_fixture_service, sid, outcome)
    complete = core.compare([first["id"], second["id"]])["executions"][0]
    groups = {group["id"]: group for group in complete["group_summaries"]["suites"]}
    assert {key: group["progress"]["success_rate"] for key, group in groups.items()} == {
        "atomic_seen": .5, "composite_seen": 0., "composite_unseen": 1.}
    assert all(group["progress"]["coverage"] == 1 and group["progress"]["denominator"] == 2
               for group in groups.values())
    assert complete["progress"]["success_rate"] == .5 and complete["task_failures"] == 3
    assert complete["interrupted_attempts"] == 1
    assert not complete["official_score_available"]


def test_complete_selected_prefix_still_never_claims_official_or_same_conditions(robocasa_history_fixture_service, bridge):
    _, core = bridge
    first, second = pair(robocasa_history_fixture_service)
    for stream in first["streams"]:
        for index in range(stream["requested_cases"]):
            attempt(robocasa_history_fixture_service, stream["stream_id"], "success" if index % 2 else "task_failure")
    value = core.compare([first["id"], second["id"]])["executions"][0]
    assert value["results_complete"] and value["progress"]["success_rate"] == .5
    assert value["native_reference_denominator"] == 200 and value["denominators"]["reference_selected_cases"] == 100
    assert not value["conditions_complete"] and not value["official_score_available"]
    assert {g["progress"]["denominator"] for g in value["group_summaries"]["tasks"]} == {4}


def test_attempt_run_link_survives_deleted_outer_run_without_losing_result(robocasa_history_fixture_service, bridge):
    _, core = bridge
    first, second = pair(robocasa_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    owner = history_run(robocasa_history_fixture_service, first, sid)
    attempt(robocasa_history_fixture_service, sid, "success", owner=owner)
    case = next(c for c in core.compare([first["id"], second["id"]])["executions"][0]["cases"] if c["result"])
    assert case["run_record_available"] and not case["run_deleted"]
    robocasa_history_fixture_service.store.update(owner, status="succeeded")
    robocasa_history_fixture_service.store.delete(owner)
    case = next(c for c in core.compare([first["id"], second["id"]])["executions"][0]["cases"] if c["result"])
    assert case["run_deleted"] and not case["run_record_available"]
    assert case["attempts"][0]["run_deleted"] and case["result"]["success"] is True
