"""API/service contracts with isolated plans, SQLite and synthetic worker evidence."""
from copy import deepcopy
import json
from pathlib import Path
import queue
import threading
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.robotwin_execution.api import mount_robotwin_execution_api
from local_platform.robotwin_execution.service import RoboTwinExecutionService
from local_platform.robotwin_execution import runner, worker
from local_platform.server import Store
from test_robotwin_candidate_runner import Native, Policy


@pytest.fixture
def service(tmp_path, monkeypatch):
    store = Store(tmp_path)
    plans = ProtocolPlanService(tmp_path)
    protocol = get_protocol("robotwin-easy-hard.v2")
    plan = plans.create({"name": "Synthetic service plan", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
        "configuration_ids": ["stack_blocks_two:easy"], "overrides": {"episodes": 2}}})
    binding = {"model_id": "test-model", "model_name": "Synthetic service model",
               "identity_sha256": "c" * 64, "qualification_sha256": "d" * 64,
               "binding": {"synthetic_fixture_only": True}, "binding_path": str(tmp_path / "binding.json"),
               "native_python": "/synthetic/native/python", "model_python": "/synthetic/model/python",
               "native_source": str(tmp_path / "source")}
    model = {"id": "test-model", "name": "Synthetic service model", "status": "READY", "execution_profile": "robotwin-aloha-agilex-joint.v1"}
    def get_model(identifier, require_ready=False):
        if identifier != model["id"]: raise HTTPException(404, "missing model")
        if require_ready and model["status"] != "READY": raise HTTPException(409, "model changed")
        return deepcopy(model)
    registry = SimpleNamespace(catalog=lambda: deepcopy(model), model=get_model,
                               binding=lambda identifier: (get_model(identifier, True), deepcopy(binding))[1])
    manager = SimpleNamespace(directory=tmp_path, store=store, compute_lock=SimpleNamespace(snapshot=lambda: {
        "active_count": 0, "waiting_count": 0, "accepting": True}), proc_lock=threading.RLock(),
        processes={}, policy_processes={}, executing=set(), execution_leases={}, _pending_execution_cleanup={},
        queue=queue.Queue(), stop=threading.Event(), terminate=lambda p: None, execution_fds=lambda _: ())
    manager.cancel = lambda run_id: store.update(run_id, status="cancelled", error="cancelled")
    instance = RoboTwinExecutionService(manager, plans, registry)
    def probe(fixed, configs):
        return [{"synthetic": True, "task_id": item["task_id"], "difficulty": item["groups"]["difficulty"],
                 "protocol_sha256": protocol["sha256"], "step_lim": item["max_steps"], "source_path": str(tmp_path)} for item in configs]
    monkeypatch.setattr(instance, "_probe", probe)
    instance.test = SimpleNamespace(plan=plan, binding=binding, model=model,
        payload={"plan_id": plan["id"], "model_id": model["id"]}, budget={"candidate_budget": 4, "wall_seconds": 120, "candidate_wall_seconds": 60})
    yield instance
    store.db.close()


def created(service):
    execution = service.create(service.test.payload, "test-create")
    return execution, execution["streams"][0]["stream_id"]


def finish_candidate(service, execution, stream, *, success=False):
    identity = service._load(execution["id"])["streams"][0]
    runtime = json.loads(Path(identity["runtime_reference"]["path"]).read_text())
    class TestNative(Native):
        def __init__(self):
            super().__init__(success=success)
            self.identity = runtime
        def reset(self, *args):
            return {**super().reset(*args), "step_lim": runtime["step_lim"]}
        def step(self, action):
            return {**super().step(action), "take_action_cnt": runtime["step_lim"]}
    return runner.run_candidate(service.ledger, stream, TestNative(), Policy(), service.directory / "streams" / stream)


