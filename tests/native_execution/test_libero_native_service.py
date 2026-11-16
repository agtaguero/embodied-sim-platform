"""Native sequence queue/API fixtures, not model or physics qualification."""
from copy import deepcopy
import hashlib
from pathlib import Path

from fastapi import FastAPI, HTTPException
import pytest

from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.runs.manager import Manager
from local_platform.app.factory import create_app
from local_platform.libero_execution import service as module
from local_platform.libero_execution.api import mount_libero_execution_api
from tests.control_plane.authenticated import authenticated_client


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    manager = Manager(tmp_path / 'data')
    plans = ProtocolPlanService(manager.directory)
    protocol = get_protocol(module.PROTOCOL_ID)
    configs = protocol['configurations'][:2]
    plan = plans.create({'name': 'Fixture native LIBERO', 'selection': {'protocol_id': module.PROTOCOL_ID,
        'expected_sha256': protocol['sha256'], 'configuration_ids': [row['id'] for row in configs],
        'overrides': {'episodes': 2, 'num_procs': 2, 'max_steps': 3, 'eval_seeds': [17]}}})
    manager.models._save('models', {'id': 'model-A', 'name': 'Fixture OFT', 'algorithm': 'oft-libero10',
                                  'model_kind': 'vision_language_action', 'status': 'READY'})
    frozen = {'fixture': True, 'model_id': 'model-A',
              'model': {'vla_key': 'oft-libero10', 'manifest_path': '/fixture/model.json', 'model_manifest_sha256': 'a' * 64},
              'inputs': {'source': {}, 'tasks': [{'task_id': row['task_id'], 'language': 'fixture'} for row in configs]},
              'ffmpeg': {'path': '/fixture/ffmpeg'}}
    frozen['sha256'] = digest(frozen)
    monkeypatch.setattr(module, 'freeze', lambda *args: deepcopy(frozen))
    raw = module.LiberoExecutionService(manager, plans, project=tmp_path)
    lifecycle, _, wrapped = bind_evaluation_lifecycle(manager, plans, libero_execution=raw)
    service = wrapped['libero_execution']
    manager.register_run_handler("libero_native", service)
    app = FastAPI(); mount_libero_execution_api(app, service); mount_evaluation_lifecycle_api(app, lifecycle)
    manager.compute_lock.start()
    with authenticated_client(app) as client:
        yield manager, service, plan, frozen, client
    manager.compute_lock.close(); manager.store.db.close(); manager.models.db.close()


def fake_execution(fixture, monkeypatch, *, cancel=False):
    manager, _, _, frozen, _ = fixture
    def execute(spec, **supervision):
        run_id = supervision['ownership']['run_id']
        assert run_id in manager.execution_leases and supervision['lease_fds']
        config = spec['configuration']
        assert config['seed'] == 17 and config['episodes_per_task'] == 2 and config['episodes'] == 4
        assert config['num_procs'] == 2 and config['use_mp'] is True and config['run_id'] == run_id
        assert spec['model'] == frozen['model'] and spec['ffmpeg'] == frozen['ffmpeg']
        output = Path(spec['cwd']); output.mkdir(parents=True)
        cases = []
        if cancel:
            manager.cancel(run_id)
        else:
            for task_index, task in enumerate(config['inputs']['tasks']):
                for index in range(2):
                    path = output / f'{task_index}-{index}.mp4'; content = f'fixture-{task_index}-{index}'.encode()
                    path.write_bytes(content)
                    cases.append({'task_id': task['task_id'], 'episode_index': index, 'success': index == 0,
                                  'video': {'path': str(path), 'size_bytes': len(content),
                                            'sha256': hashlib.sha256(content).hexdigest()}})
        return {'status': 'cancelled' if cancel else 'completed', 'cases': cases, 'completed_cases': len(cases),
                'requested_cases': 4, 'metrics': {} if cancel else {'success': .5}, 'execution_errors': 0,
                'stop_reason': 'fixture cancelled' if cancel else None, 'cleanup_complete': True,
                'official_score_comparable': False}
    monkeypatch.setattr(module, 'execute', execute)


def create(fixture):
    _, _, plan, _, client = fixture
    response = client.post('/api/libero-executions', json={'plan_id': plan['id'], 'model_id': 'model-A'},
                           headers={'Idempotency-Key': 'fixture-key'})
    assert response.status_code == 201, response.text
    return response.json()


def test_native_api_queues_one_whole_sequence_with_selected_model_and_case_videos(fixture, monkeypatch):
    manager, service, _, _, client = fixture
    fake_execution(fixture, monkeypatch)
    created = create(fixture)
    assert created['model_id'] == 'model-A' and len(created['streams']) == 1
    assert create(fixture)['id'] == created['id']
    stream = created['streams'][0]
    service.enqueue(created['id'], stream['stream_id'], {})
    run_id = manager.queue.get_nowait()
    assert manager.store.get(run_id)['model_id'] == 'model-A'
    manager.execute(run_id)
    result = service.attempt(created['id'], stream['stream_id'], run_id)['result']
    assert result['completed_cases'] == 4 and len({row['case_id'] for row in result['cases']}) == 4
    assert service.get(created['id'])['results_complete'] and not manager.execution_leases
    url = f"/api/libero-executions/{created['id']}/streams/{stream['stream_id']}/attempts/{run_id}"
    response = client.get(url + '/cases/' + result['cases'][2]['case_id'] + '/videos/agentview', headers={'Range': 'bytes=0-3'})
    assert response.status_code == 206 and response.content == b'fixt'
    with pytest.raises(HTTPException, match='先删除所属评测任务'): manager.delete(run_id)
    assert client.delete('/api/libero-executions/' + created['id']).status_code == 200
    manager.delete(run_id)


def test_cancelled_attempt_retries_entire_sequence_with_fresh_run(fixture, monkeypatch):
    manager, service, _, _, _ = fixture
    fake_execution(fixture, monkeypatch, cancel=True)
    created = create(fixture); stream = created['streams'][0]
    service.enqueue(created['id'], stream['stream_id'], {})
    first = manager.queue.get_nowait(); manager.execute(first)
    assert manager.store.get(first)['status'] == 'cancelled' and not manager.execution_leases
    assert service.get(created['id'])['streams'][0]['can_resume']
    fake_execution(fixture, monkeypatch)
    service.enqueue(created['id'], stream['stream_id'], {}, resume=True)
    second = manager.queue.get_nowait(); manager.execute(second)
    assert second != first and service.get(created['id'])['results_complete']
    assert service.attempts(created['id'], stream['stream_id'])['total'] == 2


def test_changed_admission_is_rejected_before_publishing_queue_entries(fixture):
    manager, service, _, frozen, _ = fixture
    created = create(fixture)
    frozen['model']['model_manifest_sha256'] = 'b' * 64
    with pytest.raises(HTTPException, match='已改变'):
        service.enqueue_pending(created['id'], {})
    assert manager.queue.empty()


def test_full_application_mounts_native_libero_and_closes_cleanly(tmp_path):
    app = create_app(tmp_path / 'application')
    with authenticated_client(app) as client:
        options = client.get('/api/libero-executions/options')
        assert options.status_code == 200, options.text
        assert options.json()['protocol_ids'] == [module.PROTOCOL_ID]
        assert client.get('/api/libero-executions').json()['total'] == 0
        assert app.state.manager.run_handlers["libero_native"] is app.state.libero_execution
