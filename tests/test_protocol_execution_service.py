"""Fabricated lifecycle evidence; these tests make no native/model quality claim."""
from copy import deepcopy
import json
import sys

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_protocols import get_protocol, digest
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.protocol_execution.api import mount_protocol_execution_api
from local_platform.protocol_execution.bindings import SUPPORTED_PROTOCOL, ProtocolExecutionBindings
from local_platform.protocol_execution.contract import REFERENCE_PROFILE, SUPPORTED_PROTOCOLS, configuration_conditions
from local_platform.protocol_execution.service import ProtocolExecutionService
from local_platform.server import Manager


@pytest.fixture
def setup(tmp_path, monkeypatch):
    manager = Manager(tmp_path)
    manager.compute_lock.start()
    plans = ProtocolPlanService(tmp_path)
    service = ProtocolExecutionService(manager, plans)
    manager.protocol_execution = service
    model = {"id": "registered", "name": "Fabricated lifecycle fixture", "algorithm": "pi05-libero",
             "model_kind": "vision_language_action", "status": "READY"}
    manager.models._save("models", model)
    fixed = {"model_id": model["id"], "model_manifest_sha256": "a"*64, "weights_sha256": "b"*64,
             "runtime": {"python": sys.executable}, "protocol": {}, "protocol_sha256": "c"*64}
    monkeypatch.setattr(manager.models, "evaluation_binding", lambda *_: deepcopy(fixed))
    runtime = {"python": sys.executable, "python_version": "fixture", "versions": {},
               "source_path": str(tmp_path), "runtime_identity": {"fixture_only": True}, "task_availability": {}}
    monkeypatch.setattr(service.bindings, "runtime", lambda: deepcopy(runtime))
    monkeypatch.setattr(service.bindings, "source_reasons", lambda *_: [])
    monkeypatch.setattr(service.bindings, "configuration_reasons", lambda *_: [])
    app = FastAPI()
    mount_protocol_execution_api(app, service)
    protocol = get_protocol(SUPPORTED_PROTOCOL)
    record = plans.create({"name": "two saved states", "selection": {"protocol_id": protocol["id"],
        "expected_sha256": protocol["sha256"], "configuration_ids": [protocol["configurations"][0]["id"]],
        "overrides": {"initial_state_indices": [7, 19], "max_steps": 2, "eval_seeds": [81]}}})
    with TestClient(app) as client:
        yield service, manager, plans, client, {"plan_id": record["id"], "model_id": model["id"], "capture": False}, runtime, fixed
    manager.compute_lock.close()
    manager.store.db.close()
    manager.models.db.close()


def cases(service, identifier):
    return service.cases(identifier)["items"]


def complete(manager, case, *, success=False, large=False):
    result = {"execution_status": "completed", "success": success, "case_id": case["case_id"],
              "episodes": [{"outcome": "SUCCESS" if success else "TASK_FAILURE", "success": success, "steps": 2}]}
    if large:
        result["large_camera_data"] = "x" * 10000
    manager.store.update(case["run_id"], status="succeeded", result=result, finished_at="fixture-finished")
    return result


@pytest.mark.parametrize("profile", [REFERENCE_PROFILE, SUPPORTED_PROTOCOL])
def test_real_source_inspection_uses_only_declared_protocol_roots(tmp_path, profile):
    """The real catalog inspector rejects a superfluous platform root on reference."""
    protocol = get_protocol(profile)
    reasons = ProtocolExecutionBindings.source_reasons({"plan": {"protocol": protocol}}, {"source_path": str(tmp_path)})
    expected_missing = [item["path"] for source in protocol["sources"] if source["id"] == "libero" for item in source["files"]]
    assert len(reasons) == len(expected_missing)
    assert all(any(path in reason and "missing_file" in reason for reason in reasons) for path in expected_missing)


def test_execution_options_offer_only_current_platform_and_reference_protocols(setup):
    service, _, _, _, _, _, _ = setup
    assert set(SUPPORTED_PROTOCOLS) == {REFERENCE_PROFILE, "libero-full130-platform-adapter.v2", "libero-benchmark-default.v1"}
    assert service.options()["supported_protocol_ids"] == list(SUPPORTED_PROTOCOLS)
    with pytest.raises(ValueError, match="pinned LIBERO"):
        configuration_conditions("libero-full130-platform-adapter.v1")


