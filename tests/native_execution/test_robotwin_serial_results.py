"""Result identity and native admission mapping; video fixtures are not media QA."""
import json

import pytest

from local_platform.evaluation_protocols import expand_plan, get_protocol, list_protocols
from local_platform.robotwin_serial.contract import PROTOCOL_ID, execution_contract
from local_platform.robotwin_serial.results import collect


def test_native_protocol_scope_and_custom_instruction_count():
    protocol = get_protocol(PROTOCOL_ID)
    assert protocol['expected_cases'] == 10000
    assert len(protocol['configurations']) == 100 and protocol['defaults']['episodes'] == 100
    assert 'robotwin-easy-hard.v2' not in {row['id'] for row in list_protocols()}
    assert get_protocol('robotwin-easy-hard.v2')['execution_contract']['instruction_generator_test_num'] == 100
    plan = expand_plan(PROTOCOL_ID, task_ids=['stack_blocks_two'], overrides={'episodes': 2})
    contract = execution_contract(plan)
    assert plan['classification'] == 'custom' and plan['requested_cases'] == 4
    assert [row['instruction_generator_test_num'] for row in contract['streams']] == [2, 2]
    assert all(row['max_steps'] == 800 for row in contract['streams'])
    with pytest.raises(ValueError, match='test_num'):
        execution_contract(expand_plan(PROTOCOL_ID, task_ids=['stack_blocks_two'], overrides={'episodes': 101}))
    with pytest.raises(ValueError, match='only permits'):
        expand_plan(PROTOCOL_ID, task_ids=['stack_blocks_two'], overrides={'max_steps': 1})


@pytest.fixture
def evidence(tmp_path):
    config = {'task': 'stack_blocks_two', 'difficulty': 'easy', 'episodes': 2, 'eval_seed': 0}
    spec = {'cwd': str(tmp_path), 'configuration': config, 'model_identity': 'a'*64,
            'native_identity': {'fixture': True}, 'request_sha256': 'b'*64, 'max_steps': 800}
    episodes = [{'task_name': config['task'], 'episode_index': i, 'seed': seed, 'success': i == 0,
                 'native_action_counter': 20, 'native_step_limit': 800, 'instruction': 'stack blocks'}
                for i, seed in enumerate((100001, 100003))]
    excluded = {**episodes[0], 'seed': 100000, 'success': False, 'native_action_counter': 0}
    result = {'schema': 'robotwin-serial-native-result.v1', 'invocation': config,
              'model_identity': spec['model_identity'], 'request_sha256': spec['request_sha256'],
              'runtime_identity': spec['native_identity'], 'callback_errors': [], 'completed_episodes': 2,
              'requested_episodes': 2, 'trials': [excluded, *episodes], 'episodes': episodes,
              'excluded_rollouts': 1, 'successes': 1, 'next_seed': 100004}
    for i in range(2):
        (tmp_path/f'episode{i}.mp4').write_bytes(f'fixture-video-{i}'.encode())
    return spec, result, tmp_path/'native-result.json'


def test_native_admission_not_callback_count_selects_video(evidence):
    spec, result, path = evidence
    path.write_text(json.dumps(result))
    value = collect(spec, exit_code=0)
    assert value['completed_cases'] == 2 and value['excluded_rollouts'] == 1
    assert value['metrics'] == {'success': .5} and value['execution_errors'] == 0
    assert [row['seed'] for row in value['cases']] == [100001, 100003]
    assert value['cases'][0]['video']['path'].endswith('/episode0.mp4')
    assert not value['video_decode_verified'] and not value['official_score_comparable']


@pytest.mark.parametrize('field,value', [('request_sha256','wrong'), ('model_identity','wrong'),
    ('invocation',{}), ('runtime_identity',{}), ('successes',2), ('completed_episodes',1),
    ('excluded_rollouts',0), ('next_seed',100000), ('callback_errors',['ignored upstream error'])])
def test_altered_or_incomplete_native_result_is_rejected(evidence, field, value):
    spec, result, path = evidence
    result[field] = value
    path.write_text(json.dumps(result))
    with pytest.raises(ValueError):
        collect(spec, exit_code=0)


@pytest.mark.parametrize('kind', ['missing', 'extra', 'empty', 'redirect'])
def test_native_media_must_match_exact_admitted_episodes(evidence, tmp_path, kind):
    spec, result, path = evidence
    path.write_text(json.dumps(result))
    video = tmp_path/'episode1.mp4'
    if kind == 'extra':
        (tmp_path/'episode2.mp4').write_bytes(b'extra')
    elif kind == 'empty':
        video.write_bytes(b'')
    else:
        video.unlink()
        if kind == 'redirect':
            video.symlink_to(tmp_path/'episode0.mp4')
    with pytest.raises((ValueError, FileNotFoundError)):
        collect(spec, exit_code=0)


def test_nonzero_native_exit_never_becomes_task_failure(evidence):
    spec, _, _ = evidence
    with pytest.raises(ValueError, match='exit 7'):
        collect(spec, exit_code=7)


def test_default_streams_partition_the_full_plan_by_task_and_difficulty():
    plan = expand_plan(PROTOCOL_ID)
    streams = execution_contract(plan)["streams"]
    pairs = {(stream["task_id"], stream["difficulty"]) for stream in streams}
    assert len(streams) == len(pairs) == 100
    assert {difficulty for _, difficulty in pairs} == {"easy", "hard"}
    assert len({task for task, _ in pairs}) == 50
    assert all(stream["eval_seed"] == 0 and stream["instruction_generator_test_num"] == 100
               for stream in streams)
    assert [case for stream in streams for case in stream["case_ids"]] == [
        case["case_id"] for case in plan["cases"]]
    assert "robotwin-serial-native.v3" not in {row["id"] for row in list_protocols()}
