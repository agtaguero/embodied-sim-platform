"""Lifecycle and identity tests with fabricated evidence; no model/native success claim."""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sys

from fastapi import HTTPException
import pytest

from local_platform.native.serde import atomic_json, digest
from local_platform.resource_evaluation.api import mount_resource_evaluation_api
from local_platform.resource_evaluation.bindings import implementation_identity
from local_platform.resource_evaluation.service import ResourceEvaluationService
from local_platform.resources.service import reference
from local_platform.runs.manager import Manager
from tests.resources.test_composed_tasks_api import application, make_scene, make_task, sample


def register_fixture_checkpoint(models, record):
    manifest = {k: v for k, v in record.items() if k != "status"}
    manifest.update(runtime={"python": sys.executable}, weights_sha256="b"*64,
                    installation_sha256=digest({"files": []}))
    folder = models.directory / "models" / record["id"]
    folder.mkdir(parents=True)
    atomic_json(folder / "manifest.json", manifest)
    return models._save("models", {**manifest, "status": "READY", "manifest_sha256": digest(manifest)})


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.execution_capacity.gpu.discover", lambda: [
        {"index": 0, "uuid": "GPU-00000000-0000-0000-0000-000000000001", "name": "test",
         "memory_total_mib": 8192, "memory_free_mib": 8192}])
    with application(tmp_path) as (client, resources, files, tasks):
        scene, _ = make_scene(client, native_robot=True)
        task = make_task(client, scene, max_steps=10)
        saved = sample(client, task, 2**63-1)
        manager = Manager(tmp_path)
        manager.compute_lock.start()
        service = ResourceEvaluationService(manager, tasks)
        service.start()
        manager.register_run_handler("qualified_composed_instances", service)
        mount_resource_evaluation_api(client.app, service)
        identity = {"source_runtime_identity": saved["native_validation"]["runtime_identity"], "test_only": True}
        identity["sha256"] = digest(identity)
        execution = {"python": sys.executable, "python_version": sys.version.split()[0], "versions": {},
            "resource_inputs_root": str(service.bindings.leases.directory), "composed_runtime_identity": identity["source_runtime_identity"],
            "evaluation_runtime_identity": identity, "code_sha256": implementation_identity()}
        monkeypatch.setattr(service.bindings, "runtime", lambda **_: deepcopy(execution))
        monkeypatch.setattr("local_platform.vla.control.runtime_identity", lambda _: {"python": sys.executable})
        monkeypatch.setattr("local_platform.vla.artifacts.validate_installation", lambda *_, **__: ({"files": []}, "b"*64))
        model = register_fixture_checkpoint(manager.models, {"id": "registered", "name": "Fabricated lifecycle fixture",
            "algorithm": "pi05-libero", "model_kind": "vision_language_action"})
        fixed = {"model_id": model["id"], "model_manifest_sha256": model["manifest_sha256"], "weights_sha256": "b"*64,
            "runtime": {"python": sys.executable}, "protocol": {}, "protocol_sha256": "c"*64}
        monkeypatch.setattr(manager.models, "evaluation_binding", lambda *_: deepcopy(fixed))
        request = {"model_id": "registered", "instances": [reference(saved["instance"])], "max_steps": 10,
            "policy_seed": 42, "capture": False}
        yield service, manager, client, resources, request, execution, fixed
        service.close()
        manager.compute_lock.close()
        manager.store.db.close()


