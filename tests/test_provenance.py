import copy
import importlib.metadata
import sys

import pytest

from local_platform.runs.results import validate_worker_result


@pytest.fixture
def evidence():
    spec = dict(benchmark_id="classic-control", task_id="CartPole-v1", backend_id="cpu", policy_id="random", episodes=1, max_steps=30, seed=42)
    binding = dict(runtime_id="local", python=sys.executable, python_version=sys.version.split()[0], versions={"gymnasium": importlib.metadata.version("gymnasium")})
    result = dict(validation_kind="environment_smoke_test", trajectory=[], summary={},
                  episodes=[dict(episode=1, seed=42, reward=1.0, steps=3, success=None, terminated=False, truncated=True)],
                  provenance=dict(benchmark="classic-control", task="CartPole-v1", backend="cpu", policy="random", seed=42,
                                  versions=dict(binding["versions"]), python=binding["python_version"], executable=binding["python"],
                                  is_mock=False, eligible_for_comparison=False))
    return result, spec, binding


@pytest.mark.parametrize("field,value", [
    ("benchmark", "mujoco"), ("task", "Pendulum-v1"), ("backend", "physx"),
    ("policy", "zero"), ("seed", 43), ("python", "0.0.0"),
    ("executable", "/another/python"), ("is_mock", True), ("eligible_for_comparison", True),
    ("versions", {}),
])
def test_result_cannot_claim_another_execution_identity(evidence, field, value):
    result, spec, binding = evidence
    validate_worker_result(result, spec, binding)
    altered = copy.deepcopy(result)
    altered["provenance"][field] = value
    with pytest.raises((ValueError, RuntimeError)):
        validate_worker_result(altered, spec, binding)


@pytest.mark.parametrize("field,value", [("episode", 2), ("seed", 99), ("steps", 31), ("reward", float("nan"))])
def test_episode_must_match_plan(evidence, field, value):
    result, spec, binding = evidence
    result["episodes"][0][field] = value
    with pytest.raises((ValueError, RuntimeError)):
        validate_worker_result(result, spec, binding)
