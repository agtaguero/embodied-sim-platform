"""Synthetic files test exact native outcome/video association, not decoding."""
import json
from pathlib import Path

import pytest

from local_platform.robocasa_execution.reference import task_result
from local_platform.robocasa_serial.results import collect


@pytest.fixture
def saved(tmp_path):
    config = {'tasks': [{'task_id': 'TaskA', 'episodes': 2, 'max_steps': 900}], 'split': 'pretrain', 'eval_seed': 7}
    folder = tmp_path / 'evals_1.5/pretrain/TaskA/2026-11-09-12-00'; folder.mkdir(parents=True)
    (folder / 'stats.json').write_text(json.dumps({'num_episodes': 2, 'success_rate': .5}))
    for index, outcome in enumerate(('success', 'failure')):
        (folder / f'rollout_{index}_{outcome}.mp4').write_bytes(b'synthetic-not-video')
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