def test_freeze_and_queue_preserve_physical_seed_distinct_from_policy_rng(setup):
    service, manager, client, _, request, _, _ = setup
    options = client.get("/api/resource-evaluation/options").json()
    assert options["instances"][0]["seed_text"] == str(2**63-1)
    assert options["models"][0]["id"] == "registered"
    response = client.post("/api/resource-evaluation/plans", json=request, headers={"Idempotency-Key": "freeze"})
    assert response.status_code == 201, response.text
    plan = response.json()
    assert plan["status"] == "READY" and plan["planned_episodes"] == 1
    assert plan["official_benchmark_score"] is False and "_members" not in plan
    assert plan["transfer_profile"]["timing"]["native_control_period_seconds"] == .02
    assert plan["transfer_profile"]["timing"]["execution_horizon"] == 5
    assert client.post("/api/resource-evaluation/plans", json=request, headers={"Idempotency-Key": "freeze"}).json()["id"] == plan["id"]
    assert client.post("/api/resource-evaluation/plans", json={**request, "policy_seed": 3}, headers={"Idempotency-Key": "freeze"}).status_code == 409
    batch = service.execute_plan(plan["id"], "execute")
    assert client.get(f"/api/resource-evaluation/plans/{plan['id']}").json()["batch_id"] == batch["id"]
    assert client.get(f"/api/resource-evaluation/batches/{batch['id']}").json()["source_kind"] == "qualified_composed_instances"
    assert service.execute_plan(plan["id"])["run_ids"] == batch["run_ids"]
    run = manager.store.get(batch["run_ids"][0], private=True)
    assert run["benchmark_id"] == "custom" and run["seed"] == 42 and run["source_kind"] == "qualified_composed_instances"
    binding = run["execution_binding"]
    assert binding["resource_binding"]["instances"][0]["snapshot"]["seed"] == 2**63-1
    assert binding["policy"]["protocol"]["kind"] == "CUSTOM_EXPERIMENTAL_TRANSFER"
    assert "integration_plan" not in binding["policy"]
    assert manager.queue.get_nowait() == run["id"]


def test_invalid_or_unqualified_inputs_never_schedule(setup):
    service, manager, client, resources, request, _, _ = setup
    for changes in ({"instances": request["instances"]*2}, {"policy_seed": 2**31}, {"instruction_text": " "}):
        assert client.post("/api/resource-evaluation/plans", json={**request, **changes}).status_code == 422
    copied = resources.copy(request["instances"][0]["resource_id"], "Unqualified copied instance")
    assert client.post("/api/resource-evaluation/plans", json={**request, "instances": [reference(copied)]}).status_code == 409
    assert client.post("/api/resource-evaluation/plans", json={**request, "max_steps": 11}).status_code == 422
    assert not manager.store.list()


def test_identity_or_pin_drift_is_rejected_before_atomic_batch_creation(setup):
    service, manager, _, _, request, execution, fixed = setup
    plan = service.create_plan(request)
    fixed["weights_sha256"] = "d"*64
    with pytest.raises(HTTPException, match="模型身份"):
        service.execute_plan(plan["id"])
    fixed["weights_sha256"] = "b"*64
    execution["python_version"] = "changed"
    with pytest.raises(HTTPException, match="原生环境"):
        service.execute_plan(plan["id"])
    execution["python_version"] = sys.version.split()[0]
    service.bindings.release("plan", plan["id"])
    with pytest.raises(HTTPException, match="保护引用"):
        service.execute_plan(plan["id"])
    assert not manager.store.list() and manager.queue.empty()


def test_cancel_delete_archive_and_restart_keep_denominator_and_release_only_owned_pins(setup):
    service, manager, _, resources, request, _, _ = setup
    plan = service.create_plan(request)
    batch = service.execute_plan(plan["id"])
    run_id = batch["run_ids"][0]
    with pytest.raises(HTTPException, match="活动运行"):
        service.archive(plan["id"])
    service.cancel(batch["id"])
    assert service.batch(batch["id"])["success_rate"] is None
    manager.delete(run_id)
    missing = service.batch(batch["id"])
    assert missing["planned_tasks"] == missing["requested_tasks"] == missing["deleted_tasks"] == 1
    assert not missing["results_complete"] and missing["success_rate"] is None
    with service.bindings.repo.lock:
        owners = list(service.bindings.repo.db.execute("SELECT owner_kind FROM resource_external_references WHERE owner_kind LIKE 'resource_evaluation_%'"))
    assert [row[0] for row in owners] == ["resource_evaluation_plan"]
    assert service.archive(plan["id"])["archived"]
    with pytest.raises(HTTPException, match="归档"):
        service.resume(plan["id"])
    assert not resources.incoming(request["instances"][0]["resource_id"])["external_items"]


def test_resume_replaces_only_error_cases_and_keeps_completed_physical_failure(setup):
    service, manager, _, _, request, _, _ = setup
    plan = service.create_plan(request)
    batch = service.execute_plan(plan["id"])
    first = batch["run_ids"][0]
    manager.store.update(first, status="failed", error="policy process stopped")
    retried = service.resume(plan["id"])
    second = retried["run_ids"][0]
    assert first != second and retried["cases"][0]["attempts"] == [first, second]
    assert retried["planned_tasks"] == 1
    manager.store.update(second, status="succeeded", result={"episodes": [{"success": False, "outcome": "TASK_FAILURE"}]})
    complete = service.batch(batch["id"])
    assert complete["success_rate"] == 0 and complete["results_complete"]
    assert service.resume(plan["id"])["run_ids"] == [second]