@pytest.mark.parametrize("payload,mode", [({}, "preview"), ({"capture": False}, "none"),
    ({"capture_mode": "none"}, "none"), ({"capture_mode": "preview"}, "preview"),
    ({"capture_mode": "video"}, "video")])
def test_capture_choice_is_frozen_in_api_and_queued_run(setup, payload, mode):
    service, manager, _, client, request, _, _ = setup
    request.pop("capture")
    response = client.post("/api/protocol-executions", json={**request, **payload})
    assert response.status_code == 201, response.text
    value = response.json()
    assert value["capture_mode"] == mode and value["capture"] == (mode != "none")
    service.execute(value["id"])
    for case in cases(service, value["id"]):
        assert manager.store.get(case["run_id"])["capture_mode"] == mode


@pytest.mark.parametrize("payload", [{"capture": False, "capture_mode": "video"},
    {"capture": True, "capture_mode": "none"}, {"capture_mode": "gif"}, {"capture_mode": []}])
def test_capture_rejects_ambiguous_or_unknown_api_choices(setup, payload):
    _, _, _, client, request, _, _ = setup
    assert client.post("/api/protocol-executions/preview", json={**request, **payload}).status_code == 422


def test_video_requires_a_new_idempotency_identity(setup):
    service, _, _, _, request, _, _ = setup
    request["capture"] = True
    old = service.create(request, "preview")
    assert service.create({**request, "capture_mode": "preview"}, "preview")["id"] == old["id"]
    with pytest.raises(HTTPException, match="幂等键"):
        service.create({**request, "capture_mode": "video"}, "preview")
    assert service.create({**request, "capture_mode": "video"})["id"] != old["id"]


def test_video_worker_receives_frozen_choice_and_existing_encoder(setup, tmp_path, monkeypatch):
    import imageio_ffmpeg
    encoder_path = imageio_ffmpeg.get_ffmpeg_exe()
    from pathlib import Path
    from local_platform.protocol_execution import service as implementation
    service, manager, _, _, request, _, _ = setup
    value = service.create({**request, "capture": True, "capture_mode": "video"})
    service.execute(value["id"])
    run = manager.store.get(cases(service, value["id"])[0]["run_id"], private=True)
    config = tmp_path / "isolated-policy.json"
    config.write_text("{}")
    received = {}
    def launch(argv, **kwargs):
        received.update(argv=argv, env=kwargs["env"])
        raise RuntimeError("test stops before launching a native process")
    monkeypatch.setattr(implementation.subprocess, "Popen", launch)
    with pytest.raises(RuntimeError, match="test stops"):
        service.execute_environment(run["id"], config)
    encoder = Path(received["env"]["SIM_PLATFORM_FFMPEG"])
    assert encoder.is_absolute() and encoder.is_file()
    assert str(encoder) == encoder_path
    frozen_request = json.loads((manager.directory / "runs" / run["id"] / "request-private.json").read_text())
    assert frozen_request["capture_mode"] == "video" and frozen_request["capture"] is True


def test_freeze_exact_case_set_and_idempotent_queue(setup):
    service, manager, plans, client, request, _, _ = setup
    before = plans.get(request["plan_id"], full=True)
    created = client.post("/api/protocol-executions", json=request, headers={"Idempotency-Key": "freeze"})
    assert created.status_code == 201, created.text
    value = created.json()
    assert value["status"] == "READY" and value["requested_cases"] == 2
    assert value["denominators"]["protocol_expected_cases"] == 6500
    assert value["denominators"]["reference_selected_cases"] == 50
    assert value["official_benchmark_score"] is False
    assert client.post("/api/protocol-executions", json=request).json()["id"] == value["id"]
    assert client.post("/api/protocol-executions", json={**request, "capture": True}, headers={"Idempotency-Key": "freeze"}).status_code == 409
    value = service.execute(value["id"])
    frozen_cases = cases(service, value["id"])
    assert [item["case_id"] for item in frozen_cases] == [item["case_id"] for item in before["plan"]["cases"]]
    assert [item["scenario"]["init_state_index"] for item in frozen_cases] == [7, 19]
    assert [item["policy_seed"] for item in frozen_cases] == [81, 82]
    assert manager.queue.qsize() == 2
    assert service.execute(value["id"]) == value
    assert manager.queue.qsize() == 2
    for case in frozen_cases:
        run = manager.store.get(case["run_id"], private=True)
        assert run["source_kind"] == "protocol_cases" and run["episodes"] == 1
        assert run["init_state_index"] == case["scenario"]["init_state_index"]
        assert run["seed"] == case["policy_seed"] and run["max_steps"] == 2
        assert "cases" not in run["execution_binding"] and "plan" not in run["execution_binding"]
        assert len(json.dumps(run)) < 30000
        service.prepare_run(run["id"])
    assert plans.get(request["plan_id"], full=True) == before
    assert client.get("/api/protocol-executions/options", params={"plan_id": request["plan_id"]}).json()["executions"][0]["id"] == value["id"]