def test_options_matches_browser_catalog_wrapper_and_real_plan_shape(service):
    options = service.options()
    assert options["plans"]["items"][0]["protocol_id"] == "robotwin-easy-hard.v2"
    assert options["models"]["configured"] is True
    assert options["models"]["items"][0]["id"] == "test-model"
    assert isinstance(options["models"]["reasons"], list)


def test_api_preview_create_list_and_strict_request_contracts(service):
    app = FastAPI()
    mount_robotwin_execution_api(app, service)
    with TestClient(app) as client:
        preview = client.post("/api/robotwin-executions/preview", json=service.test.payload)
        assert preview.status_code == 200, preview.text
        assert preview.json()["ready"] is True
        assert preview.json()["requested_cases"] == 2 and preview.json()["official_denominator"] == 100
        response = client.post("/api/robotwin-executions", json=service.test.payload)
        assert response.status_code == 201, response.text
        identifier = response.json()["id"]
        assert client.get("/api/robotwin-executions").json()["total"] == 1
        assert client.get(f"/api/robotwin-executions/{identifier}").json()["unexecuted"] == 2
        assert client.post("/api/robotwin-executions", json={**service.test.payload, "model_command": ["fake"]}).status_code == 422
        assert client.get("/api/robotwin-executions?limit=1000").status_code == 422


def test_idempotent_definition_freezes_plan_model_and_runtime(service, monkeypatch):
    first, stream = created(service)
    monkeypatch.setattr(service, "_probe", lambda *args: pytest.fail("replay probed runtime"))
    assert service.create(service.test.payload, "test-create")["id"] == first["id"]
    with pytest.raises(HTTPException) as error:
        service.create({**service.test.payload, "capture": False}, "test-create")
    assert error.value.status_code == 409
    frozen = service._load(first["id"])
    assert service.ledger.state(stream)["binding"]["model_sha256"] == "c" * 64
    assert "binding" not in frozen["model_binding"]
    assert json.loads(Path(frozen["model_reference"]["path"]).read_text()) == {"synthetic_fixture_only": True}


def test_qualification_and_snapshot_changes_block_dispatch(service):
    first, stream = created(service)
    service.test.binding["qualification_sha256"] = "a" * 64
    with pytest.raises(HTTPException, match="冻结模型资格"):
        service.enqueue(first["id"], stream, service.test.budget)
    assert service.manager.queue.empty()


def test_source_archive_blocks_start_preparation_and_resume_but_preserves_history(service):
    value, stream = created(service)
    source_id = service.test.plan["id"]
    frozen = service._load(value["id"])
    service.plans.archive(source_id)
    assert service.get(value["id"])["id"] == value["id"]
    with pytest.raises(HTTPException, match="来源计划已归档") as blocked:
        service.enqueue(value["id"], stream, service.test.budget)
    assert blocked.value.status_code == 409 and service.manager.queue.empty()

    service.plans.archive(source_id, False)
    queued = service.enqueue(value["id"], stream, service.test.budget)
    run = queued["streams"][0]["run_id"]
    assert service.manager.queue.get_nowait() == run
    service.plans.archive(source_id)
    with pytest.raises(HTTPException, match="来源计划已归档"):
        service.prepare_run(run)
    service.cancel(value["id"], stream)
    with pytest.raises(HTTPException, match="来源计划已归档"):
        service.enqueue(value["id"], stream, service.test.budget, resume=True)
    assert service.manager.queue.empty()
    assert service._load(value["id"]) == frozen
    assert service.get(value["id"])["streams"][0]["run_id"] == run

    service.plans.archive(source_id, False)
    resumed = service.enqueue(value["id"], stream, service.test.budget, resume=True)
    assert resumed["streams"][0]["run_id"] != run