def test_private_staging_has_independent_bytes_and_durable_cleanup(setup):
    service, manager, _, _, request, _, _ = setup
    plan = service.create_plan(request)
    batch = service.execute_plan(plan["id"])
    run = manager.store.get(batch["run_ids"][0], private=True)
    binding = run["execution_binding"]["resource_binding"]
    with service.bindings.leases.prepare(binding, run["id"]) as lease:
        root = Path(lease["directory"])
        for item in binding["files"]:
            staged = root / item["path"]
            assert hashlib.sha256(staged.read_bytes()).hexdigest() == item["sha256"]
            assert staged.stat().st_mode & 0o222 == 0
        assert lease["pass_fds"]
    assert not root.exists()
    with service.bindings.repo.lock:
        row = service.bindings.repo.db.execute("SELECT document FROM asset_inspections WHERE id=?", ("rein-"+run["id"],)).fetchone()
    assert json.loads(row[0])["staging_cleanup"]["status"] == "completed"


def test_private_staging_stays_pinned_until_worker_reclamation_is_confirmed(setup):
    service,manager,_,_,request,_,_=setup
    run_id=service.execute_plan(service.create_plan(request)['id'])['run_ids'][0]
    binding=manager.store.get(run_id,private=True)['execution_binding']['resource_binding']
    try:
        with pytest.raises(HTTPException,match='暂存目录无法安全清理'):
            with service.bindings.leases.prepare(binding,run_id) as lease:
                root=Path(lease['directory'])
                with manager.proc_lock:
                    manager.processes[run_id]=object()  # A failed reap keeps this tracked.
                raise RuntimeError('controlled process reclamation failure')
        assert root.is_dir() and list(root.rglob('*'))
        with service.bindings.repo.lock:
            report=json.loads(service.bindings.repo.db.execute(
                'SELECT document FROM asset_inspections WHERE id=?',('rein-'+run_id,)).fetchone()[0])
            assert service.bindings.repo.db.execute(
                'SELECT 1 FROM resource_external_references WHERE owner_kind=? AND owner_id=?',
                ('asset_inspection','rein-'+run_id)).fetchone()
        assert report['status']=='failed' and report['staging_cleanup']['status']=='retained'
    finally:
        with manager.proc_lock:
            manager.processes.pop(run_id,None)
    with service.bindings.leases._gate():
        pass  # Once the group is reaped, normal recovery retires its scratch and pins.
    assert not root.exists()
    with service.bindings.repo.lock:
        assert not service.bindings.repo.db.execute(
            'SELECT 1 FROM resource_external_references WHERE owner_kind=? AND owner_id=?',
            ('asset_inspection','rein-'+run_id)).fetchone()


def test_manager_uses_same_compute_lock_and_policy_session_for_resource_case(setup, monkeypatch):
    service, manager, _, _, request, _, _ = setup
    plan = service.create_plan(request)
    run_id = service.execute_plan(plan["id"])["run_ids"][0]
    calls = []
    @contextmanager
    def policy(identifier):
        assert manager.compute_lock.snapshot()["active_count"]
        calls.append(("policy", identifier))
        yield "private-policy.json"
    monkeypatch.setattr(manager, "policy_session", policy)
    monkeypatch.setattr(service, "prepare_run", lambda identifier: calls.append(("prepare", identifier)))
    monkeypatch.setattr(service, "execute_environment", lambda identifier, config: calls.append(("execute", identifier, config)))
    manager.execute(run_id)
    assert calls == [("prepare", run_id), ("policy", run_id), ("execute", run_id, "private-policy.json")]
    assert not manager.compute_lock.snapshot()["active_count"]