@pytest.mark.parametrize("profile", [SUPPORTED_PROTOCOL, REFERENCE_PROFILE])
def test_external_descriptor_survives_create_execute_and_case_binding(setup, monkeypatch, profile):
    from local_platform.integration.external_bindings import descriptor_digest
    service, manager, plans, client, request, _, _ = setup
    descriptor = {"schema_version": "external-policy-model.v1", "algorithm": "pi05-libero",
        "release_id": "synthetic-provider-release-2", "weights_sha256": "b" * 64,
        "input_profile": "robot-observation-v1", "output_profile": "robot-action-v1",
        "prediction_horizon": 4, "execution_horizon": 2, "targets": ["libero-panda-osc-v1"],
        "weights_attestation": "provider_declared"}
    model = {"id": "mv_synthetic_protocol_fixture", "model_kind": "external_policy_v2", "status": "READY",
             "algorithm": descriptor["algorithm"], "descriptor": descriptor, "content_sha256": descriptor_digest(descriptor)}
    manager.models._save("models", model)
    fixed = {"model_id": model["id"], "model_manifest_sha256": model["content_sha256"],
             "weights_sha256": descriptor["weights_sha256"], "runtime": {"deployment": "synthetic-service"},
             "protocol": {}, "protocol_sha256": "c" * 64}
    monkeypatch.setattr(manager.models, "evaluation_binding", lambda *_: deepcopy(fixed))
    protocol = get_protocol(profile)
    saved = plans.create({"name": "external protocol fixture", "selection": {"protocol_id": profile,
        "expected_sha256": protocol["sha256"], "configuration_ids": [protocol["configurations"][0]["id"]],
        "overrides": {"initial_state_indices": [7, 19], "max_steps": 2, "eval_seeds": [81]}}})
    response = client.post("/api/protocol-executions", json={**request, "plan_id": saved["id"], "model_id": model["id"]})
    assert response.status_code == 201, response.text
    value = response.json()
    assert value["status"] == "READY" and value["runnable_cases"] == 2
    frozen, _ = service._load(value["id"])
    assert frozen["model"]["descriptor"] == descriptor
    assert frozen["model"]["content_sha256"] == model["content_sha256"]
    # This reaches the real _new_run -> policy -> physical binding path.
    service.execute(value["id"])
    assert manager.queue.qsize() == 2
    for case in cases(service, value["id"]):
        run = manager.store.get(case["run_id"], private=True)
        binding = run["execution_binding"]["policy"]
        integration = binding["integration_plan"]
        assert integration["schema_version"] == "physical-policy-binding.v1"
        assert integration["model_descriptor"] == descriptor
        assert integration["model_descriptor_sha256"] == model["content_sha256"]
        assert integration["release_id"] == descriptor["release_id"]
        assert binding["protocol"]["protocol_execution"]["profile_id"] == profile
        assert run["model_id"] == model["id"]
        service.prepare_run(run["id"])


