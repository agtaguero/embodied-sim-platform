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
        'overrides': {'episodes': 2, 'max_steps': 3, 'eval_seeds': [17]}}})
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
        assert config['environment_seed'] == 0 and config['run_id'] == run_id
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


def test_picker_groups_current_checkpoint_versions_and_retains_only_qualified_aliases(fixture, monkeypatch):
    from local_platform.models import control
    manager, _, _, _, client = fixture
    base = {'algorithm': 'pi05-libero', 'model_kind': 'vision_language_action', 'name': 'Official Pi05',
            'status': 'READY', 'weights_sha256': 'a' * 64, 'source': {'repository': 'upstream', 'revision': 'v1'}}
    for identifier, changes in [
        ('older', {}), ('current', {}), ('stale', {}), ('pending', {'status': 'VALIDATING'}),
        ('new-weights', {'weights_sha256': 'b' * 64}), ('new-release', {'source': {**base['source'], 'revision': 'v2'}}),
        ('archive', {'cluster_profile_id': 'archive'}), ('unknown', {'weights_sha256': None}),
        ('unknown-2', {'weights_sha256': None}), ('different-benchmark', {'benchmark_id': 'robotwin'}),
    ]:
        manager.models._save('models', {**base, **changes, 'id': identifier})

    def binding(directory, model, **kwargs):
        assert model['id'] != 'different-benchmark'
        if model['id'] == 'stale':
            raise HTTPException(409, 'runtime changed')

    monkeypatch.setattr(control, '_checkpoint_binding', binding)
    options = client.get('/api/libero-executions/options').json()['models']['items']
    assert client.get('/api/libero-executions/model-options').json()['items'] == options
    versions = {item['id']: item for item in options if item['algorithm'] == 'pi05-libero'}
    assert set(versions) == {'current', 'new-weights', 'new-release', 'archive', 'unknown', 'unknown-2'}
    assert versions['current']['other_ready_ids'] == ['older']
    assert versions['current']['status'] == 'READY'
    assert versions['current']['weights_sha256'] == base['weights_sha256']
    assert manager.models.model('stale')['id'] == 'stale'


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
    manager.delete(run_id)
    assert not service.get(created['id'])['results_complete']
    assert service.attempts(created['id'], stream['stream_id'])['items'][0]['run_deleted']
    assert client.get(url + '/cases/' + result['cases'][2]['case_id'] + '/videos/agentview').status_code == 410
    retried = service.enqueue(created['id'], stream['stream_id'], {}, resume=True)
    assert retried['streams'][0]['run_id'] != run_id