def evidence(service, manager, request, directory, *, failed=False):
    plan = service.create_plan(request)
    run_id = service.execute_plan(plan["id"])["run_ids"][0]
    run = manager.store.get(run_id, private=True)
    binding = run["execution_binding"]
    item = binding["resource_binding"]["instances"][0]
    directory.mkdir()
    rows = []
    predicate = {"checks": {key: False for key in ("near_goal", "displaced_toward_goal", "height_preserved", "low_velocity", "physically_supported", "robot_contact_observed")},
        "required_consecutive_success_steps": 5, "consecutive_success_steps": 0}
    for index in range(1, 1 if failed else request["max_steps"] + 1):
        rows.append({"step": index, "inference_seq": index, "prediction_horizon": 10, "execution_horizon": 5,
            "chunk_offset": (index-1) % 5, "chunk_id": "chunk-"+str((index-1)//5), "observation_payload_sha256": "1"*64,
            "raw_action": [0.]*7, "applied": {"joint_position_targets_rad": [0.]*7,
                "auxiliary_controls": {"actuator8": 0.}, "gripper_masked_source_value": 0.},
            "physics_steps": index*10, "simulation_time_seconds": index*.02,
            "real_forward_for_this_action": (index-1) % 5 == 0, "success": False, "predicate": predicate})
    raw = b"".join((json.dumps(row)+"\n").encode() for row in rows)
    (directory / "policy-actions.jsonl").write_bytes(raw)
    episode = {"case_id": run["resource_case_id"], "instance_version_id": run["resource_case_id"],
        "seed": item["instance"]["data"]["seed"], "policy_seed": run["seed"], "success": False,
        "control_steps": len(rows), "initial_snapshot_sha256": item["snapshot"]["sha256"],
        "snapshot_restored_exactly": True, "predicate": predicate, "images": {},
        "termination": "policy_error" if failed else "time_limit", "error": {"type": "FakePolicyError", "detail": "test"} if failed else None,
        "trace": {"path": "policy-actions.jsonl", "size_bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "rows": len(rows)}}
    provenance = {key: binding["policy"][key] for key in ("model_id", "model_manifest_sha256", "weights_sha256")}
    provenance.update(policy_epoch=run["_policy_epoch"], resource_binding_identity_sha256=binding["resource_binding"]["identity_sha256"])
    result = {"schema_version": "composed-model-evaluation-result.v1", "execution_status": "failed" if failed else "completed",
        "success": False, "official_benchmark_score": False,
        "runtime_identity": binding["resource_binding"]["evaluation_runtime_identity"],
        "contract_sha256": binding["frozen_contract"]["sha256"], "provenance": provenance, "episodes": [episode]}
    result["summary"] = {"episodes": 1, "successes": 0, "control_steps": len(rows), "execution_status": result["execution_status"]}
    result["resource_evaluation"] = {"success": False, "termination": episode["termination"], "control_steps": len(rows),
        "official_benchmark_score": False, "transfer_profile": binding["frozen_contract"], "provenance": deepcopy(provenance),
        "instance_version_id": run["resource_case_id"], "snapshot_sha256": item["snapshot"]["sha256"],
        "seed": item["instance"]["data"]["seed"], "policy_seed": run["seed"], "predicate": predicate,
        "outcome": "EXECUTION_ERROR" if failed else "TASK_FAILURE", "renders": {}}
    return result, run


def test_result_requires_actual_trace_fixed_case_model_and_failure_classification(setup, tmp_path):
    service, manager, _, _, request, _, _ = setup
    directory = tmp_path / "result-fixture"
    result, run = evidence(service, manager, request, directory)
    valid = service.validate_result(deepcopy(result), run, directory)
    assert valid["episodes"][0]["outcome"] == "TASK_FAILURE"
    assert valid["summary"]["success_rate"] == 0 and valid["provenance"]["official_benchmark_score"] is False
    for field, value in (("case_id", "wrong"), ("initial_snapshot_sha256", "0"*64), ("success", True)):
        forged = deepcopy(result)
        forged["episodes"][0][field] = value
        with pytest.raises(RuntimeError):
            service.validate_result(forged, run, directory)
    forged = deepcopy(result)
    forged["provenance"]["weights_sha256"] = "0"*64
    with pytest.raises(RuntimeError, match="模型"):
        service.validate_result(forged, run, directory)
    forged = deepcopy(result)
    forged["resource_evaluation"]["success"] = True
    with pytest.raises(RuntimeError, match="界面"):
        service.validate_result(forged, run, directory)
    path = directory / "policy-actions.jsonl"
    rows = path.read_text().splitlines()
    row = json.loads(rows[0]); row["applied"]["gripper_masked_source_value"] = 1
    rows[0] = json.dumps(row)
    raw = ("\n".join(rows)+"\n").encode(); path.write_bytes(raw)
    forged = deepcopy(result)
    forged["episodes"][0]["trace"].update(sha256=hashlib.sha256(raw).hexdigest(), size_bytes=len(raw))
    with pytest.raises(RuntimeError, match="夹爪"):
        service.validate_result(forged, run, directory)
    failed_directory = tmp_path / "policy-error-fixture"
    failed, run = evidence(service, manager, request, failed_directory, failed=True)
    checked = service.validate_result(failed, run, failed_directory)
    assert checked["episodes"][0]["outcome"] == "POLICY_ERROR" and checked["summary"]["success_rate"] is None


def test_restart_interrupts_pending_cases_without_losing_plans_or_retry_history(setup):
    service, manager, _, _, request, _, _ = setup
    plan = service.create_plan(request)
    first = service.execute_plan(plan["id"])
    manager.store.recover()
    interrupted = service.batch(first["id"])
    assert interrupted["status"] == "failed" and interrupted["success_rate"] is None
    resumed = service.resume(plan["id"])
    assert resumed["planned_tasks"] == 1 and len(resumed["cases"][0]["attempts"]) == 2
    assert service.get_plan(plan["id"])["batch_id"] == first["id"]


def test_policy_startup_cancellation_remains_cancelled_after_dispatch_exception(setup, monkeypatch):
    service, manager, _, _, request, _, _ = setup
    plan = service.create_plan(request)
    run_id = service.execute_plan(plan["id"])["run_ids"][0]
    @contextmanager
    def interrupted(identifier):
        manager.cancel(identifier)
        raise RuntimeError("Policy process stopped during startup")
        yield  # pragma: no cover
    monkeypatch.setattr(manager, "policy_session", interrupted)
    manager._dispatch_run(run_id)
    assert manager.store.get(run_id)["status"] == "cancelled" and run_id not in manager.executing


def test_cancellation_during_result_validation_cannot_publish_success(setup, tmp_path, monkeypatch):
    service, manager, _, _, request, _, _ = setup
    fixture_dir = tmp_path / "cancel-result-fixture"
    result, run = evidence(service, manager, request, fixture_dir)
    directory = manager.directory / "runs" / run["id"]
    directory.mkdir(parents=True)
    (directory / "policy-actions.jsonl").write_bytes((fixture_dir / "policy-actions.jsonl").read_bytes())
    (directory / "result.json").write_text(json.dumps(result))
    policy = directory / "policy-client-private.json"
    policy.write_text("{}")
    class DoneProcess:
        returncode = 0
        def poll(self): return 0
        def wait(self, **kwargs): return 0
    monkeypatch.setattr("local_platform.resource_evaluation.service.SupervisedProcess", lambda *args, **kwargs: DoneProcess())
    monkeypatch.setattr(manager, "terminate", lambda process: None)
    validate = service.validate_result
    def cancelling_result(result, selected, output):
        checked = validate(result, selected, output)
        manager.cancel(selected["id"])
        return checked
    monkeypatch.setattr(service, "validate_result", cancelling_result)
    service.execute_environment(run["id"], policy)
    after = manager.store.get(run["id"])
    assert after["status"] == "cancelled" and after["result"] is None
    request_path = directory / "request-private.json"
    assert request_path.stat().st_mode & 0o777 == 0o600, "worker request embeds the policy bearer token"
    assert run["id"] not in manager.processes


def test_options_only_offer_ready_supported_public_single_arm_models(setup, monkeypatch):
    _, manager, client, _, _, _, _ = setup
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
    response = client.get("/api/resource-evaluation/options")
    assert response.status_code == 200, response.text
    expected = {f"{kind}-{algorithm}" for algorithm in algorithms for kind in ("vision_language_action",)}
    assert {model["id"] for model in response.json()["models"]} == expected


def test_family_ignores_resource_aliases_but_not_physical_state(setup):
    from local_platform.resource_evaluation.bindings import source_family
    service, _, _, _, request, _, _ = setup
    item = service.bindings.freeze(request['instances'], service.bindings.runtime())['instances'][0]
    alias = deepcopy(item)
    for node in alias['nodes']:
        node['asset']['resource_id'] = 'resource-alias'
        node['asset']['version_id'] = 'version-alias'
    alias['instance']['version_id'] = 'other-version'
    alias['snapshot']['seed'] = 3
    alias['snapshot']['runtime_identity_sha256'] = '9' * 64
    assert source_family(alias) == source_family(item)
    alias['snapshot']['values'][1] += .01
    assert source_family(alias) != source_family(item)
