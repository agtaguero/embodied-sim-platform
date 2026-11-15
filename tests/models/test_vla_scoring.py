"""Reject internally contradictory or mismatched native LIBERO score evidence."""
import copy
import sys

import pytest

from local_platform.runners.libero import TASK_IDS
from local_platform.runs.results import validate_worker_result
from local_platform.vla.artifacts import digest
from local_platform.integration.native_profile import protocol


def _summary(result):
    episodes = result["episodes"]
    count = len(episodes)
    result["summary"] = {"episodes": count, "completed_episodes": count,
        "mean_reward": sum(e["reward"] for e in episodes) / max(1, count),
        "mean_steps": sum(e["steps"] for e in episodes) / max(1, count),
        "total_steps": sum(e["steps"] for e in episodes),
        "success_rate": sum(e["success"] for e in episodes) / max(1, count), "duration_seconds": 1.}


def evidence():
    selected = protocol(TASK_IDS[0], 3, 2)
    spec = {key: selected[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed", "init_state_index")}
    spec.update(policy_id="registered_model", purpose="model_evaluation", _policy_epoch="epoch", model_id="vla")
    model = {"model_id": "vla", "model_manifest_sha256": "a" * 64, "weights_sha256": "b" * 64,
             "protocol": copy.deepcopy(selected), "protocol_sha256": digest(selected)}
    versions = {"libero": "0.1.0", "gym": "0.25.2", "robosuite": "1.4.0", "mujoco": "2.3.7", "numpy": "1.22.4"}
    binding = {"python": sys.executable, "python_version": sys.version.split()[0], "versions": versions, "policy": model}
    provenance = {key: spec[key + "_id"] for key in ("benchmark", "task", "backend", "policy")}
    provenance.update(seed=42, python=binding["python_version"], executable=sys.executable, versions=versions,
        is_mock=False, eligible_for_comparison=True, **{key: value for key, value in model.items() if key != "protocol"},
        evaluation_protocol=copy.deepcopy(selected), policy_epoch="epoch", inference_mode="REMOTE_GRPC",
        policy_process_separation=True, case_coverage=1., policy_error_cases=0)
    episodes = [dict(episode=i + 1, seed=42 + i, init_state_index=3 + i,
        case_id=f"case-{spec['task_id']}-init-{3 + i}-seed-{42 + i}", steps=7 if i == 0 else 520,
        reward=1. if i == 0 else 0., success=i == 0, native_success=i == 0,
        terminated=i == 0, truncated=i != 0, outcome="SUCCESS" if i == 0 else "TASK_FAILURE",
        policy_error=None, success_after_warmup=False) for i in range(2)]
    result = {"validation_kind": "model_evaluation", "episodes": episodes, "trajectory": [], "provenance": provenance}
    _summary(result)
    return result, spec, binding


def test_accepts_native_success_failure_and_accepted_policy_error():
    result, spec, binding = evidence()
    validate_worker_result(result, spec, binding)
    result["episodes"][1].update(steps=0, outcome="POLICY_ERROR", truncated=False,
                                 policy_error="POLICY_ERROR: accepted model forward failed")
    result["provenance"]["policy_error_cases"] = 1
    _summary(result)
    validate_worker_result(result, spec, binding)


def test_native_success_at_scoring_origin_has_no_policy_reward_or_steps():
    result, spec, binding = evidence()
    result["episodes"][0].update(steps=0, reward=0., success_after_warmup=True)
    _summary(result)
    validate_worker_result(result, spec, binding)
    result["episodes"][0]["success_after_warmup"] = False
    with pytest.raises(RuntimeError): validate_worker_result(result, spec, binding)


@pytest.mark.parametrize("mutation", [
    lambda r, s, b: r["episodes"][0].update(native_success=False),
    lambda r, s, b: r["episodes"][0].update(native_success=1),
    lambda r, s, b: r["episodes"][0].pop("native_success"),
    lambda r, s, b: r["episodes"][0].update(reward=7.),
    lambda r, s, b: r["episodes"][1].update(reward=520.),
    lambda r, s, b: r["episodes"][1].update(steps=519),
    lambda r, s, b: r["episodes"][1].update(outcome="SUCCESS"),
    lambda r, s, b: r["episodes"][1].update(outcome="POLICY_ERROR", policy_error="error"),
    lambda r, s, b: r["episodes"][0].update(terminated=False),
    lambda r, s, b: r["episodes"][0].update(truncated=True),
    lambda r, s, b: r["episodes"][0].update(init_state_index=4),
    lambda r, s, b: r["episodes"][1].update(seed=42),
    lambda r, s, b: r["episodes"][1].update(case_id=r["episodes"][0]["case_id"]),
    lambda r, s, b: r["episodes"].pop(),
    lambda r, s, b: r["episodes"].clear(),
    lambda r, s, b: r["provenance"].update(policy_error_cases=1),
    lambda r, s, b: r["provenance"].update(policy_epoch="stale"),
    lambda r, s, b: r["provenance"].update(weights_sha256="c" * 64),
    lambda r, s, b: r["provenance"].update(inference_mode="IN_PROCESS"),
    lambda r, s, b: r["provenance"].update(policy_process_separation=False),
    lambda r, s, b: r["provenance"].update(case_coverage=.5),
    lambda r, s, b: r["provenance"]["evaluation_protocol"].update(warmup_steps=5),
    lambda r, s, b: b["policy"].update(protocol_sha256="0" * 64),
    lambda r, s, b: s.update(seed=43),
    lambda r, s, b: s.update(max_steps=100),
])
def test_tampered_cases_or_frozen_identity_are_rejected(mutation):
    result, spec, binding = evidence()
    mutation(result, spec, binding)
    _summary(result)
    with pytest.raises(RuntimeError): validate_worker_result(result, spec, binding)


def test_success_summary_cannot_replace_native_case_results():
    result, spec, binding = evidence()
    result["summary"]["success_rate"] = 1.
    with pytest.raises(RuntimeError): validate_worker_result(result, spec, binding)
