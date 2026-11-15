"""Native defaults, explicit custom deviations and whole-sequence retries."""
from pathlib import Path

import pytest

from local_platform.evaluation_protocols import ProtocolError, expand_plan, get_protocol, inspect_sources
from local_platform.libero_execution.contract import PROTOCOL_ID, execution_contract


def plan(**kwargs):
    return expand_plan(PROTOCOL_ID, groups={'suite': ['libero_10']}, **kwargs)


def test_original_parallel_defaults_are_frozen_with_separate_suite_reporting():
    protocol = get_protocol(PROTOCOL_ID)
    assert protocol['defaults']['episodes'] == protocol['defaults']['num_procs'] == 20
    assert protocol['defaults']['use_mp'] is True and protocol['execution']['start_method'] == 'spawn'
    assert protocol['defaults']['max_steps'] == 600 and protocol['defaults']['warmup_steps'] == 5
    assert protocol['expected_cases'] == 2600
    selected = plan()
    assert selected['classification'] == 'official_subset' and selected['requested_cases'] == 200
    result = execution_contract(selected)
    assert len(result['streams']) == 1 and not result['official_score_available']
    stream = result['streams'][0]
    assert stream['task_ids'] == [row['task_id'] for row in selected['configurations']]
    assert stream['case_ids'] == [row['case_id'] for row in selected['cases']]
    assert stream['episodes_per_task'] == 20 and stream['use_mp'] and stream['num_procs'] == 20
    assert {row['policy_seed'] for row in selected['cases']} == {10000}
    assert result['retry_rule'] == 'restart_all_selected_tasks_from_original_seed_with_fresh_policy'
    assert 'each suite separately' in selected['statistics']['aggregation']


def test_custom_parallelism_and_seed_streams_never_split_policy_by_task():
    selected = plan(overrides={'episodes': 3, 'max_steps': 7, 'num_procs': 2, 'eval_seeds': [17, 4]})
    result = execution_contract(selected)
    assert selected['classification'] == 'custom'
    assert {'episodes', 'max_steps', 'num_procs', 'eval_seeds'} <= {row['field'] for row in selected['deviations']}
    assert [row['eval_seed'] for row in result['streams']] == [4, 17]
    assert all(len(row['task_ids']) == 10 and row['requested_cases'] == 30 for row in result['streams'])
    assert len({case for row in result['streams'] for case in row['case_ids']}) == 60
    serial = plan(overrides={'use_mp': False})
    assert serial['classification'] == 'custom'
    assert execution_contract(serial)['streams'][0]['use_mp'] is False


@pytest.mark.parametrize('overrides', [{'num_procs': 0}, {'num_procs': 21}, {'num_procs': True},
    {'use_mp': 0}, {'initial_state_indices': [2, 4]}, {'warmup_steps': 10}])
def test_unsupported_native_rule_changes_fail_during_planning(overrides):
    with pytest.raises(ProtocolError): plan(overrides=overrides)


@pytest.mark.parametrize('identifier', ['libero-benchmark-default.v1', 'simpler-octo-bridge.v1'])
def test_parallel_override_does_not_leak_into_other_protocols(identifier):
    with pytest.raises(ProtocolError, match='Unknown protocol override'):
        expand_plan(identifier, overrides={'use_mp': False})


def test_missing_dependencies_block_execution_without_erasing_cases():
    selected = plan(dependency_blockers={'*': ['missing required asset']})
    assert selected['requested_cases'] == 200
    with pytest.raises(ValueError, match='dependency blockers'): execution_contract(selected)


def test_old_serial_plan_cannot_enter_original_sequence():
    old = expand_plan('libero-benchmark-default.v1', groups={'suite': ['libero_10']})
    with pytest.raises(ValueError, match='new v2 benchmark plan'): execution_contract(old)


@pytest.mark.native
def test_new_descriptor_matches_locked_installed_reference_files():
    source = Path(__file__).resolve().parents[2] / '.runtimes/sources/libero-source'
    if not source.is_dir(): pytest.skip('Locked native source is not installed')
    result = inspect_sources(PROTOCOL_ID, {'libero': source})
    assert result['all_listed_files_match'], result
    assert any(row['path'].endswith('venv.py') for row in result['files'])
