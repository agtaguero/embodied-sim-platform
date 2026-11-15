import pytest

from local_platform.generation_control.outcomes import candidate_counts, candidate_outcome


@pytest.mark.parametrize('candidate,expected', [
    ({'status': 'accepted'}, 'SUCCESS'),
    ({'status': 'error', 'reason': 'native_task_failure'}, 'EXECUTION_ERROR'),
    ({'status': 'rejected', 'reason': 'native_execution_error'}, 'EXECUTION_ERROR'),
    ({'status': 'rejected', 'reason': 'initial_physical_state_restoration_differs'}, 'EXECUTION_ERROR'),
    ({'status': 'rejected', 'reason': 'native_horizon'}, 'TASK_FAILURE'),
    ({'status': 'rejected', 'reason': 'native_task_failure'}, 'TASK_FAILURE'),
    ({'status': 'rejected', 'reason': 'source_actions_exhausted_without_native_success'}, 'TASK_FAILURE'),
    ({'status': 'rejected', 'reason': 'step_budget'}, 'NOT_EVALUATED'),
    ({'status': 'rejected', 'reason': 'unstable_initial_scene'}, 'NOT_EVALUATED'),
    ({'status': 'rejected', 'reason': 'initial_state_success'}, 'NOT_EVALUATED'),
    ({'status': 'rejected', 'reason': 'unknown_legacy_reason'}, 'NOT_EVALUATED'),
])
def test_rejections_require_explicit_native_failure_evidence(candidate, expected):
    assert candidate_outcome(candidate) == expected


def test_all_candidate_counts_reconcile_without_implied_failure():
    candidates = [{'status': 'accepted'}, {'status': 'rejected', 'reason': 'native_task_failure'},
                  {'status': 'rejected', 'reason': 'native_execution_error'},
                  {'status': 'rejected', 'reason': 'byte_budget'}, {'status': 'rejected'}]
    counts = candidate_counts(candidates)
    assert counts['accepted_episodes'] == 1
    assert counts['task_failed_candidates'] == counts['execution_error_candidates'] == 1
    assert counts['unevaluated_candidates'] == 2
    assert counts['rejected_candidates'] == 4
    assert counts['attempted_candidates'] == sum(counts['outcomes'].values()) == 5
