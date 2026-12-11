import copy

import pytest

from local_platform.generation.acceptance import (
    ADMISSION_POLICY, FORMAL_POLICY, admission_display_fields, admission_evidence_fields,
    evidence_meets_minimum,
)


@pytest.mark.parametrize('count', [1, 6, 9, 10, 11])
@pytest.mark.parametrize('official_mimicgen', [False, True])
def test_positive_audited_count_is_admitted_with_its_original_target(count, official_mimicgen):
    evidence = dict(accepted_episodes=count, **admission_evidence_fields(
        count, shortfall_reason='candidate_budget'))
    assert evidence_meets_minimum(evidence, official_mimicgen=official_mimicgen)
    assert evidence['acceptance_policy'] == ADMISSION_POLICY
    assert evidence['target_reached'] is (count >= 10)
    assert evidence['status'] == ('passed' if count >= 10 else 'accepted_partial')
    public = admission_display_fields(evidence)
    assert public['validation_accepted_episodes'] == count
    assert public['validation_target_episodes'] == 10
    assert public['validation_quantity_shortfall'] is (count < 10)
    if count < 10:
        assert evidence['quantity_shortfall'] == {'actual': count, 'target': 10, 'reason': 'candidate_budget'}
        assert f'已验证{count}条成功轨迹' in public['validation_note']


@pytest.mark.parametrize('count', [0, -1, True, 1.0])
def test_zero_or_noninteger_success_never_gets_admission_evidence(count):
    with pytest.raises(ValueError, match='at least one'):
        admission_evidence_fields(count, shortfall_reason='candidate_budget')


def test_partial_requires_real_shortfall_and_formal_request():
    with pytest.raises(ValueError, match='shortfall reason'):
        admission_evidence_fields(6)
    with pytest.raises(ValueError, match='formal target'):
        admission_evidence_fields(1, 1)
    evidence = dict(accepted_episodes=10, **admission_evidence_fields(10, 20, shortfall_reason='wall_time_budget'))
    assert evidence['status'] == 'accepted_partial' and evidence['formal_target_episodes'] == 20


@pytest.mark.parametrize('changes', [
    {'accepted_episodes': 0}, {'accepted_episodes': True}, {'target_reached': True},
    {'formal_target_episodes': 1}, {'minimum_successful_episodes': True},
    {'status': 'passed'}, {'validation_scope': 'diagnostic'},
    {'acceptance_policy': 'unknown'}, {'acceptance_policy': []}, {'quantity_shortfall': None},
    {'quantity_shortfall': {'actual': 5, 'target': 10, 'reason': 'candidate_budget'}},
    {'quantity_shortfall': {'actual': 6, 'target': 10, 'reason': ''}},
])
def test_inconsistent_or_diagnostic_partial_evidence_stays_blocked(changes):
    evidence = dict(accepted_episodes=6, **admission_evidence_fields(6, shortfall_reason='candidate_budget'))
    evidence.update(copy.deepcopy(changes))
    assert not evidence_meets_minimum(evidence)
    assert not admission_display_fields(evidence)


def test_legacy_quantity_is_not_relabelled_as_new_policy():
    assert admission_display_fields({'status': 'passed', 'accepted_episodes': 1}) == {}
    assert not evidence_meets_minimum({'status': 'accepted_partial', 'accepted_episodes': 1})


def test_formal_evidence_keeps_the_historical_default_and_requires_an_integer_minimum():
    evidence = dict(status='passed', accepted_episodes=10, acceptance_policy=FORMAL_POLICY)
    assert evidence_meets_minimum(evidence)
    assert evidence_meets_minimum(dict(evidence, minimum_successful_episodes=10))
    assert not evidence_meets_minimum(dict(evidence, minimum_successful_episodes=10.0))


def offline_evidence(count=2, original_target=2, original_status='passed'):
    return dict(accepted_episodes=count, **admission_evidence_fields(
        count, shortfall_reason='Original diagnostic target; no new native execution'),
        validation_scope='offline_admission', assessment_target_episodes=10,
        target_basis='current_policy_reference_not_original_run_target',
        native_execution_performed=False, original_validation_scope='diagnostic',
        original_target_episodes=original_target, original_accepted_episodes=count,
        original_target_reached=count >= original_target, original_status=original_status)


