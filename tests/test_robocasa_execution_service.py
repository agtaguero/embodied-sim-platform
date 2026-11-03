"""Isolated SQLite/HTTP/owned-worker contracts; synthetic evidence is not admission."""
from copy import deepcopy
import json
from pathlib import Path
import queue
import threading
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import numpy as np
import pytest

from local_platform.evaluation_protocols import get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.robocasa_execution import io, policy, runner, service as module, worker
from local_platform.robocasa_execution.api import mount_robocasa_execution_api
from local_platform.robocasa_execution.artifacts import EpisodeArtifacts
from local_platform.robocasa_execution.service import RoboCasaExecutionService
from local_platform.server import Store


@pytest.fixture
def service(tmp_path, monkeypatch):
    store, plans = Store(tmp_path), ProtocolPlanService(tmp_path)
    protocol = get_protocol("robocasa-target50-pretrain.v2")
    plan = plans.create({"name": "Synthetic RoboCasa service plan", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
        "configuration_ids": ["CloseToasterOvenDoor", "NavigateKitchen"],
        "overrides": {"episodes": 2, "eval_seeds": [7, 8]}}})
    raw_binding = {"schema": "robocasa-pi05-binding.v1", "profile": io.PROFILE, "synthetic_fixture_only": True}
    binding = {"model_id": "synthetic-model", "model_name": "Synthetic PandaOmron",
               "identity_sha256": policy.binding_identity(raw_binding), "qualification_sha256": "d" * 64,
               "binding": raw_binding, "binding_path": str(tmp_path / "binding.json"),
               "native_python": "/synthetic/native/python", "model_python": "/synthetic/model/python",
               "native_source": str(tmp_path / "source")}
    model = {"id": "synthetic-model", "name": "Synthetic PandaOmron", "status": "READY",
             "algorithm": "pi05-libero", "execution_profile": io.PROFILE}

    def get_model(identifier, require_ready=False):
        if identifier != model["id"]:
            raise HTTPException(404, "missing model")
        if require_ready and model["status"] != "READY":
            raise HTTPException(409, "qualification changed")
        return deepcopy(model)

    calls = []
    registry = SimpleNamespace(catalog=lambda: deepcopy(model), model=get_model,
        binding=lambda identifier: (get_model(identifier, True), deepcopy(binding))[1],
        submit=lambda name=None: calls.append(("validate", name)) or deepcopy(model),
        cancel=lambda identifier: calls.append(("cancel-model", identifier)) or deepcopy(model))
    manager = SimpleNamespace(directory=tmp_path, store=store, compute_lock=SimpleNamespace(snapshot=lambda: {
        "active_count": 0, "waiting_count": 0, "accepting": True}), proc_lock=threading.RLock(),
        processes={}, policy_processes={}, executing=set(), execution_leases={}, _pending_execution_cleanup={},
        queue=queue.Queue(), stop=threading.Event(), terminate=lambda p: None, execution_fds=lambda _: ())
    manager.cancel = lambda identifier: store.update(identifier, status="cancelled", error="cancelled")
    value = RoboCasaExecutionService(manager, plans, registry)

    def probe(fixed, contract):
        calls.append(("probe", contract["split"]))
        identities = {case["task_id"]: {"task_id": case["task_id"], "split": contract["split"],
                     "profile": io.PROFILE, "horizon": case["max_steps"], "synthetic_test": True}
                      for case in contract["cases"]}
        return runner.freeze_runtime(identities, identity_scope="preconstruction")

    monkeypatch.setattr(value, "_probe", probe)
    value.test = SimpleNamespace(plan=plan, binding=binding, model=model, calls=calls,
        payload={"plan_id": plan["id"], "model_id": model["id"]},
        budget={"case_budget": 1, "action_budget": 20000, "wall_seconds": 120})
    yield value
    store.db.close()


def created(service, *, capture=True):
    value = service.create({**service.test.payload, "capture": capture}, "create-test")
    return value, value["streams"][0]["stream_id"]


def queued(service, *, budget=None):
    value, stream = created(service)
    value = service.enqueue(value["id"], stream, budget or service.test.budget)
    return value, stream, value["streams"][0]["run_id"]


