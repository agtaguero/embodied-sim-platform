"""Synthetic native streams exercise reporting/orchestration, not model quality."""
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import json

import pytest
from fastapi import HTTPException

from local_platform.evaluation_comparison import EvaluationComparisonService
from local_platform.evaluation_comparison_reports import ComparisonReportStore
from local_platform.composed_evaluations.service import ComposedEvaluationService
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.evaluation_protocols import get_protocol
from test_robotwin_execution_service import service, created, finish_candidate


@pytest.fixture
def bridge(service):
    manager = service.manager
    standard = ProtocolExecutionService(manager, service.plans)
    service.test.model.update(algorithm="pi05-libero", manifest_sha256="a" * 64, weights_sha256="b" * 64)
    manager.models = SimpleNamespace(model=service.registry.model, list=lambda: [service.test.model])
    composition = ComposedEvaluationService(manager, service.plans, standard, service)
    return composition, EvaluationComparisonService(service.store)


def pair(service):
    first = service.create(service.test.payload)
    second = service.create({**service.test.payload, "capture": False})
    return first, second


def test_exact_native_choice_matches_later_page_without_live_services(service, bridge, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.evaluation_comparison_api import mount_evaluation_comparison_api
    _, core = bridge
    first, _ = pair(service)
    finish_candidate(service, first, first["streams"][0]["stream_id"], success=True)
    expected = core.native_choices(offset=1, limit=1)["items"][0]
    before, changes = list(service.store.db.iterdump()), service.store.db.total_changes

    def forbidden(*args, **kwargs):
        pytest.fail("Exact native history must not use current models, runtime or list scans")

    monkeypatch.setattr(service.registry, "model", forbidden)
    monkeypatch.setattr(service, "_probe", forbidden)
    monkeypatch.setattr(service, "enqueue", forbidden)
    monkeypatch.setattr(core, "native_choices", forbidden)
    app = FastAPI()
    mount_evaluation_comparison_api(app, SimpleNamespace(core=core))
    with TestClient(app) as client:
        response = client.get("/api/protocol-comparison-sources/executions/" + expected["id"])
    assert response.status_code == 200 and response.json() == expected
    assert response.headers["cache-control"] == "no-store"
    assert before == list(service.store.db.iterdump()) and changes == service.store.db.total_changes
    with service.store.db:
        service.store.db.execute("UPDATE robotwin_executions SET document='{}' WHERE id=?", (expected["id"],))
    with pytest.raises(HTTPException) as error:
        core.execution_choice(expected["id"])
    assert error.value.status_code == 409


def test_native_comparison_keeps_rejections_retries_and_unexecuted_slots(service, bridge):
    _, core = bridge
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    token = service.ledger.begin_candidate(sid, run_id="rejected", key="begin-reject")
    service.ledger.finish_candidate(token, "expert_invalid", key="reject")
    token = service.ledger.begin_candidate(sid, run_id="interrupted", key="begin-interrupt")
    service.ledger.interrupt(sid, key="interrupt", reason="cancelled")
    service.ledger.resume(sid, key="resume")
    token = service.ledger.begin_candidate(sid, run_id="retry", key="begin-retry")
    for stage in ("expert_validated", "evaluation_ready", "policy_prepared", "policy_reset", "rollout_started"):
        service.ledger.record_stage(token, stage, key=stage, metadata={"plan_success": True, "check_success": True} if stage == "expert_validated" else None)
    service.ledger.finish_candidate(token, "task_result", key="counted", returned_actions=1, success=True)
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
def test_native_comparison_rejects_corrupt_frozen_or_counted_evidence(service, bridge, mutation):
    _, core = bridge
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    finish_candidate(service, first, sid)
    value = service._load(first["id"])
    if mutation in {"plan", "runtime"}:
        ref = value["plan_reference"] if mutation == "plan" else value["streams"][0]["runtime_reference"]
        Path(ref["path"]).write_text("{}")
    else:
        with service.store.db:
            sql = {"slot": "UPDATE robotwin_admission_slots SET success=1 WHERE stream_id=?",
                   "event": "UPDATE robotwin_admission_events SET document='{}' WHERE stream_id=? AND kind='candidate_finished'",
                   "binding": "UPDATE robotwin_admission_streams SET binding='{}' WHERE id=?"}[mutation]
            service.store.db.execute(sql, (sid,))
    with pytest.raises(HTTPException) as error:
        core.compare([first["id"], second["id"]])
    assert error.value.status_code == 409


def test_native_snapshot_export_paginated_history_survives_model_unavailable(service, bridge, monkeypatch):
    _, core = bridge
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    finish_candidate(service, first, sid, success=False)
    monkeypatch.setattr(service.registry, "model", lambda *_: pytest.fail("historical report queried registry"))
    reports = ComparisonReportStore(core, service.manager.directory / "reports")
    report = reports.create([first["id"], second["id"]])
    page = reports.cases(report["id"], first["id"], offset=1, limit=1)
    assert page["total"] == 2 and page["items"][0]["status"] == "READY"
    stream, _ = reports.open_export(report["id"])
    with stream:
        exported = json.load(stream)
    assert exported["executions"][0]["source_kind"] == "robotwin_native"
    assert core.native_choices()["total"] == 2


def native_request(service, two_streams=False):
    plan_id = service.test.plan["id"]
    if two_streams:
        protocol = get_protocol("robotwin-easy-hard.v2")
        record = service.plans.create({"name": "two streams", "selection": {"protocol_id": protocol["id"],
            "configuration_ids": ["stack_blocks_two:easy", "stack_blocks_two:hard"], "expected_sha256": protocol["sha256"],
            "overrides": {"episodes": 2}}})
        plan_id = record["id"]
    return {"name": "native composition", "members": [dict(source_kind="robotwin_native", plan_id=plan_id,
        model_id=service.test.model["id"], capture=capture, native_budget=service.test.budget) for capture in (True, False)]}







from test_evaluation_comparison import saved
from fastapi import FastAPI
from fastapi.testclient import TestClient
from local_platform.evaluation_comparison_api import mount_evaluation_comparison_api


def test_mixed_sources_share_existing_snapshot_api_and_keep_separate_dimensions(service, bridge, saved):
    _, core = bridge
    first = service.create(service.test.payload)
    standard = saved.create("libero-comparison")
    report = core.compare([first["id"], standard["id"]])
    assert {item["source_kind"] for item in report["executions"]} == {"robotwin_native", "protocol_cases"}
    assert any(item["field"] == "source_kind" for item in report["differences"])
    assert not report["score_comparison_available"]
    reports = ComparisonReportStore(core, service.manager.directory / "api-reports")
    app = FastAPI()
    mount_evaluation_comparison_api(app, reports)
    with TestClient(app) as client:
        choices = client.get("/api/protocol-comparison-sources/robotwin-native", params={"plan_id": service.test.plan["id"]})
        assert choices.status_code == 200 and choices.json()["total"] == 1
        assert client.get("/api/protocol-comparison-sources/robotwin-native?plan_id=missing").json()["total"] == 0
        result = client.post("/api/protocol-comparisons", json={"execution_ids": [first["id"], standard["id"]]})
        assert result.status_code == 200, result.text
        native = result.json()["executions"][0]
        assert native["case_count"] == native["progress"]["denominator"] == 2
        assert client.get(result.json()["download_url"]).status_code == 200


@pytest.mark.parametrize("field", ["execution_profile", "io_profile_id"])
def test_unconnected_robocasa_profile_cannot_fall_through_generic_composition(service, bridge, field):
    composition, _ = bridge
    service.test.model[field] = "robocasa-pandaomron-pi05.v1"
    assert composition.options()["models"] == []
    payload = native_request(service)
    for member in payload["members"]:
        member.pop("source_kind")
        member.pop("native_budget")
    preview = composition.preview(payload)
    assert all(member["status"] == "BLOCKED" and member["runnable_cases"] == 0 for member in preview["members"])
    assert all("RoboCasa" in member["reasons"][0] for member in preview["members"])


def test_complete_native_catalog_keeps_all_ten_thousand_requested_slots(service, bridge):
    _, core = bridge
    protocol = get_protocol("robotwin-easy-hard.v2")
    plan = service.plans.create({"name": "full native catalog", "selection": {"protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
    complete = service.create({**service.test.payload, "plan_id": plan["id"]})
    partial = service.create(service.test.payload)
    seen = []
    report = core.compare([complete["id"], partial["id"]], case_sink=lambda identifier, index, case: seen.append((identifier,index,case["case_id"])))
    assert report["executions"][0]["case_count"] == report["executions"][0]["counts"]["READY"] == 10000
    assert len({row[2] for row in seen if row[0] == complete["id"]}) == 10000
    assert report["executions"][0]["progress"]["success_rate"] is None




def test_counted_native_rollout_error_is_not_a_normal_task_failure(service, bridge):
    composition, core = bridge
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    token = service.ledger.begin_candidate(sid, run_id="synthetic-rollout-error", key="begin")
    for stage in ("expert_validated", "evaluation_ready", "policy_prepared", "policy_reset", "rollout_started"):
        service.ledger.record_stage(token, stage, key=stage, metadata={"plan_success": True, "check_success": True} if stage == "expert_validated" else None)
    service.ledger.finish_candidate(token, "rollout_error", key="finish", returned_actions=1)
    report = core.compare([first["id"], second["id"]])["executions"][0]
    assert report["progress"]["completed_cases"] == 1 and report["progress"]["denominator"] == 2
    assert report["task_failures"] == 0 and report["counted_execution_errors"] == 1
    assert report["group_summaries"]["tasks"][0]["counted_execution_errors"] == 1
    assert report["cases"][0]["result"]["native_outcome"] == "rollout_error"
    assert "native_outcome" not in report["cases"][0]["conditions"]["actual"]
    assert composition.robotwin.get(first["id"])["counts"]["READY"] == 1


def test_retired_native_composition_cannot_be_created_or_replayed(service, bridge, monkeypatch):
    from pydantic import ValidationError
    composition, _ = bridge
    request = native_request(service)
    assert "robotwin_native" not in composition.options()["source_kinds"]
    with pytest.raises(ValidationError):
        composition.create(request)
    definition = {"id": "old-composition", "members": [{"selection": row} for row in request["members"]]}
    monkeypatch.setattr(composition, "get", lambda _: definition)
    with pytest.raises(HTTPException) as caught:
        composition.create_run(definition["id"])
    assert caught.value.status_code == 410
    with pytest.raises(HTTPException) as caught:
        composition._finish_creation("old-run", definition)
    assert caught.value.status_code == 410
    monkeypatch.setattr(composition, "_load", lambda *args, **kwargs: {"plan_id": definition["id"]})
    for operation in (composition.execute, composition.resume):
        with pytest.raises(HTTPException) as caught:
            operation("old-run", allow_partial=True)
        assert caught.value.status_code == 410
    assert service.manager.queue.empty()