@pytest.mark.parametrize("explicit_none", [False, True])
def test_pre_seed_idempotency_keys_read_old_bindings_without_reauthorizing_execution(setup, explicit_none):
    service, manager, plans, _, request, _, _ = setup
    value = service.create(request, "before-reference-seeds")
    old, _ = service._load(value["id"])
    old["request"].pop("reference_seed")
    old["request"].pop("capture_mode")
    old.pop("capture_mode")
    old.pop("case_admission")
    old["implementation_sha256"] = "0" * 64
    with service.store.lock, service.store.db:
        service.store.db.execute("UPDATE protocol_executions SET document=?,sha256=?,identity_sha256=? WHERE id=?",
            (json.dumps(old), digest(old), digest({key: item for key, item in old.items() if key not in {"id", "created_at"}}), old["id"]))
        service.store.db.execute("UPDATE protocol_execution_keys SET request_sha256=? WHERE key=?",
            (digest(request), "before-reference-seeds"))
    replay = {**request, **({"reference_seed": None} if explicit_none else {})}
    assert service.create(replay, "before-reference-seeds")["id"] == old["id"]
    assert service.get(old["id"])["capture_mode"] == "none"
    assert len(cases(service, old["id"])) == 2
    with pytest.raises(HTTPException, match="身份"):
        service.execute(old["id"])
    for changed in ({"capture": True}, {"reference_seed": 81}):
        with pytest.raises(HTTPException, match="幂等键"):
            service.create({**request, **changed}, "before-reference-seeds")
    plans.archive(request["plan_id"], True)
    assert service.create(replay, "before-reference-seeds")["id"] == old["id"]
    assert not manager.store.list()


def test_restart_resume_retries_execution_failure_only_and_preserves_attempts(setup):
    service, manager, plans, _, request, _, _ = setup
    value = service.create(request)
    service.execute(value["id"])
    first, interrupted = cases(service, value["id"])
    complete(manager, first, success=False)
    manager.store.update(interrupted["run_id"], status="running")
    manager.store.recover()
    assert service.get(value["id"])["counts"] == {"succeeded": 1, "failed": 1, "cancelled": 0, "queued": 0, "running": 0}
    restarted = ProtocolExecutionService(manager, plans)
    restarted.bindings = service.bindings
    resumed = restarted.resume(value["id"])
    first_after, retried = cases(restarted, value["id"])
    assert first_after["run_id"] == first["run_id"] and len(first_after["attempts"]) == 1
    assert retried["run_id"] != interrupted["run_id"] and len(retried["attempts"]) == 2
    assert retried["attempts"][0]["status"] == "failed"
    assert resumed["progress"]["denominator"] == 2
    complete(manager, retried, success=True)
    finished = restarted.get(value["id"])
    assert finished["results_complete"] and finished["progress"]["success_rate"] == .5
    assert restarted.resume(value["id"]) == finished


def test_deleted_run_keeps_original_case_denominator_and_result(setup):
    service, manager, _, client, request, _, _ = setup
    value = service.create(request)
    service.execute(value["id"])
    first, second = cases(service, value["id"])
    expected = complete(manager, first, success=True, large=True)
    complete(manager, second, success=False)
    manager.delete(first["run_id"])
    page = cases(service, value["id"])
    assert page[0]["run_deleted"] and page[0]["status"] == "succeeded"
    assert "large_camera_data" not in page[0]["result"]
    detail = client.get(f"/api/protocol-executions/{value['id']}/cases/{first['case_id']}").json()
    assert detail["result"] == expected and not detail["run_artifacts_available"]
    assert service.get(value["id"])["progress"] == {"completed_cases": 2, "finished_cases": 2, "successes": 1,
        "denominator": 2, "coverage": 1., "success_rate": .5}
    assert service.resume(value["id"])["counts"]["succeeded"] == 2


def test_cancel_terminal_barrier_and_cleanup_prevent_duplicate_resume(setup):
    service, manager, _, _, request, _, _ = setup
    value = service.create(request)
    service.execute(value["id"])
    initial = cases(service, value["id"])
    service.cancel(value["id"])
    manager.store.update(initial[0]["run_id"], status="succeeded", result={"forged_late": True})
    assert cases(service, value["id"])[0]["status"] == "cancelled"
    manager.executing.add(initial[0]["run_id"])
    with pytest.raises(HTTPException, match="清理"):
        service.resume(value["id"])
    manager.executing.clear()
    service.resume(value["id"])
    assert all(len(case["attempts"]) == 2 for case in cases(service, value["id"]))
    with pytest.raises(HTTPException, match="清理"):
        service.resume(value["id"])


