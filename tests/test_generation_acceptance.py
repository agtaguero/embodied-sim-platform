import copy

import pytest

from local_platform.generation.acceptance import (
    ADMISSION_POLICY, admission_display_fields, admission_evidence_fields,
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
    {'acceptance_policy': 'unknown'}, {'quantity_shortfall': None},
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
