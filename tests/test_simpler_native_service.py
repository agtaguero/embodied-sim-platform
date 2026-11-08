"""Queue/API fixtures validate lifecycle integration, not Octo qualification."""
from copy import deepcopy
import hashlib
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation_lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.server import Manager
from local_platform.simpler_execution import service as module
from local_platform.simpler_execution.api import mount_simpler_execution_api


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "data")
    plans = ProtocolPlanService(manager.directory)
    protocol = get_protocol(module.PROTOCOL_ID)
    config = protocol["configurations"][0]
    plan = plans.create({"name": "Synthetic Octo Bridge", "selection": {"protocol_id": module.PROTOCOL_ID,
        "expected_sha256": protocol["sha256"], "configuration_ids": [config["id"]],
        "overrides": {"episodes": 2, "eval_seeds": [4]}}})
    frozen = {"fixture": True, "sha256": digest({"fixture": True})}
    monkeypatch.setattr(module, "freeze", lambda *a, **k: deepcopy(frozen))
    raw = module.SimplerExecutionService(manager, plans, project=tmp_path)
    lifecycle, plans, _, _, _, _, _, service = bind_evaluation_lifecycle(manager, plans, None, None, None, None, None, raw)
    manager.simpler_execution = service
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