@pytest.mark.parametrize("changed", ["catalog_status", "planner_status", "plan_sha256"])
def test_source_identity_change_blocks_dispatch_and_preparation(service, monkeypatch, changed):
    value, stream = created(service)
    queued = service.enqueue(value["id"], stream, service.test.budget)
    run = queued["streams"][0]["run_id"]
    assert service.manager.queue.get_nowait() == run
    original_get = service.plans.get

    def changed_source(*args, **kwargs):
        source = original_get(*args, **kwargs)
        if changed == "plan_sha256":
            source["plan"]["sha256"] = "0" * 64
        else:
            source["binding"][changed] = "changed"
        return source

    monkeypatch.setattr(service.plans, "get", changed_source)
    with pytest.raises(HTTPException, match="来源计划的固定协议"):
        service.prepare_run(run)
    service.cancel(value["id"], stream)
    with pytest.raises(HTTPException, match="来源计划的固定协议"):
        service.enqueue(value["id"], stream, service.test.budget, resume=True)
    assert service.manager.queue.empty()
    assert service.get(value["id"])["id"] == value["id"]


def test_queue_cancel_resume_requires_stopped_owner_and_monotonic_budget(service):
    first, stream = created(service)
    queued = service.enqueue(first["id"], stream, service.test.budget)
    run = queued["streams"][0]["run_id"]
    assert service.manager.queue.get_nowait() == run
    with pytest.raises(HTTPException):
        service.enqueue(first["id"], stream, service.test.budget, resume=True)
    cancelled = service.cancel(first["id"], stream)
    assert cancelled["streams"][0]["can_resume"]
    service.manager.execution_leases[run] = object()
    with pytest.raises(HTTPException, match="仍在执行"):
        service.enqueue(first["id"], stream, service.test.budget, resume=True)
    service.manager.execution_leases.clear()
    with pytest.raises(HTTPException, match="已有运行"):
        service.enqueue(first["id"], stream, service.test.budget)
    for changed in ({"candidate_budget": 3}, {"wall_seconds": 100}, {"candidate_wall_seconds": 30}):
        with pytest.raises(HTTPException, match="累计上限"):
            service.enqueue(first["id"], stream, {**service.test.budget, **changed}, resume=True)
    resumed = service.enqueue(first["id"], stream, {**service.test.budget, "candidate_budget": 5}, resume=True)
    assert resumed["streams"][0]["run_id"] != run


def test_failed_slots_remain_counted_and_candidates_use_exact_seed_attempt(service):
    first, stream = created(service)
    result = finish_candidate(service, first, stream, success=False)
    detail = service.get(first["id"])
    assert detail["scored"] == 1 and detail["failure"] == 1 and detail["unexecuted"] == 1
    assert detail["official_denominator"] == 100 and not detail["official_score_available"]
    token = result["token"]
    candidate = service.candidate(first["id"], stream, token["candidate_seed"], token["attempt"])
    assert candidate["result"]["token"] == token
    assert len(candidate["media"]) == 6
    name = candidate["media"][0]["name"]
    assert service.image(first["id"], stream, token["candidate_seed"], token["attempt"], name).is_file()
    with pytest.raises(HTTPException) as error:
        service.candidate(first["id"], stream, token["candidate_seed"], token["attempt"] + 1)
    assert error.value.status_code == 404


@pytest.mark.parametrize("target", ["result", "event", "image", "trace"])
def test_candidate_rejects_mutated_ledger_or_referenced_evidence(service, target):
    first, stream = created(service)
    result = finish_candidate(service, first, stream)
    token = result["token"]
    if target == "event":
        with service.store.db:
            service.store.db.execute("UPDATE robotwin_admission_events SET document='{}' WHERE stream_id=? AND kind='candidate_finished'", (stream,))
    else:
        path = Path(result["result_reference"]["path"] if target == "result" else
                    next(iter(result["images"].values()))["path"] if target == "image" else
                    next(item["path"] for item in result["references"] if item["path"].endswith("actions.jsonl")))
        path.write_bytes(b"changed")
    with pytest.raises(HTTPException) as error:
        service.candidate(first["id"], stream, token["candidate_seed"], token["attempt"])
    assert error.value.status_code == 409


