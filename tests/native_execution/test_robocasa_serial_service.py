"""Shared native lifecycle on synthetic evidence, without native qualification."""
from copy import deepcopy
import hashlib
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.runs.api import mount_runs_api
from local_platform.runs.manager import Manager
from local_platform.robocasa_serial import service as module
from local_platform.robocasa_serial.api import mount_robocasa_serial_api


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    manager = Manager(tmp_path / 'data')
    plans = ProtocolPlanService(manager.directory)
    protocol = get_protocol('robocasa-pretrain-default.v4')
    plan = plans.create({'name': 'Synthetic native sequence', 'selection': {
        'protocol_id': protocol['id'], 'expected_sha256': protocol['sha256'],
        'configuration_ids': ['CloseBlenderLid'], 'overrides': {'episodes': 2}}})
    binding = {'binding_path': '/fixture/binding.json', 'identity_sha256': 'a'*64,
               'native_python': '/fixture/python', 'native_source': '/fixture/source'}
    frozen = {'model_id': 'current', 'binding': binding, 'native': {'7': {}}, 'ffmpeg': {},
              'sha256': digest({'fixture': True})}
    def freeze(self, plan, streams, inputs):
        if inputs['model_id'] != 'current': raise HTTPException(409, 'Unqualified model')
        return deepcopy(frozen)
    monkeypatch.setattr(module.RoboCasaSerialService, 'freeze', freeze)
    monkeypatch.setattr(module.RoboCasaSerialService, 'prepare_inputs', freeze)
    registry = SimpleNamespace(catalog=lambda: {'id': 'current', 'name': 'Fixture', 'status': 'READY'})
    raw = module.RoboCasaSerialService(manager, plans, registry, project=tmp_path)
    lifecycle, _, wrapped = bind_evaluation_lifecycle(manager, plans, robocasa_serial_execution=raw)
    service = wrapped['robocasa_serial_execution']; manager.register_run_handler("robocasa_serial_native", service)
    app = FastAPI(); mount_robocasa_serial_api(app, service); mount_evaluation_lifecycle_api(app, lifecycle)
    mount_runs_api(app, manager)
    manager.compute_lock.start()
    with TestClient(app) as client:
        yield manager, service, plan, client
    manager.compute_lock.close(); manager.store.db.close()


def fake_native(manager, monkeypatch, *, cancel=False):
    def execute(spec, **kwargs):
        run_id = kwargs['ownership']['run_id']
        assert kwargs['lease_fds'] and run_id in manager.execution_leases
        assert spec['configuration'] == {'tasks': [{'task_id': 'CloseBlenderLid', 'episodes': 2, 'max_steps': 900}],
                                         'split': 'pretrain', 'eval_seed': 7}
        output = Path(spec['cwd']); output.mkdir(parents=True)
        if cancel:
            manager.cancel(run_id)
            return {'status': 'cancelled', 'cases': [], 'completed_cases': 0, 'metrics': {},
                    'execution_errors': 0, 'stop_reason': 'cancelled'}
        cases = []
        for index in range(2):
            path = output / f'episode{index}.mp4'; body = f'synthetic-{index}'.encode(); path.write_bytes(body)
            cases.append({'episode_index': index, 'task_id': 'CloseBlenderLid', 'success': index == 0,
                'video': {'path': str(path), 'size_bytes': len(body), 'sha256': hashlib.sha256(body).hexdigest()}})
        return {'benchmark_id': 'robocasa', 'status': 'completed', 'cases': cases, 'completed_cases': 2,
                'metrics': {'success': .5}, 'execution_errors': 0, 'stop_reason': None}
    monkeypatch.setattr(module, 'execute', execute)


def test_queue_dispatch_exact_case_video_and_deletion_guard(fixture, monkeypatch):
    manager, service, plan, client = fixture
    value = client.post('/api/robocasa-serial-executions', json={'plan_id': plan['id'], 'model_id': 'current'}).json()
    assert value['requested_cases'] == 2 and value['retry_rule'] == module.RETRY
    stream = value['streams'][0]
    fake_native(manager, monkeypatch)
    run_id = service.enqueue(value['id'], stream['stream_id'], {})['streams'][0]['run_id']
    manager.execute(run_id)
    assert service.get(value['id'])['results_complete'] and not manager.execution_leases
    path = f"/api/robocasa-serial-executions/{value['id']}/streams/{stream['stream_id']}/attempts/{run_id}/cases/{stream['case_ids'][1]}/videos/"
    assert client.get(path + 'agentview_left').content == b'synthetic-1'
    assert client.get(path + 'wrong_camera').status_code == 404
    assert manager.delete(run_id)['deleted']


