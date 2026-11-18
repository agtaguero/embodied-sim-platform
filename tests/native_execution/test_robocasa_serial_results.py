"""Synthetic files test exact native outcome/video association, not decoding."""
import json
from pathlib import Path

import pytest

from local_platform.robocasa_execution.reference import task_result
from local_platform.evaluation_protocols import digest
from local_platform.robocasa_serial.results import collect


@pytest.fixture
def saved(tmp_path):
    config = {'tasks': [{'task_id': 'TaskA', 'episodes': 2, 'max_steps': 900}], 'split': 'pretrain', 'eval_seed': 7}
    folder = tmp_path / 'evals_1.5/pretrain/TaskA/2026-11-09-12-00'; folder.mkdir(parents=True)
    (folder / 'stats.json').write_text(json.dumps({'num_episodes': 2, 'success_rate': .5}))
    for index, outcome in enumerate(('success', 'failure')):
        (folder / f'rollout_{index}_{outcome}.mp4').write_bytes(b'synthetic-not-video')
    evidence = tmp_path / 'native-initial-states'; evidence.mkdir()
    states = []
    for index in range(2):
        payload = {'schema': 'robocasa-native-initial-state.v1', 'sim_state_size': 4,
                   'sim_state_dtype': 'float64_le', 'native_timestep': 0,
                   **{key: str(index) * 64 for key in ('sim_state_sha256', 'xml_sha256',
                       'episode_metadata_sha256', 'numpy_rng_sha256', 'environment_rng_sha256')}}
        states.append({**payload, 'episode_index': index, 'initial_state_sha256': digest(payload)})
    (evidence / 'TaskA.json').write_text(json.dumps({'task_id': 'TaskA', 'split': 'pretrain', 'episodes': states}))
    result = {'schema': 'robocasa-native-sequence-result.v1', 'invocation': config,
              'model_identity': 'a'*64, 'request_sha256': 'b'*64, 'runtime_identities': {'TaskA': {}},
              'tasks': [task_result(tmp_path, 'TaskA', 'pretrain', 2)], 'completed_episodes': 2, 'successes': 1}
    (tmp_path / 'native-result.json').write_text(json.dumps(result))
    spec = {'cwd': str(tmp_path), 'configuration': config, 'model_identity': 'a'*64,
            'request_sha256': 'b'*64, 'native_identity': {'TaskA': {}}}
    return spec, result, folder


def test_exact_task_episode_outcomes_keep_native_aggregate(saved):
    spec, _, folder = saved
    value = collect(spec, exit_code=0)
    assert value['completed_cases'] == 2 and value['metrics']['success'] == .5
    assert value['task_success'] == {'TaskA': .5}
    assert [row['success'] for row in value['cases']] == [True, False]
    assert value['cases'][1]['video']['path'] == str(folder / 'rollout_1_failure.mp4')
    assert not value['video_decode_verified'] and not value['official_score_comparable']


@pytest.mark.parametrize('fault', ['exit', 'request', 'runtime', 'stats', 'missing_video', 'contradictory_video'])
def test_incomplete_or_mismatched_native_artifacts_are_not_results(saved, fault):
    spec, result, folder = saved
    if fault == 'request': result['request_sha256'] = 'f'*64
    if fault == 'runtime': result['runtime_identities'] = {}
    if fault == 'stats': (folder / 'stats.json').write_text(json.dumps({'num_episodes': 2, 'success_rate': 1}))
    if fault == 'missing_video': (folder / 'rollout_1_failure.mp4').unlink()
    if fault == 'contradictory_video': (folder / 'rollout_1_success.mp4').write_bytes(b'wrong')
    (Path(spec['cwd']) / 'native-result.json').write_text(json.dumps(result))
    with pytest.raises(ValueError): collect(spec, exit_code=1 if fault == 'exit' else 0)


@pytest.mark.parametrize('fault', ['missing', 'order', 'checksum', 'task', 'incomplete_resealed'])
def test_initial_evidence_is_required_and_bound_to_original_case(saved, fault):
    spec, _, _ = saved
    path = Path(spec['cwd']) / 'native-initial-states/TaskA.json'
    value = json.loads(path.read_text())
    if fault == 'missing': path.unlink()
    else:
        if fault == 'order': value['episodes'].reverse()
        if fault == 'checksum': value['episodes'][0]['sim_state_sha256'] = 'f' * 64
        if fault == 'task': value['task_id'] = 'AnotherTask'
        if fault == 'incomplete_resealed':
            row = value['episodes'][0]
            row.pop('xml_sha256')
            row['initial_state_sha256'] = digest({k: v for k, v in row.items() if k not in {'initial_state_sha256', 'episode_index'}})
        path.write_text(json.dumps(value))
    with pytest.raises((ValueError, FileNotFoundError)): collect(spec, exit_code=0)
