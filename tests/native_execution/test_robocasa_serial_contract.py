"""Metadata planning only; no model qualification or native acceptance."""
from collections import Counter

import pytest

from local_platform.evaluation_protocols import get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.robocasa_serial.contract import execution_contract, PROTOCOL_IDS, RETRY


@pytest.mark.parametrize('identifier', sorted(PROTOCOL_IDS))
def test_official_scope_is_one_continuous_2500_case_sequence(tmp_path, identifier):
    plans = ProtocolPlanService(tmp_path)
    protocol = get_protocol(identifier)
    record = plans.create({'name': 'Official sequence', 'selection': {
        'protocol_id': identifier, 'expected_sha256': protocol['sha256']}})
    plan = plans.get(record['id'], full=True)['plan']
    contract = execution_contract(plan)
    assert plan['requested_cases'] == 2500
    assert len(contract['streams']) == 1
    stream = contract['streams'][0]
    assert stream['split'] == 'pretrain'
    assert Counter(row['groups']['task_group'] for row in protocol['configurations']) == {
        'atomic_seen': 18, 'composite_seen': 16, 'composite_unseen': 16}
    assert {task['episodes'] for task in stream['tasks']} == {50}
    assert (min(task['max_steps'] for task in stream['tasks']), max(task['max_steps'] for task in stream['tasks'])) == (450, 4350)
    assert len(stream['tasks']) == 50 and stream['requested_cases'] == 2500
    assert stream['native_cases'] == 2500 and stream['eval_seed'] == 7
    assert [r['task_id'] for r in stream['tasks']] == [r['task_id'] for r in protocol['configurations']]
    assert contract['retry_rule'] == RETRY and not contract['official_score_available']


def test_custom_subset_keeps_task_order_and_separate_seed_rng_streams(tmp_path):
    plans = ProtocolPlanService(tmp_path)
    identifier = 'robocasa-pretrain-default.v4'; protocol = get_protocol(identifier)
    tasks = [r['id'] for r in protocol['configurations'][:2]]
    record = plans.create({'name': 'Custom sequence', 'selection': {'protocol_id': identifier,
        'expected_sha256': protocol['sha256'], 'configuration_ids': tasks,
        'overrides': {'episodes': 2, 'eval_seeds': [7, 8]}}})
    plan = plans.get(record['id'], full=True)['plan']
    assert plan['classification'] == 'custom' and plan['requested_cases'] == 8
    streams = execution_contract(plan)['streams']
    assert [row['eval_seed'] for row in streams] == [7, 8]
    assert all(row['requested_cases'] == 4 and row['native_cases'] == 100 for row in streams)
    assert not set(streams[0]['case_ids']) & set(streams[1]['case_ids'])
    assert all([task['task_id'] for task in row['tasks']] == tasks for row in streams)