def test_run_history_exposes_the_published_attempt_without_rewriting_its_result(fixture, monkeypatch):
    manager, service, plan, client = fixture
    execution = service.create({'plan_id': plan['id'], 'model_id': 'current'})
    stream = execution['streams'][0]
    run_id = service.enqueue(execution['id'], stream['stream_id'], {})['streams'][0]['run_id']
    run_url = f'/api/runs/{run_id}'
    queued = client.get(run_url).json()
    assert queued['completed_episodes'] == 0
    attempt = '/api' + queued['native_attempt_path']
    assert client.get(attempt).json()['run_id'] == run_id
    fake_native(manager, monkeypatch)
    manager.execute(run_id)
    native_dir = manager.directory / 'runs' / run_id / 'native'
    (native_dir / 'native.log').write_text('simulator output')
    (native_dir / 'policy.log').write_text('policy output')
    for channel, message in [('native', 'simulator output'), ('policy', 'policy output')]:
        assert client.get(attempt + '/logs', params={'channel': channel}).json()['text'] == message
    history = client.get('/api/runs').json()['items'][0]
    detail = client.get(run_url).json()
    assert history['native_attempt_path'] == detail['native_attempt_path']
    assert history['completed_episodes'] == detail['completed_episodes'] == 2
    assert 'native_episodes' not in detail
    assert detail['result'] == service.attempt(execution['id'], stream['stream_id'], run_id)['result']
    assert 'completed_episodes' not in manager.store.get(run_id)
    assert client.get(run_url + '/robocasa-videos/CloseBlenderLid/1').content == b'synthetic-1'
    assert client.get(run_url + '/robocasa-videos/CloseBlenderLid/2').status_code == 404


def test_run_history_shows_retained_cancelled_episodes_separately(fixture, monkeypatch):
    from local_platform.runs import presentation
    manager, service, plan, client = fixture
    execution = service.create({'plan_id': plan['id'], 'model_id': 'current'})
    run_id = service.enqueue(execution['id'], execution['streams'][0]['stream_id'], {})['streams'][0]['run_id']
    fake_native(manager, monkeypatch, cancel=True)
    manager.execute(run_id)
    def retained(directory, run):
        assert directory == manager.directory / 'runs' / run_id and run['status'] == 'cancelled'
        return [{'task_id': 'CloseBlenderLid', 'episode_index': 0, 'success': False, 'video': True}]
    monkeypatch.setattr(presentation, 'robocasa_episodes', retained)
    detail = client.get(f'/api/runs/{run_id}').json()
    assert detail['status'] == 'cancelled' and not detail.get('result')
    assert detail['completed_episodes'] == client.get('/api/runs').json()['items'][0]['completed_episodes'] == 1
    assert detail['native_episodes'] == [{'task_id': 'CloseBlenderLid', 'episode_index': 0, 'success': False,
                                         'video_url': f'/api/runs/{run_id}/robocasa-videos/CloseBlenderLid/0'}]


def test_retry_preserves_attempt_and_uses_whole_native_sequence(fixture, monkeypatch):
    manager, service, plan, client = fixture
    value = service.create({'plan_id': plan['id'], 'model_id': 'current'}); stream = value['streams'][0]['stream_id']
    fake_native(manager, monkeypatch, cancel=True)
    first = service.enqueue(value['id'], stream, {})['streams'][0]['run_id']; manager.execute(first)
    assert service.get(value['id'])['streams'][0]['can_resume']
    second = service.enqueue(value['id'], stream, {}, resume=True)['streams'][0]['run_id']
    assert first != second and client.delete('/api/robocasa-serial-executions/' + value['id']).status_code == 409
    fake_native(manager, monkeypatch); manager.execute(second)
    assert service.get(value['id'])['results_complete']
    assert service.attempt(value['id'], stream, first)['result']['status'] == 'cancelled'