def test_deleting_outer_run_preserves_accounting_and_candidate_evidence(service):
    first, stream = created(service)
    queued = service.enqueue(first["id"], stream, service.test.budget)
    run = queued["streams"][0]["run_id"]
    result = finish_candidate(service, first, stream)
    service.store.update(run, status="failed", error="budget exhausted")
    folder = service.manager.directory / "runs" / run
    folder.mkdir(parents=True)
    (folder / "test-log").write_text("disposable outer log")
    service.store.delete(run)
    assert not folder.exists()
    assert service._latest(stream)["run_deleted"] == 1
    assert service.get(first["id"])["failure"] == 1
    token = result["token"]
    assert service.candidate(first["id"], stream, token["candidate_seed"], token["attempt"])["result"] is not None
    assert Path(result["result_reference"]["path"]).is_file()


def test_cleanup_failure_keeps_process_owned_until_reap_retry(service, monkeypatch):
    calls, process = [], object()
    service.manager.processes["test-run"] = process
    service.manager.terminate = lambda value: calls.append(value)
    monkeypatch.setattr(worker, "reap_owned_processes", lambda path: (_ for _ in ()).throw(RuntimeError("child still alive")))
    with pytest.raises(RuntimeError):
        service.assert_stopped("test-run")
    assert service.manager.processes["test-run"] is process
    monkeypatch.setattr(worker, "reap_owned_processes", lambda path: {})
    service.assert_stopped("test-run")
    assert calls == [process, process]
    assert not service.manager.processes


def test_missing_configuration_never_enables_validate_action(service):
    service.registry.catalog = lambda: {"id": None, "name": "Official Pi05", "status": "BLOCKED", "error": "missing binding"}
    model = service.options()["models"]
    assert not model["configured"] and not model["items"][0]["can_validate"]


def test_media_symlink_to_same_bytes_is_rejected(service):
    first, stream = created(service)
    result = finish_candidate(service, first, stream)
    path = Path(next(iter(result["images"].values()))["path"])
    outside = service.manager.directory / "outside-image.png"
    path.rename(outside)
    path.symlink_to(outside)
    token = result["token"]
    with pytest.raises(HTTPException) as error:
        service.candidate(first["id"], stream, token["candidate_seed"], token["attempt"])
    assert error.value.status_code == 409


