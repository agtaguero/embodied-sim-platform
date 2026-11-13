"""Separate native task results from execution errors and rejected inputs.

The candidate ledger retains provider reasons verbatim. Unknown reasons do not
become task failures, and a budget stop is never an observed native failure.
"""

OUTCOMES = ("SUCCESS", "TASK_FAILURE", "EXECUTION_ERROR", "NOT_EVALUATED")
TASK_FAILURE_REASONS = frozenset({
    "native_task_failure", "native_terminated", "native_horizon", "motion_plan_failed",
    "source_actions_exhausted_without_native_success",
    "all_source_actions_executed_without_final_native_success",
    "native_termination_before_source_exhausted",
})
EXECUTION_ERROR_REASONS = frozenset({
    "native_execution_error", "initial_physical_state_restoration_differs",
    "episode_already_completed", "empty_trajectory", "command_out_of_bounds",
})


def candidate_outcome(candidate):
    if candidate.get("status") == "accepted":
        return "SUCCESS"
    reason = candidate.get("reason")
    if candidate.get("status") == "error" or reason in EXECUTION_ERROR_REASONS:
        return "EXECUTION_ERROR"
    if reason in TASK_FAILURE_REASONS:
        return "TASK_FAILURE"
    return "NOT_EVALUATED"


def candidate_counts(candidates):
    outcomes = dict.fromkeys(OUTCOMES, 0)
    for candidate in candidates:
        outcomes[candidate_outcome(candidate)] += 1
    return {"accepted_episodes": outcomes["SUCCESS"], "attempted_candidates": len(candidates),
            "rejected_candidates": len(candidates) - outcomes["SUCCESS"],
            "task_failed_candidates": outcomes["TASK_FAILURE"],
            "execution_error_candidates": outcomes["EXECUTION_ERROR"],
            "unevaluated_candidates": outcomes["NOT_EVALUATED"], "outcomes": outcomes}
