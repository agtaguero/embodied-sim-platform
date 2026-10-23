"""Control-plane rejection of contradictory fixed-protocol score artifacts."""
import copy
import sys

import pytest

from local_platform.model_control import PROTOCOL, digest
from local_platform.server import validate_worker_result


def evidence():
    spec = {key: PROTOCOL[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed")}
    spec.update(policy_id="registered_model", purpose="model_evaluation", _policy_epoch="current-epoch")
    policy = {"model_id": "checkpoint", "model_manifest_sha256": "a" * 64, "weights_sha256": "b" * 64,
              "protocol": copy.deepcopy(PROTOCOL), "protocol_sha256": digest(PROTOCOL)}
    binding = {"python": sys.executable, "python_version": sys.version.split()[0],
               "versions": {"gymnasium": "1.4.0", "mujoco": "3.16.0"}, "policy": policy}
    provenance = {key: spec[key + "_id"] for key in ("benchmark", "task", "backend", "policy")}
    provenance.update(seed=spec["seed"], python=binding["python_version"], executable=sys.executable,
                      versions=binding["versions"], is_mock=False, eligible_for_comparison=True,
                      **{key: value for key, value in policy.items() if key != "protocol"},
                      evaluation_protocol=copy.deepcopy(PROTOCOL), policy_epoch="current-epoch",
                      inference_mode="REMOTE_GRPC", policy_process_separation=True,
                      case_coverage=1.0, policy_error_cases=0)
    episodes = [dict(episode=i + 1, seed=100000 + i, case_id=f"case-{100000 + i}", steps=200, reward=200.0,
                     success=True, terminated=False, truncated=True, outcome="SUCCESS", policy_error=None) for i in range(10)]
    result = dict(validation_kind="model_evaluation", episodes=episodes, provenance=provenance, trajectory=[],
                  summary=dict(episodes=10, completed_episodes=10, mean_reward=200., mean_steps=200.,
                               total_steps=2000, success_rate=1., duration_seconds=3.0))
    return result, spec, binding


def test_valid_full_coverage_and_valid_policy_failure():
    result, spec, binding = evidence()
    validate_worker_result(result, spec, binding)
    result["episodes"][0].update(steps=0, reward=0., success=False, truncated=False,
                                 outcome="POLICY_ERROR", policy_error="Prediction failed after command acceptance")
    result["summary"].update(mean_reward=180., mean_steps=180., total_steps=1800, success_rate=.9)
    result["provenance"]["policy_error_cases"] = 1
    validate_worker_result(result, spec, binding)
    # A genuine early native termination is a complete, unsuccessful case.
    result["episodes"][0].update(steps=5, reward=5., terminated=True, outcome="TASK_FAILURE", policy_error=None)
    result["summary"].update(mean_reward=180.5, mean_steps=180.5, total_steps=1805)
    result["provenance"]["policy_error_cases"] = 0
    validate_worker_result(result, spec, binding)


@pytest.mark.parametrize("change", [
    lambda r: r["episodes"][0].update(steps=0, reward=0., terminated=True),
    lambda r: r["episodes"][0].update(success=False),
    lambda r: r["episodes"][0].update(outcome="UNCLASSIFIED"),
    lambda r: r["episodes"][0].update(case_id="case-100001"),
    lambda r: r["episodes"][0].update(seed=None),
    lambda r: r["episodes"][0].update(reward=999999.),
    lambda r: r["summary"].update(mean_reward=999999.),
    lambda r: r["summary"].update(success_rate=.5),
    lambda r: r["summary"].update(total_steps=0),
    lambda r: r["summary"].update(duration_seconds=-1),
    lambda r: r["provenance"].update(case_coverage=.9),
    lambda r: r["provenance"].update(inference_mode="IN_PROCESS"),
    lambda r: r["provenance"].update(policy_error_cases=1),
    lambda r: r["provenance"]["evaluation_protocol"].update(seed=42),
    lambda r: r["provenance"].update(policy_epoch="old-epoch"),
])
def test_rejects_tampered_scoring_or_case_evidence(change):
    result, spec, binding = evidence()
    change(result)
    with pytest.raises(RuntimeError):
        validate_worker_result(result, spec, binding)
