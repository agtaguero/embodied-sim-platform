"""Real local services with fabricated native evidence, never model-quality proof."""
from copy import deepcopy
import json
import hashlib
import sys
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.composed_evaluations import ComposedEvaluationService, mount_composed_evaluations_api
from local_platform.evaluation_protocols import get_protocol
from local_platform.protocol_plans import ProtocolPlanService
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.protocol_execution.bindings import SUPPORTED_PROTOCOL
from local_platform.server import Manager


@pytest.fixture
def setup(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.compute_lock.start()
    plans = ProtocolPlanService(tmp_path)
    executions = ProtocolExecutionService(manager, plans)
    manager.protocol_execution = executions
    for identifier in ("version-one", "version-two"):
        manager.models._save("models", {"id": identifier, "name": "Fabricated " + identifier,
            "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY",
            "manifest_sha256": hashlib.sha256((identifier + "-manifest").encode()).hexdigest(),
            "weights_sha256": hashlib.sha256((identifier + "-weights").encode()).hexdigest()})
    def binding(identifier, *_):
        model = manager.models.model(identifier)
        return {"model_id": identifier, "model_manifest_sha256": model["manifest_sha256"],
            "weights_sha256": model["weights_sha256"], "runtime": {"python": sys.executable},
            "protocol": {}, "protocol_sha256": "fixture"}
    monkeypatch.setattr(manager.models, "evaluation_binding", binding)
    runtime = {"python": sys.executable, "python_version": "fixture", "versions": {},
               "source_path": str(tmp_path), "runtime_identity": {"fixture_only": True}, "task_availability": {}}
    monkeypatch.setattr(executions.bindings, "runtime", lambda: deepcopy(runtime))
    monkeypatch.setattr(executions.bindings, "source_reasons", lambda *_: [])
    monkeypatch.setattr(executions.bindings, "configuration_reasons", lambda *_: [])
    protocol = get_protocol(SUPPORTED_PROTOCOL)
    source = plans.create({"name": "two fixed states", "selection": {"protocol_id": protocol["id"],
        "expected_sha256": protocol["sha256"], "configuration_ids": [protocol["configurations"][0]["id"]],
        "overrides": {"initial_state_indices": [7, 19], "max_steps": 2, "eval_seeds": [81]}}})
    service = ComposedEvaluationService(manager, plans, executions)
    request = {"name": "compare model versions", "members": [{"plan_id": source["id"], "model_id": identifier,
        "capture": False} for identifier in ("version-one", "version-two")]}
    app = FastAPI()
    mount_composed_evaluations_api(app, service)
    with TestClient(app) as client:
        yield service, manager, plans, executions, request, client
    manager.compute_lock.close()
    manager.store.db.close()
    manager.models.db.close()


def freeze(setup, key="create"):
    service, _, _, _, request, _ = setup
    plan = service.create(request, "plan")
    return plan, service.create_run(plan["id"], key)


def finish(manager, executions, execution_id, *, status="succeeded"):
    for case in executions.cases(execution_id)["items"]:
        manager.store.update(case["run_id"], status=status, finished_at="fixture-end", result={
            "execution_status": "completed", "episodes": [{"outcome": "TASK_FAILURE", "success": False}]})


@pytest.mark.parametrize("capture", [False, True])
def test_legacy_boolean_capture_definition_creates_and_dispatches_without_rewriting(setup, capture):
    from local_platform.evaluation_protocols import digest
    from local_platform.protocol_plans.service import encoded
    service, manager, _, executions, request, _ = setup
    for selection in request["members"]:
        selection["capture"] = capture
    plan = service.create(request)
    old = service.get(plan["id"])
    old.pop("archived")
    for member in old["members"]:
        member["selection"].pop("capture_mode")
    raw = encoded(old)
    with service.connection(write=True) as db:
        db.execute("UPDATE plans SET document=?,sha256=? WHERE id=?", (raw, digest(old), plan["id"]))
    run = service.create_run(plan["id"], "legacy-run")
    assert run["creation_complete"] and run["status"] == "READY"
    assert all(member["create_status"] == "created" for member in run["members"])
    assert service.create_run(plan["id"], "legacy-run")["id"] == run["id"]
    service.execute(run["id"])
    assert manager.queue.qsize() == 4
    for member in run["members"]:
        frozen, _ = executions._load(member["execution_id"])
        assert frozen["capture_mode"] == ("preview" if capture else "none")
        assert all(case["status"] == "queued" for case in executions.cases(member["execution_id"])["items"])
    with service.connection() as db:
        assert db.execute("SELECT document FROM plans WHERE id=?", (plan["id"],)).fetchone()[0] == raw


def test_retry_legacy_creation_reuses_children_created_before_capture_compatibility_fix(setup, monkeypatch):
    from local_platform.evaluation_protocols import digest
    from local_platform.protocol_plans.service import encoded
    service, _, _, executions, request, _ = setup
    plan = service.create(request)
    old = service.get(plan["id"])
    old.pop("archived")
    for member in old["members"]:
        member["selection"].pop("capture_mode")
    with service.connection(write=True) as db:
        db.execute("UPDATE plans SET document=?,sha256=? WHERE id=?", (encoded(old), digest(old), plan["id"]))
    verify = service._verify_child
    def previous_strict_comparison(member):
        frozen, _ = executions._load(member["execution_id"])
        if frozen["request"] != {**member["selection"], "plan_id": member["copied_plan_id"]}:
            raise HTTPException(409, "previous raw request comparison")
    monkeypatch.setattr(service, "_verify_child", previous_strict_comparison)
    failed = service.create_run(plan["id"], "retry-old-creation")
    assert not failed["creation_complete"]
    children = [member["execution_id"] for member in failed["members"]]
    assert all(children)
    monkeypatch.setattr(service, "_verify_child", verify)
    recovered = service.create_run(plan["id"], "retry-old-creation")
    assert recovered["id"] == failed["id"] and recovered["creation_complete"]
    assert [member["execution_id"] for member in recovered["members"]] == children
    assert executions.list()["total"] == len(children)


@pytest.mark.parametrize("operation", ["create", "copy"])
@pytest.mark.parametrize("capture", [False, True])
def test_pre_capture_mode_definition_idempotency_keys_remain_valid(setup, operation, capture):
    from local_platform.composed_evaluations.models import Create, Copy
    from local_platform.evaluation_protocols import digest
    service, _, _, _, request, _ = setup
    for selection in request["members"]:
        selection["capture"] = capture
    source = service.create(request)
    scope = "plan:create" if operation == "create" else "plan:copy:" + source["id"]
    call = service.create if operation == "create" else lambda body, key: service.copy(source["id"], body, key)
    value = call(request, "before-capture-mode")
    old_request = (Create if operation == "create" else Copy).model_validate(request).model_dump()
    for member in old_request["members"]:
        member.pop("capture_mode")
    old_sha = digest(old_request)
    with service.connection(write=True) as db:
        db.execute("UPDATE keys SET request_sha256=? WHERE scope=? AND key=?", (old_sha, scope, "before-capture-mode"))
    assert call(request, "before-capture-mode")["id"] == value["id"]
    changed = deepcopy(request)
    changed["members"][0].update(capture=True, capture_mode="video")
    with pytest.raises(HTTPException, match="幂等"):
        call(changed, "before-capture-mode")
    with service.connection() as db:
        assert db.execute("SELECT request_sha256 FROM keys WHERE scope=? AND key=?", (scope, "before-capture-mode")).fetchone()[0] == old_sha


@pytest.mark.parametrize("change", [{"model_id": "different-model"}, {"reference_seed": 123},
    {"capture": True, "capture_mode": "video"}, {"capture": False, "capture_mode": "preview"}, {"unknown": True}])
def test_normalized_child_request_still_rejects_changed_or_invalid_conditions(setup, change):
    service, _, _, _, _, _ = setup
    _, run = freeze(setup)
    member = deepcopy(run["members"][0])
    member["selection"].update(change)
    with pytest.raises(HTTPException, match="子执行与组合"):
        service._verify_child(member)


def test_plan_freezes_models_and_sources_run_reuse_is_independent(setup):
    service, manager, plans, executions, request, _ = setup
    plan, first = freeze(setup)
    second = service.create_run(plan["id"], "second")
    assert first["id"] != second["id"]
    assert first["members"][0]["copied_plan_id"] == first["members"][1]["copied_plan_id"]
    assert first["members"][0]["execution_id"] != second["members"][0]["execution_id"]
    assert first["members"][0]["copied_plan_id"] != request["members"][0]["plan_id"]
    assert service.create_run(plan["id"], "create")["id"] == first["id"]
    assert service.create(request, "plan")["id"] == plan["id"]
    with pytest.raises(HTTPException, match="幂等"):
        service.create({**request, "name": "changed"}, "plan")
    service.execute(first["id"])
    assert manager.queue.qsize() == 4
    service.execute(first["id"])
    assert manager.queue.qsize() == 4
    service.execute(second["id"])
    assert manager.queue.qsize() == 8
    for member in first["members"]:
        assert member["source"]["denominators"]["effective_case_denominator"] == 2
        fixed, _ = executions._load(member["execution_id"])
        assert fixed["plan"] == plans.get(request["members"][0]["plan_id"], full=True)["plan"]
    assert first["aggregate_score"] is None and not first["official_score_available"]


def test_blocked_protocol_retained_partial_execution_requires_explicit_opt_in(setup):
    service, manager, plans, executions, request, _ = setup
    protocol = get_protocol("robotwin-easy-hard.v2")
    source = plans.create({"name": "blocked benchmark", "selection": {"protocol_id": protocol["id"],
        "expected_sha256": protocol["sha256"], "configuration_ids": [protocol["configurations"][0]["id"]]}})
    request["members"].append({**request["members"][1], "plan_id": source["id"]})
    plan, run = freeze(setup)
    assert plan["status"] == run["status"] == "BLOCKED"
    assert len(run["members"]) == 3 and run["members"][2]["execution_id"]
    with pytest.raises(HTTPException, match="allow_partial"):
        service.execute(run["id"])
    assert manager.queue.qsize() == 0
    service.execute(run["id"], allow_partial=True)
    assert manager.queue.qsize() == 4
    finish(manager, executions, run["members"][0]["execution_id"])
    finish(manager, executions, run["members"][1]["execution_id"])
    result = service.get_run(run["id"])
    assert result["status"] == "BLOCKED" and not result["results_complete"]
    assert result["members"][0]["execution"]["progress"]["success_rate"] == 0
    assert result["members"][2]["source"]["denominators"]["effective_case_denominator"] == source["plan"]["effective_case_denominator"]
    assert result["aggregate_score"] is None
    assert result["creation_complete"] and not result["can_resume"]
    assert not service.cancel(run["id"])["can_resume"]


def test_model_drift_requires_explicit_reselection_copy(setup):
    service, manager, _, _, request, _ = setup
    plan, run = freeze(setup)
    model = manager.models.model("version-two")
    model["manifest_sha256"] = "d" * 64
    manager.models._save("models", model)
    with pytest.raises(HTTPException, match="阻塞"):
        service.execute(run["id"])
    assert not manager.store.list()
    changed_run = service.create_run(plan["id"], "drift")
    assert changed_run["members"][1]["execution_id"] is None
    assert changed_run["members"][1]["error"] and not changed_run["creation_complete"]
    copied = service.copy(plan["id"], {"name": "same frozen versions"})
    assert copied["copy_mode"] == "preserve_frozen_versions"
    assert copied["members"][1]["model"] == plan["members"][1]["model"]
    refreshed = service.copy(plan["id"], {"name": "explicit new versions", "members": request["members"]})
    assert refreshed["copy_mode"] == "reselect_versions"
    assert service.create_run(refreshed["id"])["status"] == "READY"


def test_cross_store_copy_and_create_crash_replays_exactly_once(setup, monkeypatch):
    service, _, plans, executions, request, _ = setup
    plan = service.create(request)
    original = executions.create
    calls = []
    def crash_after_commit(*args, **kwargs):
        child = original(*args, **kwargs)
        calls.append(child["id"])
        if len(calls) == 1:
            raise KeyboardInterrupt("fabricated process death after child DB commit")
        return child
    monkeypatch.setattr(executions, "create", crash_after_commit)
    with pytest.raises(KeyboardInterrupt):
        service.create_run(plan["id"], "recover")
    partial = service.list_runs()["items"][0]
    assert not partial["creation_complete"] and len(partial["members"]) == 2
    restarted = ComposedEvaluationService(service.manager, plans, executions)
    completed = restarted.create_run(plan["id"], "recover")
    assert completed["members"][0]["execution_id"] == calls[0] == calls[1]
    assert completed["creation_complete"] and executions.list()["total"] == 2
    assert plans.list()["total"] == 2


def test_member_error_does_not_lose_successful_member_on_replay(setup, monkeypatch):
    service, _, _, executions, request, _ = setup
    plan = service.create(request)
    original = executions.create
    def fail_second(request, key):
        if request["model_id"] == "version-two":
            raise HTTPException(503, "fabricated temporary DB boundary failure")
        return original(request, key)
    monkeypatch.setattr(executions, "create", fail_second)
    partial = service.create_run(plan["id"], "recover")
    first_id = partial["members"][0]["execution_id"]
    assert first_id and partial["members"][1]["error"]
    monkeypatch.setattr(executions, "create", original)
    completed = service.create_run(plan["id"], "recover")
    assert completed["members"][0]["execution_id"] == first_id
    assert completed["creation_complete"] and len(completed["members"]) == 2


def test_dispatch_crash_recovers_without_duplicate_attempts(setup, monkeypatch):
    service, manager, _, executions, _, _ = setup
    _, run = freeze(setup)
    original = executions.execute
    calls = []
    def after_enqueue(identifier, **kwargs):
        result = original(identifier, **kwargs)
        calls.append(identifier)
        if len(calls) == 1:
            raise KeyboardInterrupt("fabricated death after enqueue")
        return result
    monkeypatch.setattr(executions, "execute", after_enqueue)
    with pytest.raises(KeyboardInterrupt):
        service.execute(run["id"])
    interrupted = service.get_run(run["id"])
    assert interrupted["status"] == "dispatching" and interrupted["members"][0]["dispatch"]["complete"] is False
    service.resume(run["id"])
    assert calls == [member["execution_id"] for member in run["members"]]
    assert manager.queue.qsize() == 4
    assert all(len(case["attempts"]) == 1 for member in run["members"] for case in executions.cases(member["execution_id"])["items"])


def test_resume_crash_never_retries_already_completed_task_failure(setup, monkeypatch):
    service, manager, _, executions, _, _ = setup
    _, run = freeze(setup)
    service.execute(run["id"])
    finish(manager, executions, run["members"][0]["execution_id"])
    second_id = run["members"][1]["execution_id"]
    finish(manager, executions, second_id, status="failed")
    original = executions.resume
    def crash_after_retry(identifier, **kwargs):
        original(identifier, **kwargs)
        finish(manager, executions, identifier, status="failed")
        raise KeyboardInterrupt("retry completed before parent acknowledgement")
    monkeypatch.setattr(executions, "resume", crash_after_retry)
    with pytest.raises(KeyboardInterrupt):
        service.resume(run["id"])
    monkeypatch.setattr(executions, "resume", original)
    service.resume(run["id"])
    assert all(len(case["attempts"]) == 1 for case in executions.cases(run["members"][0]["execution_id"])["items"])
    assert all(len(case["attempts"]) == 2 for case in executions.cases(second_id)["items"])
    assert service.get_run(run["id"])["members"][0]["execution"]["progress"]["success_rate"] == 0


def test_cancel_resume_preserves_completed_results(setup):
    service, manager, _, executions, _, _ = setup
    _, run = freeze(setup)
    service.execute(run["id"])
    first = run["members"][0]["execution_id"]
    finish(manager, executions, first)
    cancelled = service.cancel(run["id"])
    assert cancelled["status"] == "cancelled" and cancelled["can_resume"]
    assert service.execute(run["id"])["status"] == "cancelled"
    service.resume(run["id"])
    assert all(len(case["attempts"]) == 1 for case in executions.cases(first)["items"])
    second = run["members"][1]["execution_id"]
    assert all(len(case["attempts"]) == 2 for case in executions.cases(second)["items"])
    finish(manager, executions, second)
    result = service.get_run(run["id"])
    assert result["results_complete"] and result["status"] == "succeeded" and result["aggregate_score"] is None


def test_history_export_no_live_runtime_probe_and_archive_semantics(setup, monkeypatch):
    service, manager, plans, executions, request, client = setup
    plan, run = freeze(setup)
    def forbidden(*_):
        raise AssertionError("History must not inspect runtime/model")
    monkeypatch.setattr(executions.bindings, "runtime", forbidden)
    monkeypatch.setattr(manager.models, "model", forbidden)
    assert service.get(plan["id"])["members"] == plan["members"]
    assert service.get_run(run["id"])["id"] == run["id"]
    assert service.list()["total"] == service.list_runs()["total"] == 1
    exported = client.get(f"/api/composed-evaluations/plans/{plan['id']}/export")
    assert exported.status_code == 200 and "attachment" in exported.headers["content-disposition"]
    source = exported.json()["frozen_source_plans"]
    assert len(source) == 1 and len(source[0]["plan"]["cases"]) == 2
    assert source[0]["plan"] == plans.get(request["members"][0]["plan_id"], full=True)["plan"]
    service.archive(plan["id"])
    assert service.list(archived=False)["total"] == 0
    with pytest.raises(HTTPException, match="归档"):
        service.create_run(plan["id"])
    assert service.create_run(plan["id"], "create")["id"] == run["id"]
    assert not service.copy(plan["id"], {"name": "restored"})["archived"]


def test_api_limits_idempotency_and_corruption(setup):
    service, _, _, _, request, client = setup
    prefix = "/api/composed-evaluations"
    for members in ([], request["members"][:1], request["members"] * 17, [request["members"][0]] * 2):
        assert client.post(prefix + "/plans", json={**request, "members": members}).status_code == 422
    assert client.post(prefix + "/preview", json={**request, "score": 100}).status_code == 422
    assert client.post(prefix + "/plans", content=b"x" * (256 * 1024 + 1)).status_code == 413
    assert client.get(prefix + "/plans?limit=101").status_code == 422
    assert client.get(prefix + "/options").json()["models"][0]["identity_sha256"]
    created = client.post(prefix + "/plans", json=request, headers={"Idempotency-Key": "http"})
    assert created.status_code == 201
    identifier = created.json()["id"]
    assert client.post(prefix + f"/plans/{identifier}/runs", headers={"Idempotency-Key": "http-run"}).status_code == 201
    with service.connection(write=True) as db:
        db.execute("UPDATE plans SET document='{}' WHERE id=?", (identifier,))
    assert client.get(prefix + f"/plans/{identifier}").status_code == 409


def test_local_mutation_lock_serializes_cancel_after_dispatch(setup, monkeypatch):
    service, _, _, executions, _, _ = setup
    _, run = freeze(setup)
    entered, release = threading.Event(), threading.Event()
    original = executions.execute
    def paused(identifier, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(identifier, **kwargs)
    monkeypatch.setattr(executions, "execute", paused)
    errors = []
    def dispatch():
        try:
            service.execute(run["id"])
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=dispatch)
    thread.start()
    assert entered.wait(5)
    other = ComposedEvaluationService(service.manager, service.plans, executions)
    cancelled = []
    cancel_thread = threading.Thread(target=lambda: cancelled.append(other.cancel(run["id"])))
    cancel_thread.start()
    release.set()
    thread.join(10)
    cancel_thread.join(10)
    assert not thread.is_alive() and not cancel_thread.is_alive() and not errors
    assert cancelled[0]["status"] == "cancelled"
    assert all(member["execution"]["counts"]["cancelled"] == 2 for member in other.get_run(run["id"])["members"])


@pytest.mark.parametrize("operation", ["create", "copy"])
def test_slow_definition_preview_does_not_block_cancelling_existing_run(setup, monkeypatch, operation):
    service, _, _, executions, request, _ = setup
    plan, run = freeze(setup)
    entered, release, stopped = threading.Event(), threading.Event(), threading.Event()
    original = service._build
    outcomes, errors = [], []

    def slow_build(body):
        entered.set()
        assert release.wait(10)
        return original(body)

    def create():
        try:
            outcomes.append(service.create(request, "slow-plan") if operation == "create"
                            else service.copy(plan["id"], request, "slow-copy"))
        except BaseException as exc:
            errors.append(exc)

    other = ComposedEvaluationService(service.manager, service.plans, executions)

    def cancel():
        try:
            other.cancel(run["id"])
        except BaseException as exc:
            errors.append(exc)
        finally:
            stopped.set()

    monkeypatch.setattr(service, "_build", slow_build)
    creating = threading.Thread(target=create)
    creating.start()
    cancelling = None
    try:
        assert entered.wait(5)
        cancelling = threading.Thread(target=cancel)
        cancelling.start()
        assert stopped.wait(3), "Slow preview retained the cross-process mutation lock"
    finally:
        release.set()
        creating.join(10)
        if cancelling:
            cancelling.join(10)
    assert not errors and len(outcomes) == 1
    assert other.get_run(run["id"])["status"] == "cancelled"


def test_concurrent_create_rechecks_key_after_preview(setup, monkeypatch):
    service, _, _, executions, request, _ = setup
    original = service._build
    other = ComposedEvaluationService(service.manager, service.plans, executions)
    inserted = []

    def concurrent_build(body):
        inserted.append(other.create(request, "shared-key"))
        return original(body)

    monkeypatch.setattr(service, "_build", concurrent_build)
    result = service.create(request, "shared-key")
    assert result["id"] == inserted[0]["id"] and service.list()["total"] == 1


def test_resume_completes_creation_without_original_idempotency_key(setup, monkeypatch):
    service, manager, _, executions, request, _ = setup
    plan = service.create(request)
    original = executions.create
    def unavailable(request, key):
        if request["model_id"] == "version-two":
            raise HTTPException(503, "temporary fixture failure")
        return original(request, key)
    monkeypatch.setattr(executions, "create", unavailable)
    run = service.create_run(plan["id"])
    assert run["can_resume"] and not run["creation_complete"]
    monkeypatch.setattr(executions, "create", original)
    result = service.resume(run["id"])
    assert result["creation_complete"] and manager.queue.qsize() == 4


def test_cancel_before_execute_can_resume_and_cancel_interruption_is_durable(setup, monkeypatch):
    service, manager, _, executions, _, _ = setup
    _, run = freeze(setup)
    cancelled = service.cancel(run["id"])
    assert cancelled["can_resume"] and not cancelled["started"]
    service.resume(run["id"])
    assert manager.queue.qsize() == 4
    original = executions.cancel
    calls = []
    def interrupted(identifier):
        result = original(identifier)
        calls.append(identifier)
        if len(calls) == 1:
            raise KeyboardInterrupt("fabricated death while cancelling")
        return result
    monkeypatch.setattr(executions, "cancel", interrupted)
    with pytest.raises(KeyboardInterrupt):
        service.cancel(run["id"])
    assert service.get_run(run["id"])["status"] == "cancelling"
    with pytest.raises(HTTPException, match="取消尚未完成"):
        service.resume(run["id"])
    assert service.cancel(run["id"])["status"] == "cancelled"


def test_incomplete_model_version_is_explicitly_blocked(setup):
    service, manager, _, _, request, _ = setup
    model = manager.models.model("version-two")
    model.pop("manifest_sha256")
    manager.models._save("models", model)
    plan, run = freeze(setup)
    assert plan["members"][1]["model"]["version_verified"] is False
    assert plan["members"][1]["status"] == "BLOCKED"
    assert run["members"][1]["execution_id"] is None
    with pytest.raises(HTTPException, match="阻塞"):
        service.execute(run["id"])


def test_child_corruption_is_visible_and_blocks_even_partial_dispatch(setup):
    service, manager, _, executions, _, _ = setup
    _, run = freeze(setup)
    identifier = run["members"][1]["execution_id"]
    with executions.store.lock, executions.store.db:
        executions.store.db.execute("UPDATE protocol_executions SET sha256='corrupt' WHERE id=?", (identifier,))
    result = service.get_run(run["id"])
    assert len(result["members"]) == 2 and result["members"][1]["error"]
    with pytest.raises(HTTPException, match="完整性"):
        service.execute(run["id"], allow_partial=True)
    assert manager.queue.qsize() == 0


def test_source_copy_crash_and_invalid_run_payload(setup, monkeypatch):
    service, _, plans, executions, request, client = setup
    plan = service.create(request)
    original = plans.copy
    copies = []
    def copied_then_crash(*args):
        copied = original(*args)
        copies.append(copied["id"])
        if len(copies) == 1:
            raise KeyboardInterrupt("fabricated crash after source copy commit")
        return copied
    monkeypatch.setattr(plans, "copy", copied_then_crash)
    with pytest.raises(KeyboardInterrupt):
        service.create_run(plan["id"], "copy-recovery")
    result = service.create_run(plan["id"], "copy-recovery")
    assert copies[0] == copies[1] and result["creation_complete"]
    assert plans.list()["total"] == 2 and executions.list()["total"] == 2
    response = client.post(f"/api/composed-evaluations/plans/{plan['id']}/runs", json={"score": 100})
    assert response.status_code == 422


def test_unstarted_children_with_version_errors_do_not_offer_resume(setup):
    service, manager, _, _, _, _ = setup
    _, run = freeze(setup)
    for identifier in ("version-one", "version-two"):
        model = manager.models.model(identifier)
        model["manifest_sha256"] = "e" * 64
        manager.models._save("models", model)
    with pytest.raises(HTTPException, match="阻塞"):
        service.execute(run["id"])
    result = service.cancel(run["id"])
    assert result["creation_complete"]
    assert all(member["execution"]["runnable_cases"] == 2 and member["error"] for member in result["members"])
    assert not result["can_resume"]


def test_copy_rejects_duplicate_members_at_http_boundary(setup):
    service, _, _, _, request, client = setup
    plan = service.create(request)
    with TestClient(client.app, raise_server_exceptions=False) as boundary_client:
        response = boundary_client.post(f"/api/composed-evaluations/plans/{plan['id']}/copy", json={
            "name": "duplicate selection", "members": [request["members"][0], request["members"][0]]})
    assert response.status_code == 422
    assert service.list()["total"] == 1


def test_options_only_offer_supported_algorithms_and_single_arm_versions(setup, monkeypatch):
    _, manager, _, _, _, client = setup
    algorithms = ("pi05-libero", "groot17-libero10", "oft-libero10")
    candidates = [{"id": f"{kind}-{algorithm}", "algorithm": algorithm, "model_kind": kind, "status": "READY"}
                  for algorithm in algorithms for kind in ("vision_language_action", "external_policy_v2")]
    candidates.extend({"id": f"retired-{kind}", "algorithm": "linear-tanh-v1", "model_kind": kind, "status": "READY"}
                      for kind in ("continuous_control_baseline", "vision_language_action", "external_policy_v2"))
    candidates.extend({"id": f"unknown-{kind}", "algorithm": "unknown-algorithm", "model_kind": kind, "status": "READY"}
                      for kind in ("vision_language_action", "external_policy_v2"))
    candidates.append({"id": "missing-algorithm", "model_kind": "vision_language_action", "status": "READY"})
    candidates.append({"id": "unverified", "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "UNVERIFIED"})
    candidates.extend({"id": f"bilateral-{profile}", "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY",
                       profile: "robotwin-aloha-agilex-joint.v1"} for profile in ("execution_profile", "io_profile_id"))
    # Bypass registry filtering to verify this API also enforces its own selection boundary.
    monkeypatch.setattr(manager.models, "list", lambda: deepcopy(candidates))
    response = client.get("/api/composed-evaluations/options")
    assert response.status_code == 200, response.text
    expected = {f"{kind}-{algorithm}" for algorithm in algorithms for kind in ("vision_language_action", "external_policy_v2")}
    expected.add("unverified")  # Compositions retain blocked versions for planning.
    assert {model["id"] for model in response.json()["models"]} == expected


@pytest.mark.parametrize("kind", ["robotwin_native", "robocasa_native_stream"])
def test_retired_native_members_cannot_create_or_dispatch(kind):
    from pydantic import ValidationError
    from local_platform.composed_evaluations.models import Create
    selection = {"plan_id": "old-plan", "model_id": "old-model", "source_kind": kind}
    with pytest.raises(ValidationError):
        Create.model_validate({"name": "retired", "members": [selection, {**selection, "model_id": "other"}]})
    with pytest.raises(HTTPException) as error:
        ComposedEvaluationService._require_current_members({"members": [{"selection": selection}]})
    assert error.value.status_code == 410
