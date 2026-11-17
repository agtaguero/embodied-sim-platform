"""40x50 coverage, independent suite streams and explicit custom budgets."""
from pathlib import Path

import pytest

from local_platform.evaluation_protocols import ProtocolError, expand_plan, get_protocol, inspect_sources
from local_platform.libero_execution.contract import PROTOCOL_ID, execution_contract


def plan(**kwargs):
    return expand_plan(PROTOCOL_ID, groups={'suite': ['libero_10']}, **kwargs)


def test_four_suite_defaults_bind_all_2000_official_initial_states():
    protocol = get_protocol(PROTOCOL_ID)
    selected = expand_plan(PROTOCOL_ID)
    assert selected['classification'] == 'complete' and selected['requested_cases'] == 2000
    assert protocol['defaults']['episodes'] == 50
    assert protocol['defaults']['warmup_action'] == [0, 0, 0, 0, 0, 0, -1]
    assert protocol['defaults']['warmup_steps'] == 10
    assert protocol['defaults']['camera_height'] == protocol['defaults']['camera_width'] == 256
    result = execution_contract(selected)
    assert [s['suite'] for s in result['streams']] == ['libero_spatial', 'libero_object', 'libero_goal', 'libero_10']
    assert [s['max_steps'] for s in result['streams']] == [220, 280, 300, 520]
    assert all(s['eval_seed'] == 7 and s['environment_seed'] == 0 and s['requested_cases'] == 500
               and s['episodes_per_task'] == 50 and len(s['task_ids']) == 10 for s in result['streams'])
    assert len({c for s in result['streams'] for c in s['case_ids']}) == 2000
    assert {c['policy_seed'] for c in selected['cases']} == {7}
    assert {c['scenario']['init_state_index'] for c in selected['cases']} == set(range(50))
    assert not result['official_score_available']
    assert result['retry_rule'] == 'restart_selected_suite_from_first_task_with_fresh_policy'


def test_subset_and_custom_seed_streams_preserve_task_order():
    subset = plan()
    assert subset['classification'] == 'official_subset' and subset['requested_cases'] == 500
    selected = plan(overrides={'episodes': 3, 'max_steps': 7, 'eval_seeds': [17, 4]})
    result = execution_contract(selected)
    assert selected['classification'] == 'custom'
    assert [row['eval_seed'] for row in result['streams']] == [4, 17]
    assert all(len(row['task_ids']) == 10 and row['requested_cases'] == 30 for row in result['streams'])
    assert result['streams'][0]['task_ids'] == [c['task_id'] for c in selected['configurations']]
    assert len({case for row in result['streams'] for case in row['case_ids']}) == 60


@pytest.mark.parametrize('overrides', [{'num_procs': 2}, {'use_mp': True}, {'episodes': 51},
    {'initial_state_indices': [2, 4]}, {'warmup_steps': 5}, {'environment_seed': 7}])
def test_unsupported_rule_changes_fail_during_planning(overrides):
    with pytest.raises(ProtocolError): plan(overrides=overrides)


def test_missing_dependencies_block_execution_without_erasing_cases():
    selected = plan(dependency_blockers={'*': ['missing required asset']})
    assert selected['requested_cases'] == 500
    with pytest.raises(ValueError, match='dependency blockers'): execution_contract(selected)


@pytest.mark.parametrize('old', ['libero-benchmark-default.v1', 'libero-benchmark-default.v2'])
def test_historical_plan_cannot_enter_new_suite(old):
    with pytest.raises(ValueError, match='new 40x50'):
        execution_contract(expand_plan(old, groups={'suite': ['libero_10']}))


@pytest.mark.native
def test_descriptor_matches_locked_environment_and_all_task_files():
    source = Path(__file__).resolve().parents[2] / '.runtimes/sources/libero-source'
    if not source.is_dir(): pytest.skip('Locked native source is not installed')
    result = inspect_sources(PROTOCOL_ID, {'libero': source}, include_task_files=True)
    assert result['all_listed_files_match'], result
    assert len(result['files']) == 83