@pytest.mark.parametrize('fault', [None, 'task_order', 'horizon', 'seed', 'schema'])
def test_freeze_binds_compact_sequence_identity(monkeypatch, tmp_path, fault):
    import json
    protocol = get_protocol('robocasa-pretrain-default.v4')
    plan = {'protocol': {'id': protocol['id']},
            'configurations': [{'task_id': 'CloseBlenderLid'}, {'task_id': 'CloseToasterOvenDoor'}]}
    tasks = [{'task_id': 'CloseBlenderLid', 'max_steps': 900},
             {'task_id': 'CloseToasterOvenDoor', 'max_steps': 450}]
    stream = {'eval_seed': 7, 'split': 'pretrain', 'tasks': tasks}
    native = {'schema': 'robocasa-official-sequence-runtime.v2', 'runtime': {'fixture': True},
              'tasks': [{'task_id': t['task_id'], 'horizon': t['max_steps']} for t in tasks],
              'split': 'pretrain', 'gym_kwargs': {'split': 'pretrain', 'seed': 7}}
    if fault == 'task_order': native['tasks'].reverse()
    if fault == 'horizon': native['tasks'][1]['horizon'] = 900
    if fault == 'seed': native['gym_kwargs']['seed'] = 8
    if fault == 'schema': native['schema'] = 'legacy-per-task'
    binding = {'native_python': '/fixture/python', 'native_source': '/fixture/source'}
    service = object.__new__(module.RoboCasaSerialService)
    service.project, service.registry = tmp_path, SimpleNamespace(binding=lambda _: binding)
    validate_bytes = True
    def probe(argv, **kwargs):
        assert argv.count('--task') == 2 and argv[-2:] == ['--seed', '7']
        assets = {'content_digest': 'fixture', 'assets_verified': '--manifest-only' not in argv and validate_bytes}
        return SimpleNamespace(stdout=json.dumps({'7': {**native, 'assets': assets}}))
    monkeypatch.setattr(module.subprocess, 'run', probe)
    monkeypatch.setattr(module, 'process_environment', lambda _: {})
    monkeypatch.setattr(module, 'file_identity', lambda _: {'fixture': True})
    monkeypatch.setattr(module, 'driver_identity', lambda: {'fixture': True})
    if fault:
        with pytest.raises(ValueError, match='differs from the frozen sequence'):
            service.freeze(plan, [stream], {'model_id': 'current'})
    else:
        # A direct full probe retains explicit proof; interactive preparation only freezes the expectation.
        full = service.freeze(plan, [stream], {'model_id': 'current'})
        assert full['native'] == {'7': {**native, 'assets': {'content_digest': 'fixture', 'assets_verified': True}}}
        value = service.prepare_inputs(plan, [stream], {'model_id': 'current'})
        assert value['asset_scope'] == 'pinned_manifest'
        assert value['native']['7']['assets'] == {'content_digest': 'fixture'}
        assert service.freeze(plan, [stream], value) == value
        validate_bytes = False
        with pytest.raises(ValueError, match='asset check did not complete'):
            service.freeze(plan, [stream], value)


@pytest.mark.parametrize("classification,complete", [("complete", True), ("custom", True), ("complete", False)])
def test_default_score_weights_tasks_and_requires_complete_sequence(monkeypatch, classification, complete):
    from local_platform.native.execution_service import NativeExecutionService
    from local_platform.robocasa_serial.contract import DEFAULT_PROTOCOL
    rows = get_protocol(DEFAULT_PROTOCOL)["configurations"]
    scores = {row["task_id"]: float(row["groups"]["task_group"] == "atomic_seen") for row in rows}
    stream = {"task_success": scores, "metrics": {"success": sum(scores.values()) / len(scores)}}
    monkeypatch.setattr(NativeExecutionService, "_detail", lambda self, identifier: {
        "protocol_id": DEFAULT_PROTOCOL, "classification": classification, "results_complete": complete,
        "streams": [stream]})
    detail = object.__new__(module.RoboCasaSerialService).get("execution")
    if classification == "complete" and complete:
        assert detail["default_score_complete"]
        assert detail["metrics"] == {"atomic_seen": 1, "composite_seen": 0, "composite_unseen": 0, "success": 18 / 50}
    else:
        assert not detail["default_score_complete"] and detail["metrics"] == {}
