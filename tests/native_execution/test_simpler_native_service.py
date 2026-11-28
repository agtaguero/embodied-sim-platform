"""Queue/API fixtures validate lifecycle integration, not Octo qualification."""
from copy import deepcopy
import hashlib
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.runs.manager import Manager
from local_platform.simpler_execution import service as module
from local_platform.simpler_execution.api import mount_simpler_execution_api


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    yield from service_fixture(tmp_path, monkeypatch, tmp_path / "data")


@pytest.fixture
def relative_fixture(tmp_path, monkeypatch):
    # A relative SIM_PLATFORM_DATA is resolved against the service start directory.
    monkeypatch.chdir(tmp_path)
    yield from service_fixture(tmp_path, monkeypatch, Path("data"))


def service_fixture(tmp_path, monkeypatch, data):
    manager = Manager(data)
    plans = ProtocolPlanService(manager.directory)
    protocol = get_protocol(module.PROTOCOL_ID)
    config = protocol["configurations"][0]
    plan = plans.create({"name": "Synthetic Octo Bridge", "selection": {"protocol_id": module.PROTOCOL_ID,
        "expected_sha256": protocol["sha256"], "configuration_ids": [config["id"]],
        "overrides": {"episodes": 2, "eval_seeds": [4]}}})
    frozen = {"fixture": True, "sha256": digest({"fixture": True})}
    monkeypatch.setattr(module, "freeze", lambda *a, **k: deepcopy(frozen))
    raw = module.SimplerExecutionService(manager, plans, project=tmp_path)
    lifecycle, plans, wrapped = bind_evaluation_lifecycle(manager, plans, simpler_execution=raw)
    service = wrapped['simpler_execution']
    manager.register_run_handler("simpler_native", service)
    app = FastAPI(); mount_simpler_execution_api(app, service); mount_evaluation_lifecycle_api(app, lifecycle)
    manager.compute_lock.start()
    yield manager, service, plan, frozen, TestClient(app), config
    manager.compute_lock.close(); manager.store.db.close()