def finish_case(service, value, stream, *, outcome="success", owner="synthetic-worker", capture=False):
    state = service.ledger.context(stream)
    attempt_id = f"synthetic-{state['sequence']}"
    token = service.ledger.begin(stream, attempt_id=attempt_id, owner_id=owner, expected_sequence=state["sequence"])
    case = state["cases"][state["cursor"]]
    steps = case["max_steps"] if outcome == "task_failure" else 1 if outcome == "success" else 0
    files = EpisodeArtifacts(service.directory / "streams" / stream)
    refs, roles = [], {}

    def save(role, document):
        ref = files.write_json(f"{stream}/{attempt_id}/{role}.json", document)
        refs.append(ref)
        roles[role] = ref["path"]

    boundary = {"case_id": case["case_id"], "attempt_id": attempt_id,
                "native": {"seed": case["eval_seed"], "sim_state": list(range(30)), "xml": "private-large-xml",
                           "sim_state_sha256": "a" * 64, "rng_sha256": "b" * 64}}
    save("initial", boundary)
    with files.trajectory(f"{stream}/{attempt_id}/trajectory.jsonl") as writer:
        for step in range(1, steps + 1):
            writer.append({"step": step, "action": [0.] * 12, "after": {"success": outcome == "success"}})
        ref = writer.finish()
    refs.append(ref)
    roles["trajectory"] = ref["path"]
    if outcome in {"success", "task_failure"}:
        save("final", {**boundary, "steps": steps, "success": outcome == "success", "outcome": outcome})
    if capture:
        observed = {"profile": io.PROFILE, "state": np.zeros(16, dtype=np.float32), "instruction": "synthetic observation",
                    "images": {camera: np.full((256, 256, 3), index * 50, dtype=np.uint8)
                               for index, camera in enumerate(io.CAMERAS)}}
        for role in ("initial_observation", "final_observation"):
            save(role, policy.encode_observation(observed))
    return service.ledger.finish(token, outcome=outcome, steps=steps, success=outcome == "success",
        metadata={"roles": roles, "synthetic_test": True, "error": None, **module.DISCLOSURE},
        references=refs, key=attempt_id + ":finish")


def process_registry(service, value, stream, run):
    folder = service.manager.directory / "runs" / run
    folder.mkdir(parents=True, exist_ok=True)
    registry = {"schema": "robotwin-owned-processes.v1", "execution_id": value["id"], "stream_id": stream,
                "owner_id": run, "worker_identity": {"pid": 12345, "pgrp": 12345, "session": 12345,
                "boot_id": "synthetic", "start_ticks": 1}, "processes": [], "pending_gates": []}
    EpisodeArtifacts(folder).write_json("processes.json", registry)
    return folder


def test_api_strict_contracts_and_seed_stream_denominator(service):
    app = FastAPI()
    mount_robocasa_execution_api(app, service)
    with TestClient(app) as client:
        prefix = "/api/robocasa-executions"
        assert client.get(prefix + "/options").status_code == 200
        assert service.test.calls == []
        preview = client.post(prefix + "/preview", json=service.test.payload)
        assert preview.status_code == 200, preview.text
        value = preview.json()
        assert value["ready"] and value["requested_cases"] == 8 and value["official_denominator"] == 200
        assert len(value["streams"]) == 2 and [s["requested_cases"] for s in value["streams"]] == [4, 4]
        assert value["official_score_available"] is False
        response = client.post(prefix, json=service.test.payload, headers={"Idempotency-Key": "http-create"})
        assert response.status_code == 201, response.text
        execution = response.json()
        stream = execution["streams"][0]["stream_id"]
        path = f"{prefix}/{execution['id']}/streams/{stream}"
        assert client.get(prefix).json()["total"] == 1
        assert "cases" not in client.get(prefix + "/" + execution["id"]).json()
        assert client.get(path + "/attempts?limit=1").json()["total"] == 0
        for invalid in ({"case_budget": 2501}, {"case_budget": True}, {"action_budget": 20_000_001},
                        {"wall_seconds": 86401}, {"wall_seconds": 0}, {"model_command": ["arbitrary"]}):
            assert client.post(path + "/execute", json=invalid).status_code == 422
        assert client.post(prefix, json={**service.test.payload, "robot_id": "other"}).status_code == 422
        assert client.get(prefix + "?limit=101").status_code == 422
        assert client.get(path + "/attempts?offset=-1").status_code == 422
        assert client.post(prefix + "/models/validate", json={"name": "Explicit qualification"}).status_code == 202
        assert client.get(prefix + "/models/synthetic-model").json()["algorithm"] == "pi05-libero"
        assert client.post(prefix + "/models/synthetic-model/cancel").status_code == 200