@pytest.mark.parametrize("execution_status", ["completed", "budget_exhausted", "halted", "cancelled"])
@pytest.mark.parametrize("mutation", [None, "score", "summary", "exit", "crash", "state", "model", "status"])
def test_worker_publication_recomputes_slots_and_fences_after_cleanup(service, monkeypatch, mutation, execution_status):
    service.test.binding["cuda_device"] = 0
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1,2")
    first, stream = created(service)
    queued = service.enqueue(first["id"], stream, service.test.budget)
    run = queued["streams"][0]["run_id"]
    calls = []
    service.manager.execution_fds = lambda identifier: calls.append("fence") or ()
    service.manager.terminate = lambda process: calls.append("terminate")
    monkeypatch.setattr(worker, "reap_owned_processes", lambda path: calls.append("reap"))
    class Process:
        returncode = (2 if mutation == "crash" else int(execution_status == "completed")
                      if mutation == "exit" else int(execution_status != "completed"))
        def poll(self): return self.returncode
    def popen(command, **kwargs):
        assert kwargs["env"]["CUDA_VISIBLE_DEVICES"] == "0"
        assert kwargs["start_new_session"] and kwargs["pass_fds"] == ()
        assert command[3] == "local_platform.robotwin_execution.worker"
        request = json.loads(Path(command[command.index("--request") + 1]).read_text())
        assert request["output_root"] != request["run_output"]
        finish_candidate(service, first, stream, success=True)
        if execution_status == "completed":
            finish_candidate(service, first, stream)
        frozen = service._load(first["id"])
        slots = service.ledger.slots(stream)
        result = {"schema": "robotwin-configuration-result.v1", "run_id": run, "stream_id": stream,
                  "plan_sha256": frozen["plan_sha256"], "runtime_sha256": frozen["streams"][0]["runtime_sha256"],
                  "model_sha256": "c" * 64, "requested_slots": 2, "official_denominator": 100,
                  "configuration_id": "stack_blocks_two:easy", "eval_seed": 0, "official_score_available": False,
                  "reference_pipeline_conformance": "NOT_VERIFIED", "state": service.ledger.state(stream),
                  "slots": slots, "summary": {"completed_slots": len(slots), "successes": 1,
                                              "missing_official_slots": 100 - len(slots)},
                  "execution_status": execution_status}
        if mutation == "score": result["official_score_available"] = True
        if mutation == "summary": result["summary"]["successes"] = 2
        if mutation == "state": result["state"]["next_slot"] = 100
        if mutation == "model": result["model_sha256"] = "e" * 64
        if mutation == "status": result["execution_status"] = "unregistered"
        (Path(request["run_output"]) / "result.json").write_text(json.dumps(result))
        return Process()
    from local_platform.robotwin_execution import service as module
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    if mutation:
        with pytest.raises(RuntimeError):
            service.execute_environment(run)
        assert service.store.get(run)["status"] != "succeeded"
    else:
        service.execute_environment(run)
        outer = service.store.get(run)
        assert outer["status"] == ("succeeded" if execution_status == "completed" else "failed")
        assert outer["result"]["execution_status"] == execution_status
        assert outer["result"]["summary"]["successes"] == 1
        assert calls[-3:] == ["terminate", "reap", "fence"]
        assert service.get(first["id"])["status"] == ("COMPLETE" if execution_status == "completed" else "INCOMPLETE")
        if execution_status != "completed":
            assert outer["error"] == "双臂配置尚未完成：" + execution_status
    assert not service.manager.processes


def test_corrupt_admission_binding_is_never_presented_as_unbound(service):
    first, stream = created(service)
    with service.store.db:
        service.store.db.execute("UPDATE robotwin_admission_streams SET binding='{}' WHERE id=?", (stream,))
    with pytest.raises(HTTPException) as error:
        service.get(first["id"])
    assert error.value.status_code == 409


def test_service_reports_durable_cumulative_consumption_after_run_deletion(service):
    first, stream = created(service)
    queued = service.enqueue(first["id"], stream, service.test.budget)
    run = queued["streams"][0]["run_id"]
    budget = worker.ConfigurationBudget({"ledger_path": str(service.database), "stream_id": stream,
        "plan_sha256": service._load(first["id"])["plan_sha256"], "requested_slots": 2,
        "max_candidates": 4, "max_wall_seconds": 120, "candidate_wall_seconds": 60, "resume": False})
    reserved = budget.reserve()
    budget.settle(reserved, 12.5)
    service.store.update(run, status="failed", error="stopped")
    service.store.delete(run)
    state = service.get(first["id"])["streams"][0]["budget"]
    assert state == {**service.test.budget, "used_candidates": 1, "charged_wall_seconds": 12.5}


def test_runtime_probe_uses_frozen_gpu_selection(service, monkeypatch):
    from local_platform.robotwin_execution import service as module
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1,2")
    binding = {**service.test.binding, "cuda_device": 0}
    configs = [{"task_id": "stack_blocks_two", "groups": {"difficulty": "easy"}}]
    identities = [{"renderer_environment": {"CUDA_VISIBLE_DEVICES": "0"}}]

    def probe(command, **kwargs):
        assert kwargs["env"]["CUDA_VISIBLE_DEVICES"] == "0"
        assert kwargs["timeout"] == 125
        return SimpleNamespace(stdout=json.dumps({"items": identities}))

    monkeypatch.setattr(module.subprocess, "run", probe)
    assert RoboTwinExecutionService._probe(service, binding, configs) == identities
    assert not list(service.directory.glob("probe-*.json"))
