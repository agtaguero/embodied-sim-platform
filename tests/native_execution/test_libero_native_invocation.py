"""Frozen sequence transport and result evidence, without simulator claims."""
import copy
import json
from pathlib import Path

import pytest

from local_platform.libero_execution import native, process, results, worker
from local_platform.runners.libero import TASK_ENTRIES


@pytest.fixture
def spec(tmp_path):
    return {'project': str(Path(__file__).resolve().parents[2]), 'cwd': str(tmp_path / 'attempt'),
            'model': {'vla_key': 'oft-libero10', 'manifest_path': '/fixture/model.json',
                      'model_manifest_sha256': 'a' * 64},
            'configuration': {'schema': native.SCHEMA,
                'inputs': {'source': {}, 'tasks': [{'task_id': TASK_ENTRIES[0]['id'], 'language': 'native text'}]},
                'seed': 7, 'episodes_per_task': 3, 'episodes': 3, 'max_steps': 10,
                'environment_seed': 0, 'capture_video': False, 'run_id': 'fixture'}}


@pytest.mark.parametrize('field,value', [('seed', True), ('num_procs', 0), ('num_procs', 21),
    ('use_mp', 1), ('episodes', 4), ('max_steps', 0), ('capture_video', 'false')])
def test_invalid_native_parameters_fail_before_creating_outputs(spec, field, value):
    spec['configuration'][field] = value
    with pytest.raises(ValueError): process.prepare_workspace(spec, Path('/fixture/policy.sock'))
    assert not Path(spec['cwd']).exists()


def test_policy_and_evaluator_use_distinct_registered_interpreters(spec):
    ready = process.prepare_workspace(spec, Path('/fixture/policy.sock'))
    assert '/envs/policy-oft/bin/python' in ready['policy_argv'][0]
    assert '/envs/libero/bin/python' in ready['argv'][0]
    assert 'local_platform.libero_execution.worker' in ready['argv']
    config = json.loads((Path(spec['cwd']) / 'policy-config.json').read_text())
    assert config['instructions'] == {TASK_ENTRIES[0]['id']: 'native text'}
    assert config['seed'] == 7 and config['schema'] == 'libero-suite-policy.v1'
    with pytest.raises(FileExistsError): process.prepare_workspace(spec, Path('/fixture/another.sock'))


def test_changed_video_tool_cannot_launch_workers(spec, tmp_path):
    spec['project'] = str(tmp_path)
    path = tmp_path / '.runtimes/tools/bin/ffmpeg'; path.parent.mkdir(parents=True); path.write_bytes(b'fixture')
    spec['ffmpeg'] = {'path': str(path), **process.file_identity(path)}
    path.write_bytes(b'changed')
    with pytest.raises(ValueError, match='video tool differs'):
        process.prepare_workspace(spec, Path('/fixture/socket'))
    assert not Path(spec['cwd']).exists()


def test_libero10_checkpoint_cannot_be_routed_to_other_suites(spec):
    task = next(row for row in TASK_ENTRIES if row['suite'] != 'libero_10')
    spec['configuration']['inputs']['tasks'][0]['task_id'] = task['id']
    with pytest.raises(ValueError, match='only for LIBERO-10'): process.prepare_workspace(spec, Path('/unused'))
    assert not Path(spec['cwd']).exists()


def result_fixture(spec):
    output = Path(spec['cwd']); output.mkdir()
    spec['policy_identity'] = 'a' * 64
    config, entry = spec['configuration'], TASK_ENTRIES[0]
    cases = [{'episode_index': i, 'success': i == 0, 'steps': 1 if i == 0 else 10,
              'first_success_step': 1 if i == 0 else None, 'initial_state_sha256': 'b' * 64,
              'media': None, 'warmup_steps': 10, 'init_state_index': i,
              'termination': 'success' if i == 0 else 'horizon'} for i in range(3)]
    task = {'task_id': entry['id'], 'suite': entry['suite'], 'native_task_id': entry['native_index'],
            'status': 'completed', 'execution_errors': 0, 'requested_cases': 3, 'completed_cases': 3,
            'cases': cases,
            'metrics': {'success': 1 / 3}}
    value = {'schema': 'libero-vla-result.v1', 'configuration': config, 'policy_identity': spec['policy_identity'],
             'status': 'completed', 'execution_errors': 0, 'requested_cases': 3, 'completed_cases': 3,
             'tasks': [task], 'suites': [{'suite': entry['suite'], 'task_ids': [entry['id']], 'success_rates': [1 / 3]}],
             'policy_summary': {'model_forwards': 4}}
    return value