def fake_execution(fixture, monkeypatch, *, cancel=False):
    manager = fixture[0]
    def execute(spec, **kwargs):
        run_id = kwargs["ownership"]["run_id"]
        assert run_id in manager.execution_leases and kwargs["lease_fds"]
        assert spec["configuration"] == {"task": fixture[5]["task_id"], "checkpoint_id": "octo-small", "init_rng": 4, "episodes": 2}
        assert kwargs["startup_seconds"] == 600
        output = Path(spec["cwd"]); output.mkdir(parents=True)
        cases = []
        if cancel: manager.cancel(run_id)
        else:
            for i in range(2):
                path = output / f"{i}.mp4"; body = f"synthetic-{i}".encode(); path.write_bytes(body)
                cases.append({"episode_index": i, "native_episode_id": i, "success": i == 0,
                    "video": {"path": str(path), "size_bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}})
        return {"status": "cancelled" if cancel else "completed", "cases": cases, "completed_cases": len(cases),
                "requested_cases": 2, "metrics": {} if cancel else {"success": .5}, "execution_errors": 0,
                "stop_reason": "cancelled" if cancel else None, "cleanup_complete": True,
                "video_decode_verified": False, "official_score_comparable": False}
    monkeypatch.setattr(module, "execute", execute)


def create(fixture):
    return fixture[1].create({"plan_id": fixture[2]["id"]}, "fixture-create")


def log_attempt(fixture):
    manager, service, _, _, client, _ = fixture
    value = create(fixture)
    stream = value["streams"][0]["stream_id"]
    run_id = service.enqueue(value["id"], stream, {})["streams"][0]["run_id"]
    directory = manager.directory / "runs" / run_id / "native"
    directory.mkdir(parents=True)
    url = f"/api/simpler-executions/{value['id']}/streams/{stream}/attempts/{run_id}/logs"
    return directory, url, run_id


def test_native_log_tail_is_bounded_current_and_separate_from_scores(fixture):
    from local_platform.native.execution_service import LOG_TAIL_BYTES
    manager, _, _, _, client, _ = fixture
    directory, url, run_id = log_attempt(fixture)
    assert client.get(url).json()["available"] is False
    content = b"earlier\n" * 20000 + b"native case 4\n"
    (directory / "native.log").write_bytes(content)
    response = client.get(url)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    value = response.json()
    assert value["text"].encode() == content[-LOG_TAIL_BYTES:]
    assert value["truncated"] and value["tail_bytes"] == LOG_TAIL_BYTES
    assert value["size_bytes"] == len(content) and value["run_id"] == run_id
    with (directory / "native.log").open("ab") as stream:
        stream.write(b"next native event\n")
    assert client.get(url).json()["text"].endswith("next native event\n")
    (directory / "policy.log").write_text("policy loading\n")
    assert client.get(url, params={"channel": "policy"}).json()["text"] == "policy loading\n"
    assert manager.store.get(run_id)["status"] == "queued", "Log text must not change scoring or execution state"


def test_relative_data_root_serves_native_logs(relative_fixture, tmp_path):
    manager, _, _, _, client, _ = relative_fixture
    assert manager.directory == tmp_path / "data"
    directory, url, _ = log_attempt(relative_fixture)
    (directory / "native.log").write_bytes(b"native case 1\n")
    response = client.get(url)
    assert response.status_code == 200, response.text
    assert response.json()["text"] == "native case 1\n"


def test_log_access_requires_exact_attempt_and_fixed_channel(fixture):
    manager, _, _, _, client, _ = fixture
    directory, url, run_id = log_attempt(fixture)
    (directory / "native.log").write_text("diagnostic\n")
    assert client.get(url.replace(run_id, "unrelated-run")).status_code == 404
    assert client.get(url, params={"channel": "../../secret"}).status_code == 422
    with manager.store.lock, manager.store.db:
        manager.store.db.execute("UPDATE simpler_stream_runs SET run_deleted=1 WHERE run_id=?", (run_id,))
    assert client.get(url).status_code == 410


@pytest.mark.parametrize("kind", ["file_symlink", "directory_symlink", "fifo"])
def test_native_logs_refuse_redirects_and_nonregular_files(fixture, tmp_path, kind):
    import os
    _, _, _, _, client, _ = fixture
    directory, url, _ = log_attempt(fixture)
    outside = tmp_path / "outside-log"
    outside.write_text("must not expose")
    if kind == "file_symlink":
        (directory / "native.log").symlink_to(outside)
    elif kind == "directory_symlink":
        directory.rmdir()
        directory.symlink_to(tmp_path, target_is_directory=True)
    else:
        os.mkfifo(directory / "native.log")
    assert client.get(url).status_code == 409


def test_diagnostic_log_does_not_parse_or_accept_corrupted_result(fixture):
    manager, _, _, _, client, _ = fixture
    directory, url, run_id = log_attempt(fixture)
    (directory / "native.log").write_text("diagnostic still available\n")
    with manager.store.lock, manager.store.db:
        manager.store.db.execute("UPDATE simpler_attempt_state SET result=?,sha256=? WHERE run_id=?",
                                 ('{"sha256":"bad"}', "bad", run_id))
    assert client.get(url).json()["text"] == "diagnostic still available\n"
    assert client.get(url.removesuffix("/logs")).status_code == 409


def test_options_and_creation_keep_fixed_checkpoints_and_custom_rng_scope(fixture):
    _, service, plan, _, client, config = fixture
    options = client.get('/api/simpler-executions/options').json()
    assert len(options['models']['items']) == 8
    assert all(row['status'] == 'NATIVE_VALIDATION_PENDING' for row in options['models']['items'])
    response = client.post('/api/simpler-executions', json={'plan_id': plan['id']}, headers={'Idempotency-Key': 'fixture-create'})
    assert response.status_code == 201
    value = response.json()
    assert create(fixture) == value and value['model_ids'] == ['octo-small']
    assert value['classification'] == 'custom'
    stream = value['streams'][0]
    assert stream['native_episode_ids'] == [0, 1] and stream['eval_seed'] == 4
    assert stream['configuration_id'] == config['id']
    assert client.post('/api/simpler-executions/preview', json={'plan_id': plan['id'], 'model_id': 'libero-only'}).status_code == 422
    assert not service.preview({'plan_id': plan['id']})['official_score_available']


def test_manager_dispatch_keeps_native_episode_video_and_result_semantics(fixture, monkeypatch):
    manager, service, _, _, client, _ = fixture
    fake_execution(fixture, monkeypatch)
    value = create(fixture); stream = value['streams'][0]
    run_id = service.enqueue(value['id'], stream['stream_id'], {})['streams'][0]['run_id']
    manager.execute(run_id)
    assert service.get(value['id'])['results_complete'] and not manager.execution_leases
    result = service.attempt(value['id'], stream['stream_id'], run_id)['result']
    assert [c['case_id'] for c in result['cases']] == stream['case_ids']
    assert [c['native_episode_id'] for c in result['cases']] == [0, 1]
    assert result['metrics'] == {'success': .5} and not result['official_score_comparable']
    url = f"/api/simpler-executions/{value['id']}/streams/{stream['stream_id']}/attempts/{run_id}/cases/{stream['case_ids'][1]}/videos/"
    assert client.get(url+'3rd_view_camera').content == b'synthetic-1'
    assert client.get(url+'native_render').status_code == 404
    with pytest.raises(HTTPException, match='结果和录像'): manager.delete(run_id)


def test_cancelled_stream_restarts_from_episode_zero_with_a_new_attempt(fixture, monkeypatch):
    manager, service, *_ = fixture
    fake_execution(fixture, monkeypatch, cancel=True)
    value = create(fixture); stream = value['streams'][0]['stream_id']
    first = service.enqueue(value['id'], stream, {})['streams'][0]['run_id']; manager.execute(first)
    result = service.attempt(value['id'], stream, first)['result']
    assert result['cases'] == [] and result['execution_errors'] == 0
    fake_execution(fixture, monkeypatch)
    second = service.enqueue(value['id'], stream, {}, resume=True)['streams'][0]['run_id']; manager.execute(second)
    assert first != second and service.get(value['id'])['results_complete']
    assert service.attempts(value['id'], stream)['total'] == 2


def test_changed_inputs_block_dispatch_and_release_unused_capacity(fixture, monkeypatch):
    manager, service, _, frozen, *_ = fixture
    value = create(fixture); stream = value['streams'][0]['stream_id']
    run_id = service.enqueue(value['id'], stream, {})['streams'][0]['run_id']
    frozen['fixture'] = 'changed'
    monkeypatch.setattr(module, 'execute', lambda *a, **kw: pytest.fail('Changed input must not execute'))
    with pytest.raises(HTTPException, match='已改变'): manager.execute(run_id)
    assert not manager.execution_leases


def test_parent_delete_protects_recovery_and_disables_resume(fixture):
    manager, service, _, _, client, _ = fixture
    value = create(fixture); stream = value['streams'][0]['stream_id']
    run_id = service.enqueue(value['id'], stream, {})['streams'][0]['run_id']
    url = '/api/simpler-executions/'+value['id']
    assert client.delete(url).status_code == 409
    service.cancel(value['id'], stream)
    with pytest.raises(HTTPException, match='结果和录像'): manager.delete(run_id)
    assert client.delete(url).status_code == 200
    assert client.post(url+'/streams/'+stream+'/resume', json={}).status_code == 409
    manager.delete(run_id)
    assert service.attempts(value['id'], stream)['items'][0]['run_deleted']


def test_matching_queues_supported_robot_streams_with_one_selected_policy(fixture, monkeypatch):
    manager, service, _, _, client, _ = fixture
    protocol = get_protocol(module.matching.PROTOCOL)
    selected = [next(c["id"] for c in protocol["configurations"] if c["groups"]["robot"] == robot)
                for robot in module.matching.ROBOTS]
    plan = service.plans.create({"name": "Two robot fixture", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"], "configuration_ids": selected}})
    def freeze_selected(project, streams, model_id, simulator=None):
        if model_id != "my-visual-policy":
            raise ValueError("Select a compatible model")
        return {"model_id": model_id, "policy": {"robots": ["WidowX"]}, "sha256": digest(model_id)}
    monkeypatch.setattr(module, "freeze_matching", freeze_selected)
    assert client.post("/api/simpler-executions/preview", json={"plan_id": plan["id"]}).status_code == 409
    value = service.create({"plan_id": plan["id"], "model_id": "my-visual-policy"})
    detail = service.enqueue_pending(value["id"], {})
    assert detail["model_ids"] == ["my-visual-policy"] and len(detail["streams"]) == 6
    for stream in detail["streams"]:
        if stream["robot"] == "WidowX":
            run = manager.store.get(stream["run_id"])
            assert run["model_id"] == "my-visual-policy" and run["episodes"] == 24
            assert run["seed"] == stream["eval_seed"]
        else:
            assert stream["status"] == "unsupported" and stream["run_id"] is None
            with pytest.raises(HTTPException) as exc:
                service.enqueue(value["id"], stream["stream_id"], {})
            assert exc.value.status_code == 409
    assert service.list()["items"] == [{k: v for k, v in detail.items() if k != "streams"}]


def test_matching_loads_deployment_policy_without_octo(tmp_path, monkeypatch):
    import json
    import sys
    from local_platform.native.input_identity import tree_identity
    from local_platform.simpler_execution import matching, policy_worker

    package = tmp_path / ".models/simpler/test-policy"
    package.mkdir(parents=True)
    (package / "policy.py").write_text(
        "def load_policy(package, setup, seed):\n"
        "    from types import SimpleNamespace\n"
        "    return SimpleNamespace(reset=lambda task: (setup, seed, task), step=None, visualize_epoch=None)\n")
    declaration = {"test-policy": {"runtime": "policy-test", "robots": ["Google Robot"]}}
    (tmp_path / ".models/simpler-policies.json").write_text(json.dumps(declaration))
    monkeypatch.delenv("SIM_PLATFORM_RUNTIME_ROOT", raising=False)
    assert matching.policies(tmp_path)["test-policy"]["kind"] == "native_policy"
    config = {"kind": "native_policy", "model_id": "test-policy", "root": str(tmp_path), "setup": "google_robot",
              "seed": 4, "package_sha256": tree_identity(package)["sha256"]}
    payload = json.dumps(config).encode()
    path = tmp_path / "config.json"
    path.write_bytes(payload)
    monkeypatch.setattr(sys, "argv", ["worker", "--config", str(path), "--identity", hashlib.sha256(payload).hexdigest(),
                                    "--socket", "fixture", "--ready", str(tmp_path / "ready")])
    calls = []
    monkeypatch.setattr(policy_worker, "serve", lambda sock, identity, methods, ready: calls.append(methods["reset"]("pick")))
    monkeypatch.setattr(policy_worker, "configure_worker", lambda: None)
    monkeypatch.setattr(policy_worker, "load_policy", lambda *a, **kw: pytest.fail("Unexpected Octo load"))
    policy_worker.main()
    assert calls == [("google_robot", 4, "pick")]


def test_default_matching_page_does_three_reads_without_a_lifecycle_lock(fixture, monkeypatch):
    from time import perf_counter
    from local_platform.persistence import domain

    _, service, *_ = fixture
    protocol = get_protocol(module.matching.PROTOCOL)
    plan = service.plans.create({"name": "Default visual matching", "selection": {
        "protocol_id": protocol["id"], "expected_sha256": protocol["sha256"]}})
    monkeypatch.setattr(module, "freeze_matching", lambda _, streams, model_id, simulator=None: {
        "model_id": model_id, "policy": {"robots": list(module.matching.ROBOTS)}, "sha256": digest(model_id)})
    payload = {"plan_id": plan["id"], "model_id": "fixture-visual-policy"}
    prepared = service.service._build(payload)
    assert len(prepared["contract"]["streams"]) == 744
    for _ in range(25):
        service.service.create(payload, _prepared=prepared)

    queries = []
    connect = domain.connect_domain
    def traced(path, name, *, readonly):
        assert name == "runs" and readonly
        db = connect(path, name, readonly=readonly)
        db.set_trace_callback(queries.append)
        return db

    class ForbiddenLock:
        def __enter__(self):
            pytest.fail("list held the lifecycle mutation lock")

    monkeypatch.setattr(domain, "connect_domain", traced)
    monkeypatch.setattr(service.lifecycle, "lock", ForbiddenLock())
    monkeypatch.setattr(service.service, "get", lambda *a: pytest.fail("list rebuilt a detail"))
    started = perf_counter()
    result = service.list(offset=0, limit=25)
    assert result["total"] == len(result["items"]) == 25
    assert all(set(item["robot_scores"]) == set(module.matching.ROBOTS) and not item["results_complete"]
               for item in result["items"])
    reads = [q for q in queries if q.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert len(reads) == 3
    print(f"25 executions x 744 streams: {len(reads)} SELECTs, {perf_counter() - started:.3f}s")