def test_create_is_idempotent_and_gets_never_probe_or_return_full_cases(service, monkeypatch):
    value, stream = created(service)
    frozen = service._load(value["id"])
    assert len(service.test.calls) == 1
    monkeypatch.setattr(service, "_probe", lambda *args: pytest.fail("GET or idempotent replay probed"))
    assert service.create({**service.test.payload, "capture": True}, "create-test")["id"] == value["id"]
    assert service.get(value["id"])["unexecuted"] == 8
    assert service.list()["items"][0]["unexecuted"] == 8
    assert service.options()["models"]["items"][0]["algorithm"] == "pi05-libero"
    assert service.attempts(value["id"], stream)["items"] == []
    with pytest.raises(HTTPException) as error:
        service.create({**service.test.payload, "capture": False}, "create-test")
    assert error.value.status_code == 409
    assert "binding" not in frozen["model_binding"]
    files = EpisodeArtifacts(service.directory / value["id"])
    assert files.read_json(frozen["model_reference"]) == service.test.binding["binding"]
    assert service.database == service.manager.directory / "platform.sqlite3"
    context = service.ledger.context(stream)
    assert len(context["cases"]) == 4
    assert {case["task_id"] for case in context["cases"]} == {"CloseToasterOvenDoor", "NavigateKitchen"}


def test_qualification_and_native_identity_change_block_before_queue_dispatch(service, monkeypatch):
    value, stream = created(service)
    original = service.test.binding["qualification_sha256"]
    service.test.binding["qualification_sha256"] = "e" * 64
    with pytest.raises(HTTPException, match="qualification"):
        service.enqueue(value["id"], stream, service.test.budget)
    assert service.manager.queue.empty()
    service.test.binding["qualification_sha256"] = original
    value = service.enqueue(value["id"], stream, service.test.budget)
    run = value["streams"][0]["run_id"]
    old = service._probe
    def changed(*args):
        result = old(*args)
        result["sha256"] = "f" * 64
        return result
    monkeypatch.setattr(service, "_probe", changed)
    with pytest.raises(HTTPException, match="metadata differs"):
        service.prepare_run(run)
    assert service.store.get(run)["status"] == "queued"
    assert not service.manager.processes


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


def test_blocked_or_wrong_algorithm_never_probes_or_creates_execution(service):
    service.test.model["status"] = "BLOCKED"
    preview = service.preview(service.test.payload)
    assert not preview["ready"] and preview["requested_cases"] == 8
    assert service.test.calls == []
    service.test.model["status"] = "READY"
    service.test.model["algorithm"] = "a-fourth-algorithm"
    with pytest.raises(HTTPException) as error:
        service.create(service.test.payload)
    assert error.value.status_code == 409 and service.list()["total"] == 0
    assert service.test.calls == []


@pytest.mark.parametrize("target", ["plan", "model", "runtime", "symlink"])
def test_frozen_snapshot_change_or_symlink_blocks_history_and_dispatch(service, target):
    value, stream = created(service)
    frozen = service._load(value["id"])
    path = service.directory / value["id"] / frozen[("plan" if target == "symlink" else target) + "_reference"]["path"]
    if target == "symlink":
        destination = service.manager.directory / "same-plan-bytes.json"
        path.rename(destination)
        path.symlink_to(destination)
    else:
        path.write_bytes(b"{}")
    with pytest.raises(HTTPException) as error:
        service.get(value["id"])
    assert error.value.status_code == 409
    with pytest.raises(HTTPException):
        service.enqueue(value["id"], stream, service.test.budget)
    assert service.manager.queue.empty()


