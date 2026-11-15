"""Synthetic native streams exercise historical reporting, not model quality."""
from pathlib import Path
from types import SimpleNamespace
import json

import pytest
from fastapi import HTTPException

from local_platform.evaluation.comparison.service import EvaluationComparisonService
from local_platform.evaluation.comparison.reports import ComparisonReportStore
from local_platform.composed_evaluations.service import ComposedEvaluationService
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.evaluation_protocols import get_protocol
from tests.native_execution.robotwin_history_fixture import finish_candidate


@pytest.fixture
def bridge(robotwin_history_fixture_service):
    manager = robotwin_history_fixture_service.manager
    standard = ProtocolExecutionService(manager, robotwin_history_fixture_service.plans)
    robotwin_history_fixture_service.test.model.update(algorithm="pi05-libero", manifest_sha256="a" * 64, weights_sha256="b" * 64)
    manager.models = SimpleNamespace(model=robotwin_history_fixture_service.registry.model, list=lambda: [robotwin_history_fixture_service.test.model])
    composition = ComposedEvaluationService(manager, robotwin_history_fixture_service.plans, standard, robotwin_history_fixture_service)
    return composition, EvaluationComparisonService(robotwin_history_fixture_service.store)


def pair(robotwin_history_fixture_service):
    first = robotwin_history_fixture_service.create(robotwin_history_fixture_service.test.payload)
    second = robotwin_history_fixture_service.create({**robotwin_history_fixture_service.test.payload, "capture": False})
    return first, second