@pytest.mark.parametrize("identity", ["model", "runtime", "implementation"])
def test_identity_drift_rejected_before_new_runs_or_resume(setup, monkeypatch, identity):
    service, manager, _, _, request, runtime, fixed = setup
    value = service.create(request)
    service.execute(value["id"])
    service.cancel(value["id"])
    if identity == "model":
        fixed["weights_sha256"] = "d"*64
    elif identity == "runtime":
        runtime["python_version"] = "changed"
    else:
        monkeypatch.setattr("local_platform.protocol_execution.service.implementation_identity", lambda: "d"*64)
    with pytest.raises(HTTPException, match="身份"):
        service.resume(value["id"])
    assert len(manager.store.list()) == 2
    with pytest.raises(HTTPException, match="身份"):
        service.prepare_run(cases(service, value["id"])[0]["run_id"])


def test_blocked_case_stays_in_denominator_and_cannot_be_scheduled(setup, monkeypatch):
    service, manager, _, _, request, _, _ = setup
    monkeypatch.setattr(service.bindings, "configuration_reasons", lambda *_: ["missing saved state file"])
    value = service.create(request)
    assert value["blocked_cases"] == value["requested_cases"] == 2 and value["status"] == "BLOCKED"
    assert not value["execution_available"]
    with pytest.raises(HTTPException, match="分母"):
        service.execute(value["id"])
    assert not manager.store.list() and len(cases(service, value["id"])) == 2


def test_unbound_reference_and_unknown_controller_remain_blocked(setup):
    service, _, plans, _, request, runtime, _ = setup
    protocol = get_protocol("libero-full130-reference.v1")
    record = plans.create({"name": "reference", "selection": {"protocol_id": protocol["id"],
        "expected_sha256": protocol["sha256"], "configuration_ids": [protocol["configurations"][0]["id"]],
        "overrides": {"episodes": 2}}})
    value = service.create({**request, "plan_id": record["id"]})
    assert value["status"] == "BLOCKED" and value["blocked_cases"] == 2
    config = deepcopy(plans.get(request["plan_id"], full=True)["plan"]["configurations"][0])
    runtime["task_availability"][config["task_id"]] = {"available": True}
    for key, changed in (("controller", "UNKNOWN"), ("robot_id", "Unknown"), ("warmup_steps", 5), ("max_time_seconds", 3)):
        bad = dict(config, **{key: changed})
        assert any(key in reason for reason in ProtocolExecutionBindings.configuration_reasons(bad, runtime))