def test_queue_cancel_explicit_resume_and_capacity_cleanup_guard(service):
    value, stream, run = queued(service)
    assert service.manager.queue.get_nowait() == run
    raw = service.store.get(run, private=True)
    assert raw["source_kind"] == "robocasa_native_stream" and raw["seed"] == 7 and raw["episodes"] == 4
    with pytest.raises(HTTPException, match="仍在执行"):
        service.enqueue(value["id"], stream, service.test.budget, resume=True)
    assert service.cancel(value["id"], stream)["streams"][0]["can_resume"]
    service.manager.execution_leases[run] = object()
    with pytest.raises(HTTPException, match="仍在执行"):
        service.enqueue(value["id"], stream, service.test.budget, resume=True)
    service.manager.execution_leases.clear()
    with pytest.raises(HTTPException, match="显式恢复"):
        service.enqueue(value["id"], stream, service.test.budget)
    resumed = service.enqueue(value["id"], stream, {"case_budget": 1, "action_budget": 5, "wall_seconds": 10}, resume=True)
    assert resumed["streams"][0]["run_id"] != run
    assert service.ledger.context(stream)["cursor"] == 0


def test_attempt_pagination_failure_interruption_and_denominators_survive_run_delete(service):
    value, stream, run = queued(service)
    failed = finish_case(service, value, stream, outcome="task_failure", owner=run)
    interrupted = finish_case(service, value, stream, outcome="cancelled", owner=run)
    detail = service.get(value["id"])
    assert (detail["scored"], detail["failure"], detail["interrupted"], detail["unexecuted"]) == (1, 1, 1, 7)
    assert detail["official_denominator"] == 200 and detail["official_unexecuted"] == 199
    page = service.attempts(value["id"], stream, offset=1, limit=1)
    assert page["total"] == 2 and page["items"][0]["attempt_id"] == interrupted["attempt_id"]
    attempt = service.attempt(value["id"], stream, failed["attempt_id"])
    assert attempt["trajectory"]["records"] == 450
    assert attempt["trajectory"]["first"]["step"] == 1 and attempt["trajectory"]["last"]["step"] == 450
    assert "xml" not in attempt["initial"]["native"]
    assert attempt["initial"]["native"]["sim_state_length"] == 30
    assert len(attempt["initial"]["native"]["sim_state_preview"]) == 16
    service.store.update(run, status="failed", error="budget_exhausted")
    folder = service.manager.directory / "runs" / run
    folder.mkdir(parents=True)
    (folder / "log").write_text("finished outer output")
    service.store.delete(run)
    assert service._latest(stream)["run_deleted"] == 1
    assert service.get(value["id"])["failure"] == 1
    assert service.attempt(value["id"], stream, failed["attempt_id"])["trajectory"]["records"] == 450
    assert not folder.exists()


def test_native_camera_bytes_are_only_rendered_from_verified_captured_observations(service):
    value, stream = created(service)
    row = finish_case(service, value, stream, capture=True)
    detail = service.attempt(value["id"], stream, row["attempt_id"])
    assert len(detail["media"]) == 6
    app = FastAPI()
    mount_robocasa_execution_api(app, service)
    with TestClient(app) as client:
        response = client.get(detail["media"][0]["url"])
        assert response.status_code == 200 and response.content.startswith(b"\x89PNG\r\n\x1a\n")
        assert response.headers["content-type"] == "image/png"
    uncaptured = finish_case(service, value, stream)
    with pytest.raises(HTTPException) as error:
        service.image(value["id"], stream, uncaptured["attempt_id"], "initial", io.CAMERAS[0])
    assert error.value.status_code == 404
    path = service.directory / "streams" / stream / row["metadata"]["roles"]["initial_observation"]
    path.write_bytes(b"{}")
    with pytest.raises(HTTPException) as error:
        service.image(value["id"], stream, row["attempt_id"], "initial", io.CAMERAS[0])
    assert error.value.status_code == 409


def test_attempt_rejects_modified_trace_and_foreign_stream(service):
    value, stream = created(service)
    row = finish_case(service, value, stream)
    other = value["streams"][1]["stream_id"]
    with pytest.raises(HTTPException) as error:
        service.attempt(value["id"], other, row["attempt_id"])
    assert error.value.status_code == 404
    path = service.directory / "streams" / stream / row["metadata"]["roles"]["trajectory"]
    path.write_bytes(b"{}\n")
    with pytest.raises(HTTPException) as error:
        service.attempt(value["id"], stream, row["attempt_id"])
    assert error.value.status_code == 409