def test_preparing_completed_stream_returns_original_result_and_attempt(fixture, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    manager, service, _, _, client = fixture
    fake_execution(fixture, monkeypatch)
    value = create(fixture)
    stream = value["streams"][0]["stream_id"]
    service.enqueue(value["id"], stream, {})
    run_id = manager.queue.get_nowait()
    manager.execute(run_id)
    cluster = SimpleNamespace(native_warmup_lock=lambda _: nullcontext(),
                              executor=SimpleNamespace(store=SimpleNamespace(unreclaimed_run_ids=lambda _: set())),
                              native_warmup_capability=lambda *_: {"supported": True, "idle_seconds": 90})
    # The fixture froze its local model before attaching this test scheduler.
    monkeypatch.setattr(service.service, "_verify", lambda value: None)
    monkeypatch.setattr(manager, "cluster_execution", cluster, raising=False)
    response = client.post(f"/api/libero-executions/{value['id']}/streams/{stream}/execute?warmup=prepare", json={})
    assert response.status_code == 200, response.text
    assert response.json()["results_complete"] and response.json()["streams"][0]["run_id"] == run_id
    assert service.attempts(value["id"], stream)["total"] == 1 and manager.queue.empty()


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
    second = manager.queue.get_nowait()
    client = fixture[-1]
    url = f"/api/libero-executions/{created['id']}/streams/{stream['stream_id']}/cancel"
    assert client.post(url, params={"run_id": "unknown"}).status_code == 404
    with service.lifecycle.preflight(service.kind, created["id"]) as next_preflight:
        assert client.post(url, params={"run_id": first}).status_code == 200
        assert not next_preflight.is_set()
    assert manager.store.get(second)["status"] == "queued"
    manager.execute(second)
    assert second != first and service.get(created['id'])['results_complete']
    assert service.attempts(created['id'], stream['stream_id'])['total'] == 2


def test_changed_admission_is_rejected_by_worker_before_launch(fixture):
    manager, service, _, frozen, _ = fixture
    created = create(fixture)
    frozen['model']['model_manifest_sha256'] = 'b' * 64
    service.enqueue_pending(created['id'], {})
    with pytest.raises(HTTPException, match='已改变'):
        manager.execute(manager.queue.get_nowait())
    assert not manager.execution_leases


def test_cluster_wall_limit_preserves_the_native_protocol_and_local_default(fixture, monkeypatch):
    from types import SimpleNamespace

    manager, service, _, _, _ = fixture
    profile = SimpleNamespace(sha256="a" * 64, image="lab/native@sha256:" + "b" * 64, wall_seconds=1800)
    binding = {"cluster": {"profile_sha256": profile.sha256, "image_digest": profile.image}}
    config = SimpleNamespace(profiles={"trusted": profile})
    monkeypatch.setattr(manager, "cluster_execution", SimpleNamespace(executor=SimpleNamespace(configuration=config)))
    assert service.run_budget({}, {})["wall_seconds"] == 86400
    assert service.run_budget(binding, {})["wall_seconds"] == 1800
    assert service.run_budget(binding, {"wall_seconds": 1200})["wall_seconds"] == 1200
    with pytest.raises(HTTPException, match="1800"):
        service.run_budget(binding, {"wall_seconds": 1801})


def test_full_application_mounts_native_libero_and_closes_cleanly(tmp_path):
    app = create_app(tmp_path / 'application')
    with authenticated_client(app) as client:
        options = client.get('/api/libero-executions/options')
        assert options.status_code == 200, options.text
        assert options.json()['protocol_ids'] == [module.PROTOCOL_ID]
        assert client.get('/api/libero-executions').json()['total'] == 0
        assert app.state.manager.run_handlers["libero_native"] is app.state.libero_execution


def test_default_score_requires_all_four_suites_and_no_custom_budget(monkeypatch):
    from local_platform.native.execution_service import NativeExecutionService
    streams = [{'suite': suite, 'configuration_id': suite, 'eval_seed': 7, 'requested_cases': 500,
                'evaluated_cases': 500, 'results_complete': True, 'metrics': {'success': rate}, 'task_metrics': []}
               for suite, rate in zip(('libero_spatial','libero_object','libero_goal','libero_10'), (.2,.4,.6,.8))]
    base = {'results_complete': True, 'protocol_id': module.PROTOCOL_ID, 'classification': 'complete', 'streams': streams}
    monkeypatch.setattr(NativeExecutionService, '_detail', lambda *args: deepcopy(base))
    service = module.LiberoExecutionService.__new__(module.LiberoExecutionService)
    full = service.get('fixture')
    assert full['metrics'] == {'success': .5} and full['default_score_complete']
    base['results_complete'] = False; streams[0]['results_complete'] = False
    partial = service.get('fixture')
    assert partial['metrics'] == {} and partial['suite_metrics'][0]['success'] is None
    base['results_complete'] = True; streams[0]['results_complete'] = True
    for classification in ('custom', 'official_subset'):
        base['classification'] = classification
        assert service.get('fixture')['metrics'] == {}


def test_four_suites_queue_as_independent_units_without_task_parallelism(fixture):
    manager, service, _, _, client = fixture
    protocol = get_protocol(module.PROTOCOL_ID)
    plans = service.plans
    plan = plans.create({'name': 'Four suite fixture', 'selection': {'protocol_id': module.PROTOCOL_ID,
        'expected_sha256': protocol['sha256']}})
    response = client.post('/api/libero-executions', json={'plan_id': plan['id'], 'model_id': 'model-A'})
    assert response.status_code == 201, response.text
    created = response.json()
    service.enqueue_pending(created['id'], {})
    runs = [manager.store.get(manager.queue.get_nowait()) for _ in range(4)]
    assert manager.queue.empty()
    assert len({r['libero_stream_id'] for r in runs}) == 4
    assert all(r['episodes'] == 500 and r['seed'] == 7 for r in runs)
    assert sorted(r['max_steps'] for r in runs) == [220, 280, 300, 520]
    service.cancel(created['id'])
    assert not service.get(created['id'])['default_score_complete']