@pytest.mark.parametrize("scope,classification,count", [("complete", "complete", 6500), ("subset", "official_subset", 50), ("custom", "custom", 2)])
def test_reference_seed_binding_preserves_plan_scope_and_denominators(setup, scope, classification, count):
    service, manager, plans, client, request, _, _ = setup
    protocol = get_protocol(REFERENCE_PROFILE)
    selection = {"protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}
    if scope != "complete":
        selection["configuration_ids"] = [protocol["configurations"][0]["id"]]
    if scope == "custom":
        selection["overrides"] = {"initial_state_indices": [7, 19], "max_steps": 2}
    record = plans.create({"name": "reference " + scope, "selection": selection})
    original = plans.get(record["id"], full=True)
    bound_request = {**request, "plan_id": record["id"], "reference_seed": 81}
    value = service.create(bound_request, "reference-binding")
    assert value["status"] == "READY" and value["runnable_cases"] == count
    assert value["classification"] == classification and value["reference_seed"] == 81
    assert value["denominators"]["protocol_expected_cases"] == 6500
    assert value["effective_case_denominator"] == count and value["official_benchmark_score"] is False
    assert service.create(bound_request)["id"] == value["id"]
    assert client.post("/api/protocol-executions", json={**bound_request, "reference_seed": 82},
                       headers={"Idempotency-Key": "reference-binding"}).status_code == 409
    frozen, _ = service._load(value["id"])
    for case in (frozen["plan"]["cases"][0], frozen["plan"]["cases"][-1]):
        run = service._new_run(frozen, case)
        assert run["seed"] == 81 and case["policy_seed"] is None
        policy = run["execution_binding"]["policy"]["protocol"]
        assert policy["warmup_steps"] == 5 and policy["warmup_action"] == [0.] * 7
        assert policy["max_steps"] == (2 if scope == "custom" else 600)
    assert cases(service, value["id"])[0]["execution_seed_binding"]["policy_seed"] == 81
    assert plans.get(record["id"], full=True) == original and not manager.store.list()


def test_reference_explicit_eval_seed_and_conflict_keep_every_case(setup):
    service, manager, plans, _, request, _, _ = setup
    protocol = get_protocol(REFERENCE_PROFILE)
    record = plans.create({"name": "explicit seeds", "selection": {"protocol_id": protocol["id"],
        "expected_sha256": protocol["sha256"], "configuration_ids": [protocol["configurations"][0]["id"]],
        "overrides": {"initial_state_indices": [7, 19], "eval_seeds": [81, 82]}}})
    selected = {**request, "plan_id": record["id"]}
    value = service.create(selected)
    assert value["runnable_cases"] == 4 and value["blocked_cases"] == 0
    assert [case["execution_seed_binding"]["policy_seed"] for case in cases(service, value["id"])] == [81, 81, 82, 82]
    conflicting = service.create({**selected, "reference_seed": 81})
    assert conflicting["requested_cases"] == conflicting["effective_case_denominator"] == 4
    assert conflicting["runnable_cases"] == conflicting["blocked_cases"] == 2
    assert "conflicts" in " ".join(conflicting["reasons"])
    service.execute(conflicting["id"])
    assert len(manager.store.list()) == 2
    assert [case["status"] for case in cases(service, conflicting["id"])] == ["queued", "queued", "BLOCKED", "BLOCKED"]


def test_reference_unbound_and_unsupported_custom_conditions_never_dispatch(setup):
    service, manager, plans, _, request, _, _ = setup
    protocol = get_protocol(REFERENCE_PROFILE)
    for overrides, seed in (({}, None), ({"warmup_steps": 10}, 81), ({"controller": "OTHER"}, 81)):
        selection = {"protocol_id": protocol["id"], "expected_sha256": protocol["sha256"],
                     "configuration_ids": [protocol["configurations"][0]["id"]], "overrides": overrides}
        record = plans.create({"name": "blocked reference", "selection": selection})
        value = service.create({**request, "plan_id": record["id"], "reference_seed": seed})
        assert value["blocked_cases"] == value["requested_cases"] == 50
        with pytest.raises(HTTPException, match="分母"):
            service.execute(value["id"])
        assert len(cases(service, value["id"])) == 50
    value = service.create({**request, "reference_seed": 81})
    assert value["blocked_cases"] == 2 and "only supported" in " ".join(value["reasons"])
    assert not manager.store.list()


def test_archive_blocks_new_bindings_and_resume_but_preserves_reads(setup):
    service, _, plans, _, request, _, _ = setup
    value = service.create(request, "original-freeze")
    service.execute(value["id"])
    service.cancel(value["id"])
    plans.archive(request["plan_id"], True)
    assert service.create(request, "original-freeze")["id"] == value["id"]
    with pytest.raises(HTTPException, match="归档"):
        service.create({**request, "capture": True})
    with pytest.raises(HTTPException, match="身份"):
        service.resume(value["id"])
    assert len(cases(service, value["id"])) == 2


def test_manager_routes_protocol_cases_through_shared_compute_and_policy_session(setup, monkeypatch):
    from contextlib import contextmanager
    service, manager, _, _, request, _, _ = setup
    value = service.create(request)
    service.execute(value["id"])
    case = cases(service, value["id"])[0]
    events = []
    monkeypatch.setattr(service, "prepare_run", lambda run: events.append(("prepare", run)))
    @contextmanager
    def policy_session(run):
        assert manager.compute_lock.locked()
        events.append(("policy", run))
        yield "fixture-policy-config"
    monkeypatch.setattr(manager, "policy_session", policy_session)
    monkeypatch.setattr(service, "execute_environment", lambda run, config: events.append(("worker", run, config)))
    manager.execute(case["run_id"])
    assert [item[0] for item in events] == ["prepare", "policy", "worker"]
    assert not manager.compute_lock.locked()


def test_create_api_rejects_user_results_paths_and_unbounded_requests(setup):
    _, _, _, client, request, _, _ = setup
    for field in ("cases", "result", "source_path", "seed"):
        assert client.post("/api/protocol-executions", json={**request, field: "untrusted"}).status_code == 422
    assert client.get("/api/protocol-executions?limit=101").status_code == 422
    assert client.post("/api/protocol-executions", content=b"x" * (256*1024+1)).status_code == 413


@pytest.mark.parametrize("reference", [False, True])
@pytest.mark.parametrize("mode", ["none", "preview", "video"])
def test_worker_result_matches_service_binding_and_rejects_tampering(setup, tmp_path, monkeypatch, reference, mode):
    from test_protocol_execution_native import FakeAdapter, TestClient as FixtureClient
    from local_platform.protocol_execution import worker
    # Production workers start in fresh interpreters. The full suite imports
    # model backends during collection; keep this injected worker equally isolated.
    for name in ("local_platform.policy_adapter", "local_platform.vla.pi05",
                 "local_platform.vla.groot17", "local_platform.vla.oft"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    service, manager, plans, _, request, _, _ = setup
    request = {**request, "capture": mode != "none", "capture_mode": mode}
    if mode == "video":
        import imageio_ffmpeg
        monkeypatch.setenv("SIM_PLATFORM_FFMPEG", imageio_ffmpeg.get_ffmpeg_exe())
    if reference:
        protocol = get_protocol(REFERENCE_PROFILE)
        record = plans.create({"name": "reference worker result", "selection": {"protocol_id": protocol["id"],
            "expected_sha256": protocol["sha256"], "configuration_ids": [protocol["configurations"][0]["id"]],
            "overrides": {"initial_state_indices": [7, 19], "max_steps": 2}}})
        request = {**request, "plan_id": record["id"], "reference_seed": 81}
    value = service.create(request)
    service.execute(value["id"])
    case = cases(service, value["id"])[1]
    run = manager.store.get(case["run_id"], private=True)
    frozen, _ = service._load(value["id"])
    policy = run["execution_binding"]["policy"]
    client_config = {"endpoint": "fixture", "token": "fixture", "scope": {"policy_epoch": run["_policy_epoch"]},
        "model_identity": policy, "integration_plan": policy["integration_plan"],
        "binding": {"model_id": run["model_id"], "model_manifest_sha256": policy["model_manifest_sha256"],
                    "io_profile_id": "robot-observation-v1", "policy_adapter_release_id": "pi05-libero"}}
    monkeypatch.setattr(worker, "runtime_identity", lambda *_: frozen["runtime"]["runtime_identity"])
    monkeypatch.setattr(worker, "create_adapter", lambda *args: FakeAdapter(*args))
    output = tmp_path / "worker-output"
    result = worker.execute({"schema_version": "libero-protocol-execution-request.v1", "frozen_plan": frozen["plan"],
        "case_id": case["case_id"], "runtime_identity": frozen["runtime"]["runtime_identity"],
        "reference_seed": request.get("reference_seed"),
        "policy_config": client_config, "capture": request["capture"], "capture_mode": mode,
        "output_dir": str(output), "max_wall_seconds": 60},
        client_factory=FixtureClient)
    assert result["execution_status"] == "completed", result["episodes"][0]["error"]
    service.validate_result(result, run, frozen, output)
    if mode != "none":
        media_path = output / "media.json"
        media = media_path.read_bytes()
        media_path.unlink()
        with pytest.raises(RuntimeError, match="媒体证据"):
            service.validate_result(result, run, frozen, output)
        media_path.write_bytes(media)
    if mode == "video":
        clip = output / "episode-0001.mp4"
        video = clip.read_bytes()
        clip.unlink()
        with pytest.raises(RuntimeError, match="媒体证据"):
            service.validate_result(result, run, frozen, output)
        clip.write_bytes(video)
    for field, changed in (("case_id", "other"), ("runtime_identity", {}), ("official_benchmark_score", True),
                           ("capture", not request["capture"]), ("capture_mode", "other"), ("provenance", {}), ("frozen_case", {}),
                           ("classification", "official_score"), ("reference_pipeline_conformance", "VERIFIED")):
        with pytest.raises(RuntimeError):
            service.validate_result({**result, field: changed}, run, frozen, output)
    changed = deepcopy(result)
    changed["episodes"][0]["initial_state_file_sha256"] = "d"*64
    with pytest.raises(RuntimeError, match="来源摘要"):
        service.validate_result(changed, run, frozen, output)
    for field, changed_value in (("seed", 123), ("policy_seed", 123), ("execution_seed_binding", {}),
                                 ("warmup_control_steps", 1), ("warmup_simulation_time_seconds", 1.),
                                 ("warmup_transitions", [])):
        changed = deepcopy(result)
        changed["episodes"][0][field] = changed_value
        with pytest.raises(RuntimeError):
            service.validate_result(changed, run, frozen, output)
    if reference:
        for field in ("restored_full_state", "initial_full_state"):
            changed = deepcopy(result)
            changed["episodes"][0][field]["values"][0] += 1.
            with pytest.raises(RuntimeError):
                service.validate_result(changed, run, frozen, output)
    (output / result["episodes"][0]["trace"]["path"]).write_text("altered")
    with pytest.raises(RuntimeError, match="轨迹摘要"):
        service.validate_result(result, run, frozen, output)


def test_protocol_file_is_shared_verified_and_run_payload_is_independent_of_case_count(setup):
    service, _, plans, _, request, _, _ = setup
    protocol = get_protocol(SUPPORTED_PROTOCOL)
    saved = plans.create({"name": "all 6500 frozen cases", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
    value = service.create({**request, "plan_id": saved["id"]})
    assert value["requested_cases"] == value["runnable_cases"] == 6500
    frozen, _ = service._load(value["id"])
    first = service._new_run(frozen, frozen["plan"]["cases"][0])
    last = service._new_run(frozen, frozen["plan"]["cases"][-1])
    assert max(len(json.dumps(run)) for run in (first, last)) < 30000
    path, sha = service._plan_path(frozen)
    assert service._plan_path(frozen) == (path, sha)
    assert json.loads(path.read_bytes()) == frozen["plan"]
    path.write_text("{}")
    with pytest.raises(RuntimeError, match="已改变"):
        service._plan_path(frozen)


def test_failed_creation_of_one_run_rolls_back_whole_dispatch(setup, monkeypatch):
    service, manager, _, _, request, _, _ = setup
    value = service.create(request)
    original = service._new_run
    def fail_second(value, case, **kwargs):
        if case["episode_index"] == 1:
            raise RuntimeError("fixture build failure")
        return original(value, case, **kwargs)
    monkeypatch.setattr(service, "_new_run", fail_second)
    with pytest.raises(RuntimeError, match="fixture"):
        service.execute(value["id"])
    assert not manager.store.list() and manager.queue.empty()
    assert not service.get(value["id"])["started"]
    assert all(not case["attempts"] for case in cases(service, value["id"]))


def test_new_identity_can_bind_same_saved_plan_while_explicit_keys_replay_old_records(setup, monkeypatch):
    service, manager, _, _, request, _, _ = setup
    original = service.create(request, "first-freeze")
    assert service.create(request)["id"] == original["id"]
    monkeypatch.setattr("local_platform.protocol_execution.service.implementation_identity", lambda: "d"*64)
    assert service.create(request, "first-freeze")["id"] == original["id"]
    with pytest.raises(HTTPException, match="身份"):
        service.execute(original["id"])
    revised = service.create(request, "new-code-freeze")
    assert revised["id"] != original["id"] and revised["plan_sha256"] == original["plan_sha256"]
    assert service.create(request)["id"] == revised["id"]
    assert service.create(request, "another-key")["id"] == revised["id"]
    service.execute(revised["id"])
    assert len(manager.store.list()) == 2
    assert service.list(plan_id=request["plan_id"])["total"] == 2
    assert all(not item["attempts"] for item in cases(service, original["id"]))


def test_options_only_offer_ready_supported_public_and_external_single_arm_models(setup, monkeypatch):
    _, manager, _, client, _, _, _ = setup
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
    response = client.get("/api/protocol-executions/options")
    assert response.status_code == 200, response.text
    expected = {f"{kind}-{algorithm}" for algorithm in algorithms for kind in ("vision_language_action", "external_policy_v2")}
    assert {model["id"] for model in response.json()["models"]} == expected