@pytest.mark.parametrize('count,original_target,status', [
    (1, 1, 'passed'), (2, 2, 'passed'), (9, 9, 'passed'),
    (1, 2, 'partial'), (1, 2, 'failed'),
])
def test_offline_admission_preserves_diagnostic_facts(count, original_target, status):
    evidence = offline_evidence(count, original_target, status)
    before = copy.deepcopy(evidence)
    assert evidence_meets_minimum(evidence)
    public = admission_display_fields(evidence)
    assert evidence == before
    assert public['validation_accepted_episodes'] == count
    assert public['validation_target_episodes'] == 10
    assert public['validation_quantity_shortfall'] is True
    assert f'{count}/{original_target}条成功轨迹' in public['validation_note']
    assert f'原状态：{status}' in public['validation_note']
    assert f'本次离线准入按{count}/10条比较' in public['validation_note']
    assert '未新增原生运行' in public['validation_note']
    assert '正式' not in public['validation_note']


@pytest.mark.parametrize('changes', [
    {'validation_scope': 'diagnostic'}, {'validation_scope': 'formal'},
    {'validation_scope': None}, {'validation_scope': 'renamed_diagnostic'},
    {'assessment_target_episodes': 20}, {'assessment_target_episodes': True},
    {'assessment_target_episodes': 10.0}, {'formal_target_episodes': 20},
    {'native_execution_performed': True}, {'native_execution_performed': 0},
    {'original_validation_scope': 'formal'}, {'original_target_episodes': 0},
    {'original_target_episodes': 10}, {'original_target_episodes': True},
    {'original_target_episodes': 2.0}, {'original_accepted_episodes': 1},
    {'original_accepted_episodes': 2.0}, {'original_accepted_episodes': True},
    {'original_target_reached': False}, {'original_target_reached': 1},
    {'original_status': 'partial'}, {'original_status': 'unknown'},
    {'target_basis': 'original_run_target'}, {'acceptance_policy': None},
    {'status': 'passed'}, {'accepted_episodes': 0},
])
def test_inconsistent_offline_admission_cannot_relabel_diagnostics(changes):
    evidence = offline_evidence()
    evidence.update(changes)
    assert not evidence_meets_minimum(evidence)
    assert admission_display_fields(evidence) == {}


@pytest.mark.parametrize('field', [
    'assessment_target_episodes', 'formal_target_episodes', 'target_basis',
    'native_execution_performed', 'original_validation_scope', 'original_target_episodes',
    'original_accepted_episodes', 'original_target_reached', 'original_status',
])
def test_offline_admission_requires_explicit_original_facts(field):
    evidence = offline_evidence()
    del evidence[field]
    assert not evidence_meets_minimum(evidence)


def test_scope_rename_alone_does_not_admit_diagnostic_data():
    evidence = dict(accepted_episodes=2, validation_scope='offline_admission',
                    **admission_evidence_fields(2, shortfall_reason='diagnostic'))
    assert not evidence_meets_minimum(evidence)
    assert not evidence_meets_minimum(offline_evidence(1, 2, 'passed'))
    assert not evidence_meets_minimum(offline_evidence(3, 2, 'passed'))


@pytest.mark.parametrize('diagnostics', [1, 2])
def test_offline_admission_discloses_separate_diagnostics_without_counting_them(diagnostics):
    evidence = offline_evidence(1, 2, 'failed')
    evidence['diagnostic_native_executions'] = diagnostics
    before = copy.deepcopy(evidence)
    assert evidence_meets_minimum(evidence)
    public = admission_display_fields(evidence)
    assert evidence == before
    assert public['validation_accepted_episodes'] == 1
    assert '原状态：failed' in public['validation_note']
    assert '按1/10条比较' in public['validation_note']
    assert f'另做{diagnostics}次原生诊断，诊断数据未计入准入' in public['validation_note']
    assert '未新增原生运行' not in public['validation_note']


@pytest.mark.parametrize('diagnostics', [-1, True, 1.0, '1', None])
def test_invalid_separate_diagnostic_count_blocks_offline_admission(diagnostics):
    evidence = offline_evidence(1, 2, 'failed')
    evidence['diagnostic_native_executions'] = diagnostics
    assert not evidence_meets_minimum(evidence)
    assert admission_display_fields(evidence) == {}