def install_worker(service, monkeypatch, value, stream, run, budget, status, *, mutation=None):
    calls = []
    service.manager.execution_fds = lambda _: calls.append("fence") or (31, 32)
    service.manager.terminate = lambda process: calls.append("terminate")
    monkeypatch.setattr(worker, "reap_owned_processes", lambda path: calls.append("reap"))
    class Process:
        pid = 12345
        returncode = 0 if status == "completed" else 1
        def poll(self):
            return self.returncode

    def popen(command, **kwargs):
        assert command[3] == "local_platform.robocasa_execution.worker"
        assert kwargs["start_new_session"] and kwargs["pass_fds"] == (31, 32)
        request = json.loads(Path(command[command.index("--request") + 1]).read_text())
        assert request["lease_fds"] == [31, 32] and request["owner_id"] == run
        assert request["run_output"] != request["artifact_root"] and request["capture"] is True
        assert request["max_new_cases"] == budget["case_budget"] and request["max_actions"] == budget["action_budget"]
        assert request["ledger_path"] == str(service.database)
        last = None
        for _ in range(4 if status == "completed" else 1 if status == "case_budget_reached" else 0):
            last = finish_case(service, value, stream, owner=run)
        if status in {"budget_exhausted", "cancelled", "error"}:
            last = finish_case(service, value, stream, owner=run, outcome=status)
        frozen = service._load(value["id"])
        cursor = service.ledger.context(stream)["cursor"]
        result = {"schema": "robocasa-stream-result.v1", "execution_id": value["id"], "stream_id": stream,
                  "owner_id": run, "seed": 7, "plan_sha256": frozen["plan_sha256"],
                  "model_sha256": frozen["model_binding"]["identity_sha256"], "runtime_sha256": frozen["runtime_sha256"],
                  "cursor": cursor, "new_cases": cursor, "replayed_cases": 0, "replayed_actions": 0,
                  "status": status, "last_attempt": last, "error": None, **module.DISCLOSURE}
        if mutation:
            mutation(result)
        files = EpisodeArtifacts(request["artifact_root"])
        ref = files.write_json(".worker-invocations/synthetic/result.json", result)
        process_registry(service, value, stream, run)
        EpisodeArtifacts(request["run_output"]).write_json("result.json", {**result, "result_reference": ref})
        return Process()

    monkeypatch.setattr(module.subprocess, "Popen", popen)
    return calls


@pytest.mark.parametrize("status", ["case_budget_reached", "completed", "budget_exhausted", "cancelled", "error"])
def test_supervised_worker_result_uses_durable_progress_and_reaps_before_capacity_fence(service, monkeypatch, status):
    budget = {**service.test.budget, "case_budget": 4 if status == "completed" else 1}
    value, stream, run = queued(service, budget=budget)
    calls = install_worker(service, monkeypatch, value, stream, run, budget, status)
    service.execute_environment(run)
    outer = service.store.get(run)
    expected = "succeeded" if status in {"completed", "case_budget_reached"} else "cancelled" if status == "cancelled" else "failed"
    assert outer["status"] == expected and outer["result"]["execution_status"] == status
    assert calls[-3:] == ["terminate", "reap", "fence"] and not service.manager.processes
    assert service.get(value["id"])["official_denominator"] == 200
    if status == "case_budget_reached":
        assert service.get(value["id"])["streams"][0]["can_resume"]


@pytest.mark.parametrize("mutation", [lambda r: r.update(model_sha256="f" * 64),
    lambda r: r.update(official_score_available=True), lambda r: r.update(new_cases=True),
    lambda r: r.update(cursor=4, new_cases=4), lambda r: r.update(status="completed")])
def test_supervisor_rejects_changed_identity_score_counter_or_premature_completion(service, monkeypatch, mutation):
    value, stream, run = queued(service)
    calls = install_worker(service, monkeypatch, value, stream, run, service.test.budget,
                           "case_budget_reached", mutation=mutation)
    with pytest.raises(RuntimeError):
        service.execute_environment(run)
    assert service.store.get(run)["status"] != "succeeded"
    assert calls[-2:] == ["terminate", "reap"] and not service.manager.processes