def test_counted_lanes_define_score_and_preserve_task_links(spec):
    value = result_fixture(spec)
    (Path(spec['cwd']) / 'native-result.json').write_text(json.dumps(value))
    result = results.collect(spec, exit_code=0)
    assert result['completed_cases'] == 3 and result['metrics'] == {'success': 1 / 3}
    assert all(row['task_id'] == TASK_ENTRIES[0]['id'] for row in result['cases'])
    assert not result['official_score_comparable'] and not result['video_decode_verified']


@pytest.mark.parametrize('fault', ['identity', 'duplicate', 'past_success', 'score', 'suite', 'warmup_success', 'missing_media'])
def test_result_rejects_changed_identity_or_invented_evidence(spec, fault):
    value = result_fixture(spec); task = value['tasks'][0]
    if fault == 'identity': value['policy_identity'] = 'foreign'
    if fault == 'duplicate': task['cases'][1]['episode_index'] = 0
    if fault == 'past_success': task['cases'][0]['steps'] = 2
    if fault == 'score': task['metrics']['success'] = .5
    if fault == 'suite': value['suites'][0]['success_rates'] = [.5]
    if fault == 'warmup_success': task['cases'][0]['first_success_step'] = 0
    if fault == 'missing_media': task['cases'][0]['media'] = {'status': 'complete'}
    (Path(spec['cwd']) / 'native-result.json').write_text(json.dumps(value))
    with pytest.raises(ValueError): results.collect(spec, exit_code=0)


def test_changed_assets_stop_worker_before_policy_connection(spec, monkeypatch):
    config = spec['configuration']
    monkeypatch.setattr(native.libero, 'source_identity', lambda: {'assets': 'changed'})
    with pytest.raises(ValueError, match='source or assets differ'):
        native.prepare(config, Path(spec['cwd']))
    assert not Path(spec['cwd']).exists()


def test_changed_language_stops_worker_before_policy_connection(spec, monkeypatch):
    from local_platform.libero_execution import reference
    monkeypatch.setattr(native.libero, 'source_identity', lambda: {'source_path': '/fixture'})
    monkeypatch.setattr(native.libero, '_configure_source', lambda *args: None)
    monkeypatch.setattr(reference, 'load_metric', lambda *args: None)
    rows = copy.deepcopy(spec['configuration']['inputs']['tasks']); rows[0]['language'] = 'changed'
    monkeypatch.setattr(native, '_tasks', lambda *args, **kwargs: (rows, []))
    spec['configuration']['inputs']['source'] = {'source_path': '/fixture'}
    with pytest.raises(ValueError, match='language differs'):
        native.prepare(spec['configuration'], Path(spec['cwd']))


def test_recording_bytes_are_bound_to_case_and_changed_video_is_rejected(spec):
    value = result_fixture(spec)
    output = Path(spec['cwd']); directory = output / 'task-0000/episode-0000'; directory.mkdir(parents=True)
    clip = directory / 'episode-0001.mp4'; clip.write_bytes(b'fixture-not-a-decodable-video')
    ref = results.artifact(clip, output)
    media_path = directory / 'media.json'
    media_path.write_text(json.dumps({'schema': 'native-evaluation-media.v1', 'outer_run_id': 'fixture',
        'camera': 'agentview', 'status': 'complete', 'partial': False,
        'clips': [{'file': clip.name, 'size_bytes': ref['size_bytes'], 'sha256': ref['sha256']}]}))
    value['tasks'][0]['cases'][0]['media'] = {'status': 'complete', 'partial': False,
                                            'manifest': results.artifact(media_path, output)}
    (output / 'native-result.json').write_text(json.dumps(value))
    result = results.collect(spec, exit_code=0)
    assert result['cases'][0]['video'] == ref and not result['video_decode_verified']
    clip.write_bytes(b'changed')
    with pytest.raises(ValueError, match='video bytes differ'): results.collect(spec, exit_code=0)


def test_worker_closes_policy_after_native_error_without_success_result(spec, monkeypatch):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    output = Path(spec['cwd']); output.mkdir()
    closed = []
    class Client:
        def __init__(self, *args): pass
        def close(self): closed.append(True)
    def fail(*args, **kwargs): raise RuntimeError('native step failed')
    monkeypatch.setattr(worker, 'prepare', lambda *args: (None, []))
    monkeypatch.setattr(worker, 'Client', Client)
    monkeypatch.setattr(worker, 'evaluate_suite', fail)
    config = copy.deepcopy(spec['configuration']); config['inputs']['source']['source_path'] = '/fixture'
    with pytest.raises(RuntimeError, match='native step failed'):
        worker.run(config, '/fixture/socket', 'fixture', output)
    assert closed == [True] and not (output / 'native-result.json').exists()
