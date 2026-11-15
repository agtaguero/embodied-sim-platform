"""Shared score summaries are verified using current robot evaluation cases."""
import pytest
from local_platform.runs.results import validate_worker_result, validate_evaluation_score
from tests.models.test_vla_scoring import evidence


@pytest.mark.parametrize("field,value", [
    ("mean_reward", 999999.), ("mean_steps", 0), ("total_steps", 0),
    ("success_rate", .9), ("episodes", 3), ("completed_episodes", 1),
    ("duration_seconds", -1), ("duration_seconds", float("inf")),
    ("duration_seconds", True), ("mean_reward", float("nan")),
])
def test_rejects_tampered_summary(field, value):
    result, spec, binding = evidence()
    validate_worker_result(result, spec, binding)
    result["summary"][field] = value
    with pytest.raises((RuntimeError, ValueError)):
        validate_worker_result(result, spec, binding)


def test_unsupported_old_protocol_has_no_baseline_fallback():
    with pytest.raises(RuntimeError, match="旧评测协议"):
        validate_evaluation_score({}, {"benchmark_id": "mujoco"}, {"policy": {}})