def test_metadata_probe_has_explicit_tasks_timeout_and_removes_its_transient_files(service, monkeypatch):
    from local_platform.robocasa_execution.contract import execution_contract
    contract = execution_contract(service.plans.get(service.test.plan["id"], full=True)["plan"])
    expected = service._probe(service.test.binding, contract)
    seen = []
    def run(command, **kwargs):
        seen.append(command)
        assert command[2] == "local_platform.robocasa_execution.probe"
        assert kwargs["timeout"] == 120 and kwargs["check"] is False
        assert command[command.index("--split") + 1] == contract["split"]
        assert [command[i + 1] for i, arg in enumerate(command) if arg == "--task"] == ["CloseToasterOvenDoor", "NavigateKitchen"]
        output = Path(command[command.index("--output") + 1])
        EpisodeArtifacts(output.parent).write_json(output.name, expected)
        return SimpleNamespace(returncode=0)
    monkeypatch.setattr(module.subprocess, "run", run)
    assert RoboCasaExecutionService._probe(service, service.test.binding, contract) == expected
    assert len(seen) == 1 and not list(service.directory.glob("probe-*"))


def test_outer_hard_deadline_kills_and_reaps_without_adopting_unpublished_result(service, monkeypatch):
    value, stream, run = queued(service, budget={"case_budget": 1, "action_budget": 1, "wall_seconds": 1})
    calls = []
    class Process:
        pid = 12345
        returncode = None
        def poll(self):
            return self.returncode
    process = Process()
    def popen(*args, **kwargs):
        process_registry(service, value, stream, run)
        service.ledger.begin(stream, attempt_id="stuck-native", owner_id=run, expected_sequence=0)
        return process
    def terminate(owned):
        calls.append("terminate")
        owned.returncode = -9
    ticks = iter([0, 2])
    monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))
    monkeypatch.setattr(module.subprocess, "Popen", popen)
    monkeypatch.setattr(worker, "reap_owned_processes", lambda path: calls.append("reap"))
    service.manager.terminate = terminate
    service.manager.execution_fds = lambda _: calls.append("fence") or ()
    service.execute_environment(run)
    outer = service.store.get(run)
    assert outer["status"] == "failed" and outer["result"]["execution_status"] == "budget_exhausted"
    assert outer["result"]["hard_deadline"] and calls[-3:] == ["terminate", "reap", "fence"]
    assert service.ledger.context(stream)["cursor"] == 0
    assert service.ledger.context(stream)["active_attempt"]["attempt_id"] == "stuck-native"
    assert service.get(value["id"])["interrupted"] == 0  # Explicit recovery has not finalized the orphan yet.


def test_cleanup_failure_retains_owned_process_until_successful_retry(service, monkeypatch):
    value, stream, run = queued(service)
    process_registry(service, value, stream, run)
    process = SimpleNamespace(pid=12345)
    service.manager.processes[run] = process
    service.manager.execution_leases[run] = object()
    monkeypatch.setattr(worker, "reap_owned_processes", lambda _: (_ for _ in ()).throw(RuntimeError("policy gate still alive")))
    with pytest.raises(RuntimeError, match="gate still alive"):
        service.assert_stopped(run)
    assert service.manager.processes[run] is process and run in service.manager.execution_leases
    monkeypatch.setattr(worker, "reap_owned_processes", lambda _: {})
    service.assert_stopped(run)
    assert run not in service.manager.processes and run in service.manager.execution_leases


def test_orphan_cleanup_rejects_process_registry_owned_by_other_run(service):
    value, stream, run = queued(service)
    folder = process_registry(service, value, stream, run)
    path = folder / "processes.json"
    document = json.loads(path.read_text())
    document["owner_id"] = "another-run"
    path.write_text(json.dumps(document))
    with pytest.raises(RuntimeError, match="owner_id"):
        service.assert_stopped(run)


def test_unbound_create_recovery_does_not_write_from_get(service):
    value, stream = created(service)
    with service.store.lock, service.store.db:
        service.store.db.execute("DELETE FROM robocasa_streams WHERE id=?", (stream,))
    assert service.get(value["id"])["streams"][0]["state"]["status"] == "unbound"
    with service.store.lock:
        assert service.store.db.execute("SELECT 1 FROM robocasa_streams WHERE id=?", (stream,)).fetchone() is None
    service.enqueue(value["id"], stream, service.test.budget)
    assert service.ledger.context(stream)["cursor"] == 0