def test_exact_native_choice_matches_later_page_without_live_services(robotwin_history_fixture_service, bridge, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api
    _, core = bridge
    first, _ = pair(robotwin_history_fixture_service)
    finish_candidate(robotwin_history_fixture_service, first, first["streams"][0]["stream_id"], success=True)
    expected = core.native_choices(offset=1, limit=1)["items"][0]
    before, changes = list(robotwin_history_fixture_service.store.db.iterdump()), robotwin_history_fixture_service.store.db.total_changes

    def forbidden(*args, **kwargs):
        pytest.fail("Exact native history must not use current models, runtime or list scans")

    monkeypatch.setattr(robotwin_history_fixture_service.registry, "model", forbidden)
    assert not hasattr(type(robotwin_history_fixture_service), "_probe")
    assert not hasattr(type(robotwin_history_fixture_service), "enqueue")
    monkeypatch.setattr(core, "native_choices", forbidden)
    app = FastAPI()
    mount_evaluation_comparison_api(app, SimpleNamespace(core=core))
    with TestClient(app) as client:
        response = client.get("/api/protocol-comparison-sources/executions/" + expected["id"])
    assert response.status_code == 200 and response.json() == expected
    assert response.headers["cache-control"] == "no-store"
    assert before == list(robotwin_history_fixture_service.store.db.iterdump()) and changes == robotwin_history_fixture_service.store.db.total_changes
    with robotwin_history_fixture_service.store.db:
        robotwin_history_fixture_service.store.db.execute("UPDATE robotwin_executions SET document='{}' WHERE id=?", (expected["id"],))
    with pytest.raises(HTTPException) as error:
        core.execution_choice(expected["id"])
    assert error.value.status_code == 409


def test_native_comparison_keeps_rejections_retries_and_unexecuted_slots(robotwin_history_fixture_service, bridge):
    _, core = bridge
    first, second = pair(robotwin_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    token = robotwin_history_fixture_service.ledger.begin_candidate(sid, run_id="rejected", key="begin-reject")
    robotwin_history_fixture_service.ledger.finish_candidate(token, "expert_invalid", key="reject")
    token = robotwin_history_fixture_service.ledger.begin_candidate(sid, run_id="interrupted", key="begin-interrupt")
    robotwin_history_fixture_service.ledger.interrupt(sid, key="interrupt", reason="cancelled")
    robotwin_history_fixture_service.ledger.resume(sid, key="resume")
    token = robotwin_history_fixture_service.ledger.begin_candidate(sid, run_id="retry", key="begin-retry")
    for stage in ("expert_validated", "evaluation_ready", "policy_prepared", "policy_reset", "rollout_started"):
        robotwin_history_fixture_service.ledger.record_stage(token, stage, key=stage, metadata={"plan_success": True, "check_success": True} if stage == "expert_validated" else None)
    robotwin_history_fixture_service.ledger.finish_candidate(token, "task_result", key="counted", returned_actions=1, success=True)
    report = core.compare([first["id"], second["id"]])
    native = report["executions"][0]
    assert native["progress"]["denominator"] == 2
    assert native["denominators"]["protocol_expected_cases"] == 10000
    assert native["denominators"]["reference_selected_cases"] == 100
    assert native["counts"]["succeeded"] == 1 and native["counts"]["READY"] == 1
    assert native["progress"]["success_rate"] is None
    assert native["rejected_candidates"] == 1
    assert len(native["cases"][0]["attempts"]) == 3
    assert native["cases"][0]["result"]["actual_conditions"]["candidate_seed"] == 100001
    assert native["reference_pipeline_conformance"] == "NOT_VERIFIED"
    assert not report["score_comparison_available"] and not report["pairwise"]
    assert any(item["field"] == "capture" for item in report["differences"])


@pytest.mark.parametrize("mutation", ["slot", "event", "plan", "runtime", "binding"])
def test_native_comparison_rejects_corrupt_frozen_or_counted_evidence(robotwin_history_fixture_service, bridge, mutation):
    _, core = bridge
    first, second = pair(robotwin_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    finish_candidate(robotwin_history_fixture_service, first, sid)
    value = robotwin_history_fixture_service._load(first["id"])
    if mutation in {"plan", "runtime"}:
        ref = value["plan_reference"] if mutation == "plan" else value["streams"][0]["runtime_reference"]
        Path(ref["path"]).write_text("{}")
    else:
        with robotwin_history_fixture_service.store.db:
            sql = {"slot": "UPDATE robotwin_admission_slots SET success=1 WHERE stream_id=?",
                   "event": "UPDATE robotwin_admission_events SET document='{}' WHERE stream_id=? AND kind='candidate_finished'",
                   "binding": "UPDATE robotwin_admission_streams SET binding='{}' WHERE id=?"}[mutation]
            robotwin_history_fixture_service.store.db.execute(sql, (sid,))
    with pytest.raises(HTTPException) as error:
        core.compare([first["id"], second["id"]])
    assert error.value.status_code == 409


def test_native_snapshot_export_paginated_history_survives_model_unavailable(robotwin_history_fixture_service, bridge, monkeypatch):
    _, core = bridge
    first, second = pair(robotwin_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    finish_candidate(robotwin_history_fixture_service, first, sid, success=False)
    monkeypatch.setattr(robotwin_history_fixture_service.registry, "model", lambda *_: pytest.fail("historical report queried registry"))
    reports = ComparisonReportStore(core, robotwin_history_fixture_service.manager.directory / "reports")
    report = reports.create([first["id"], second["id"]])
    page = reports.cases(report["id"], first["id"], offset=1, limit=1)
    assert page["total"] == 2 and page["items"][0]["status"] == "READY"
    stream, _ = reports.open_export(report["id"])
    with stream:
        exported = json.load(stream)
    assert exported["executions"][0]["source_kind"] == "robotwin_native"
    assert core.native_choices()["total"] == 2


from fastapi import FastAPI
from fastapi.testclient import TestClient
from local_platform.evaluation.comparison.api import mount_evaluation_comparison_api


def test_mixed_sources_share_existing_snapshot_api_and_keep_separate_dimensions(robotwin_history_fixture_service, bridge, evaluation_comparison_saved):
    _, core = bridge
    first = robotwin_history_fixture_service.create(robotwin_history_fixture_service.test.payload)
    standard = evaluation_comparison_saved.create("libero-comparison")
    report = core.compare([first["id"], standard["id"]])
    assert {item["source_kind"] for item in report["executions"]} == {"robotwin_native", "protocol_cases"}
    assert any(item["field"] == "source_kind" for item in report["differences"])
    assert not report["score_comparison_available"]
    reports = ComparisonReportStore(core, robotwin_history_fixture_service.manager.directory / "api-reports")
    app = FastAPI()
    mount_evaluation_comparison_api(app, reports)
    with TestClient(app) as client:
        choices = client.get("/api/protocol-comparison-sources/robotwin-native", params={"plan_id": robotwin_history_fixture_service.test.plan["id"]})
        assert choices.status_code == 200 and choices.json()["total"] == 1
        assert client.get("/api/protocol-comparison-sources/robotwin-native?plan_id=missing").json()["total"] == 0
        result = client.post("/api/protocol-comparisons", json={"execution_ids": [first["id"], standard["id"]]})
        assert result.status_code == 200, result.text
        native = result.json()["executions"][0]
        assert native["case_count"] == native["progress"]["denominator"] == 2
        assert client.get(result.json()["download_url"]).status_code == 200


def test_complete_native_catalog_keeps_all_ten_thousand_requested_slots(robotwin_history_fixture_service, bridge):
    _, core = bridge
    protocol = get_protocol("robotwin-easy-hard.v2")
    plan = robotwin_history_fixture_service.plans.create({"name": "full native catalog", "selection": {"protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
    complete = robotwin_history_fixture_service.create({**robotwin_history_fixture_service.test.payload, "plan_id": plan["id"]})
    partial = robotwin_history_fixture_service.create(robotwin_history_fixture_service.test.payload)
    seen = []
    report = core.compare([complete["id"], partial["id"]], case_sink=lambda identifier, index, case: seen.append((identifier,index,case["case_id"])))
    assert report["executions"][0]["case_count"] == report["executions"][0]["counts"]["READY"] == 10000
    assert len({row[2] for row in seen if row[0] == complete["id"]}) == 10000
    assert report["executions"][0]["progress"]["success_rate"] is None


def test_counted_native_rollout_error_is_not_a_normal_task_failure(robotwin_history_fixture_service, bridge):
    composition, core = bridge
    first, second = pair(robotwin_history_fixture_service)
    sid = first["streams"][0]["stream_id"]
    token = robotwin_history_fixture_service.ledger.begin_candidate(sid, run_id="synthetic-rollout-error", key="begin")
    for stage in ("expert_validated", "evaluation_ready", "policy_prepared", "policy_reset", "rollout_started"):
        robotwin_history_fixture_service.ledger.record_stage(token, stage, key=stage, metadata={"plan_success": True, "check_success": True} if stage == "expert_validated" else None)
    robotwin_history_fixture_service.ledger.finish_candidate(token, "rollout_error", key="finish", returned_actions=1)
    report = core.compare([first["id"], second["id"]])["executions"][0]
    assert report["progress"]["completed_cases"] == 1 and report["progress"]["denominator"] == 2
    assert report["task_failures"] == 0 and report["counted_execution_errors"] == 1
    assert report["group_summaries"]["tasks"][0]["counted_execution_errors"] == 1
    assert report["cases"][0]["result"]["native_outcome"] == "rollout_error"
    assert "native_outcome" not in report["cases"][0]["conditions"]["actual"]
    assert composition.robotwin.get(first["id"])["counts"]["READY"] == 1
