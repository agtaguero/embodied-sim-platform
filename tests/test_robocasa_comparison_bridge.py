"""Metadata-only RoboCasa bridge tests; no simulator, GPU or model admission."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, FastAPI
from fastapi.testclient import TestClient

from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.evaluation_comparison import EvaluationComparisonService
from local_platform.evaluation_comparison_reports import ComparisonReportStore
from local_platform.evaluation_comparison_api import mount_evaluation_comparison_api
from local_platform.composed_evaluations.service import ComposedEvaluationService
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.robocasa_execution.ledger import STATE_FIELDS
from test_robocasa_execution_service import service


@pytest.fixture
def bridge(service):
    standard = ProtocolExecutionService(service.manager, service.plans)
    service.test.model.update(manifest_sha256="a" * 64, weights_sha256="b" * 64)
    service.manager.models = SimpleNamespace(model=service.registry.model, list=lambda: [service.test.model])
    return (ComposedEvaluationService(service.manager, service.plans, standard, robocasa=service),
            EvaluationComparisonService(service.store))


def pair(service):
    return (service.create(service.test.payload), service.create({**service.test.payload, "capture": False}))


def attempt(service, sid, outcome, *, owner="synthetic-worker"):
    state = service.ledger.context(sid)
    token = service.ledger.begin(sid, attempt_id=f"try-{state['sequence']}", owner_id=owner, expected_sequence=state["sequence"])
    if outcome == "running":
        return token
    if outcome == "interrupted":
        service.ledger.recover(sid, abandoned_attempt_id=token["attempt_id"], expected_sequence=state["sequence"] + 1,
                               key=token["attempt_id"] + ":recover", reason="synthetic stopped-worker proof")
        return token
    horizon = state["cases"][state["cursor"]]["max_steps"]
    return service.ledger.finish(token, outcome=outcome, steps=horizon if outcome == "task_failure" else 1,
                                 success=outcome == "success", key=token["attempt_id"] + ":finish", metadata={"synthetic_test": True})


def test_exact_robocasa_choice_matches_later_page_without_live_services(service, bridge, monkeypatch):
    _, core = bridge
    first, _ = pair(service)
    attempt(service, first["streams"][0]["stream_id"], "success")
    expected = core.robocasa_choices(offset=1, limit=1)["items"][0]
    before, changes = list(service.store.db.iterdump()), service.store.db.total_changes

    def forbidden(*args, **kwargs):
        pytest.fail("Exact native history must not use current models, runtime or list scans")

    monkeypatch.setattr(service.registry, "model", forbidden)
    for name in ("_probe", "_bundle", "enqueue"):
        monkeypatch.setattr(service, name, forbidden)
    monkeypatch.setattr(core, "robocasa_choices", forbidden)
    app = FastAPI()
    mount_evaluation_comparison_api(app, SimpleNamespace(core=core))
    with TestClient(app) as client:
        response = client.get("/api/protocol-comparison-sources/executions/" + expected["id"])
    assert response.status_code == 200 and response.json() == expected
    assert response.headers["cache-control"] == "no-store"
    assert before == list(service.store.db.iterdump()) and changes == service.store.db.total_changes
    with service.store.db:
        service.store.db.execute("UPDATE robocasa_executions SET document='{}' WHERE id=?", (expected["id"],))
    with pytest.raises(HTTPException) as error:
        core.execution_choice(expected["id"])
    assert error.value.status_code == 409


def test_ordered_prefix_interruption_retry_and_task_horizon_keep_denominators(service, bridge):
    _, core = bridge
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    for outcome in ("cancelled", "error", "budget_exhausted", "interrupted", "success", "task_failure", "running"):
        attempt(service, sid, outcome)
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
def test_stop_outcomes_never_consume_case_or_score(service, bridge, outcome):
    _, core = bridge
    first, second = pair(service)
    attempt(service, first["streams"][0]["stream_id"], outcome)
    item = core.compare([first["id"], second["id"]])["executions"][0]
    assert item["progress"]["completed_cases"] == item["task_failures"] == 0
    assert item["progress"]["denominator"] == 8 and item["counts"]["READY"] == 7
    assert all(case["result"] is None for case in item["cases"])


@pytest.mark.parametrize("mutation", ["token", "outcome", "steps", "cursor", "binding", "plan", "runtime", "model", "case_set", "denominator"])
def test_frozen_reference_or_ledger_inconsistency_rejected_even_with_local_rehash(service, bridge, mutation):
    _, core = bridge
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    attempt(service, sid, "task_failure")
    value = service._load(first["id"])
    with service.store.db:
        if mutation in {"plan", "runtime", "model"}:
            (service.directory / first["id"] / value[mutation + "_reference"]["path"]).write_text("{}")
        elif mutation in {"case_set", "denominator"}:
            if mutation == "denominator":
                value["official_denominator"] -= 1
            else:
                value["streams"][0]["requested_cases"] += 1
            service.store.db.execute("UPDATE robocasa_executions SET document=?,sha256=? WHERE id=?", (json.dumps(value), digest(value), first["id"]))
        elif mutation == "binding":
            service.store.db.execute("UPDATE robocasa_streams SET binding='{}' WHERE id=?", (sid,))
        elif mutation == "cursor":
            row = dict(service.store.db.execute("SELECT * FROM robocasa_streams WHERE id=?", (sid,)).fetchone());row["cursor"] = 2
            service.store.db.execute("UPDATE robocasa_streams SET cursor=?,state_sha256=? WHERE id=?", (2, digest({k: row[k] for k in STATE_FIELDS}), sid))
        else:
            row = service.store.db.execute("SELECT * FROM robocasa_attempts WHERE stream_id=?", (sid,)).fetchone();record=json.loads(row["document"])
            if mutation == "token":
                record["token"]["epoch"] = record["epoch"] = 9
            elif mutation == "outcome":
                record["outcome"] = "error"
            else:
                record["steps"] -= 1
            service.store.db.execute("UPDATE robocasa_attempts SET document=?,sha256=? WHERE stream_id=?", (json.dumps(record),digest(record),sid))
    with pytest.raises(HTTPException) as error:
        core.compare([first["id"], second["id"]])
    assert error.value.status_code == 409


@pytest.mark.parametrize("split", ["pretrain", "target"])
def test_complete_2500_plan_page_export_and_history_ignore_current_runtime(service, bridge, monkeypatch, split):
    _, core = bridge
    protocol = get_protocol(f"robocasa-target50-{split}.v2")
    plan = service.plans.create({"name": "full 2500 metadata fixture", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
    service.test.payload["plan_id"] = plan["id"]
    first, second = pair(service)
    assert first["requested_cases"] == 2500
    monkeypatch.setattr(service.registry, "model", lambda *_args, **_kw: pytest.fail("history queried current model"))
    monkeypatch.setattr(service, "_probe", lambda *_: pytest.fail("history probed native runtime"))
    monkeypatch.setattr("local_platform.robocasa_execution.runner._sources", lambda: {"changed_current_code": True})
    reports = ComparisonReportStore(core, service.manager.directory / "reports")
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


def test_official_task_groups_keep_partial_coverage_failures_and_retry_denominators(service, bridge):
    _, core = bridge
    protocol = get_protocol("robocasa-target50-pretrain.v2")
    task_ids = {}
    for config in protocol["configurations"]:
        task_ids.setdefault(config["groups"]["task_group"], config["id"])
    plan = service.plans.create({"name": "Three task groups, synthetic outcomes", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
        "configuration_ids": list(task_ids.values()), "overrides": {"episodes": 2}}})
    service.test.payload["plan_id"] = plan["id"]
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    for outcome in ("success", "task_failure", "cancelled"):
        attempt(service, sid, outcome)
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
        attempt(service, sid, outcome)
    complete = core.compare([first["id"], second["id"]])["executions"][0]
    groups = {group["id"]: group for group in complete["group_summaries"]["suites"]}
    assert {key: group["progress"]["success_rate"] for key, group in groups.items()} == {
        "atomic_seen": .5, "composite_seen": 0., "composite_unseen": 1.}
    assert all(group["progress"]["coverage"] == 1 and group["progress"]["denominator"] == 2
               for group in groups.values())
    assert complete["progress"]["success_rate"] == .5 and complete["task_failures"] == 3
    assert complete["interrupted_attempts"] == 1
    assert not complete["official_score_available"]


def request(service):
    return {"name": "ordered native composition", "members": [dict(source_kind="robocasa_native_stream",
        plan_id=service.test.plan["id"], model_id=service.test.model["id"], capture=capture,
        native_budget=service.test.budget) for capture in (True, False)]}


def test_composition_partial_prefix_cancel_resume_and_independent_runs(service, bridge):
    composition, core = bridge
    definition = composition.create(request(service), "definition")
    assert definition["status"] == "READY"
    assert composition.options()["source_kinds"] == ["protocol_cases", "robocasa_native_stream"]
    first = composition.create_run(definition["id"], "first")
    second = composition.create_run(definition["id"], "second")
    assert first["members"][0]["execution_id"] != second["members"][0]["execution_id"]
    composition.execute(first["id"])
    ids = [m["execution_id"] for m in first["members"]]
    sid = service.get(ids[0])["streams"][0]["stream_id"]
    attempt(service, sid, "success")
    composition.cancel(first["id"])
    snapshot = core.compare(ids)
    assert snapshot["executions"][0]["progress"]["completed_cases"] == 1
    assert composition.get_run(first["id"])["can_resume"]
    composition.resume(first["id"])
    assert service.manager.queue.qsize() == 8
    attempt(service, sid, "task_failure")
    assert core.compare(ids)["executions"][0]["progress"]["completed_cases"] == 2
    assert composition.get_run(first["id"])["aggregate_score"] is None
    assert service.ledger.context(sid)["cursor"] == 2


def test_dispatch_replay_preserves_committed_streams_after_crash(service, bridge, monkeypatch):
    composition, _ = bridge
    definition = composition.create(request(service));run = composition.create_run(definition["id"])
    original = service.enqueue;calls=[]
    def interrupt(*args, **kwargs):
        result = original(*args, **kwargs);calls.append(args[1])
        if len(calls) == 1:
            raise OSError("synthetic crash after durable enqueue")
        return result
    monkeypatch.setattr(service, "enqueue", interrupt)
    with pytest.raises(HTTPException, match="分发中断"):
        composition.execute(run["id"])
    assert service.manager.queue.qsize() == 1
    replay = ComposedEvaluationService(service.manager, service.plans, composition.executions, robocasa=service)
    assert replay.execute(run["id"])["operation"]["complete"]
    assert len(calls) == len(set(calls)) == service.manager.queue.qsize() == 4
    replay.execute(run["id"])
    assert service.manager.queue.qsize() == 4


def test_budgets_are_native_and_profile_does_not_route_to_generic(service, bridge):
    composition, _ = bridge
    bad = request(service);bad["members"][0]["native_budget"] = {"candidate_budget": 10}
    with pytest.raises(ValueError):composition.preview(bad)
    for field in ("execution_profile", "io_profile_id"):
        service.test.model.pop("execution_profile",None);service.test.model[field] = "robocasa-pandaomron-pi05.v1"
        disabled = ComposedEvaluationService(service.manager, service.plans, composition.executions)
        assert not disabled.options()["models"]
        plain = {"name": "wrong route", "members": [{"plan_id": service.test.plan["id"], "model_id": service.test.model["id"], "capture": capture} for capture in (True,False)]}
        assert all(m["status"] == "BLOCKED" for m in composition.preview(plain)["members"])
        service.test.model.pop(field,None)


def test_complete_selected_prefix_still_never_claims_official_or_same_conditions(service, bridge):
    _, core = bridge
    first, second = pair(service)
    for stream in first["streams"]:
        for index in range(stream["requested_cases"]):
            attempt(service, stream["stream_id"], "success" if index % 2 else "task_failure")
    value = core.compare([first["id"], second["id"]])["executions"][0]
    assert value["results_complete"] and value["progress"]["success_rate"] == .5
    assert value["native_reference_denominator"] == 200 and value["denominators"]["reference_selected_cases"] == 100
    assert not value["conditions_complete"] and not value["official_score_available"]
    assert {g["progress"]["denominator"] for g in value["group_summaries"]["tasks"]} == {4}


def test_partial_dispatch_retains_unavailable_member_and_later_resume(service, bridge, monkeypatch):
    composition, _ = bridge
    definition = composition.create(request(service));run = composition.create_run(definition["id"])
    original = service._verify
    blocked = run["members"][1]["execution_id"]
    def verify(value, **kwargs):
        if value["id"] == blocked:
            raise HTTPException(409, "synthetic temporarily unavailable")
        return original(value, **kwargs)
    monkeypatch.setattr(service, "_verify", verify)
    with pytest.raises(HTTPException, match="阻塞"):
        composition.execute(run["id"])
    partial = composition.execute(run["id"], allow_partial=True)
    assert service.manager.queue.qsize() == 2 and partial["members"][1]["source"]["denominators"]["effective_case_denominator"] == 8
    monkeypatch.setattr(service, "_verify", original)
    composition.resume(run["id"])
    assert service.manager.queue.qsize() == 4


def test_routing_guard_checks_profile_before_generic_preview(service, bridge, monkeypatch):
    composition, _ = bridge
    monkeypatch.setattr(composition.executions, "preview", lambda *_: pytest.fail("native model entered generic execution"))
    data = request(service)
    data["members"] = [{k:v for k,v in item.items() if k not in {"source_kind", "native_budget"}} for item in data["members"]]
    assert all(member["status"] == "BLOCKED" for member in composition.preview(data)["members"])


def test_attempt_run_link_survives_deleted_outer_run_without_losing_result(service, bridge):
    _, core = bridge
    first, second = pair(service)
    sid = first["streams"][0]["stream_id"]
    service.enqueue(first["id"], sid, service.test.budget)
    owner = service._latest(sid)["run_id"]
    attempt(service, sid, "success", owner=owner)
    case = next(c for c in core.compare([first["id"], second["id"]])["executions"][0]["cases"] if c["result"])
    assert case["run_record_available"] and not case["run_deleted"]
    service.store.update(owner, status="succeeded")
    service.store.delete(owner)
    case = next(c for c in core.compare([first["id"], second["id"]])["executions"][0]["cases"] if c["result"])
    assert case["run_deleted"] and not case["run_record_available"]
    assert case["attempts"][0]["run_deleted"] and case["result"]["success"] is True
