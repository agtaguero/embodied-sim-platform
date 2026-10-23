"""Reject incomplete, altered, or unexecuted multi-benchmark score evidence."""
import copy
import hashlib
import json

import pytest

from local_platform.evaluation_results import validate_integrated_score, verify_integrated_trace
from local_platform.integration import make_evaluation_protocol, resolve_binding
from local_platform.model_control import digest


def evidence(benchmark="libero"):
    model = {"id": "local-model", "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY"}
    task = {"id": "case", "benchmark_id": benchmark, "suite": "libero_spatial" if benchmark == "libero" else "default"}
    options = {"max_steps": 1, "seed": 9}
    plan = resolve_binding(model, task, options)
    protocol = make_evaluation_protocol(model, task, options, plan)
    spec = {key: protocol[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed")}
    case = f"{benchmark}:case:episode-1:seed-9" + (":init-0" if benchmark == "libero" else "")
    episode = {"episode": 1, "seed": 9, "case_id": case, "steps": 1, "success": False, "native_success": False,
               "outcome": "TASK_FAILURE", "terminated": False, "truncated": True,
               "simulation_duration_seconds": .05, "init_state_index": 0}
    row = {"episode": 1, "case_id": case, "step": 1, "inference_seq": 1, "action": [0.] * 7,
           "source_action": [0.] * 7, "simulation_time_seconds": .05}
    content = (json.dumps(row) + "\n").encode()
    trace = {"file": "policy-actions.jsonl", "schema": "model-executed-actions.v2", "row_count": 1,
             "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    result = {"episodes": [episode], "provenance": {"evaluation_protocol": protocol, "integration_plan_sha256": plan["sha256"],
              "inference_mode": "REMOTE_GRPC", "policy_process_separation": True, "case_coverage": 1.,
              "policy_error_cases": 0, "action_trace": trace}}
    fixed = {"policy": {"integration_plan": plan, "protocol": protocol, "protocol_sha256": digest(protocol)}}
    return result, spec, fixed, content


@pytest.mark.parametrize("benchmark", ["libero", "maniskill", "simpler", "robocasa", "robotwin"])
def test_native_failure_is_a_valid_zero_score_for_every_benchmark(tmp_path, benchmark):
    result, spec, fixed, content = evidence(benchmark)
    validate_integrated_score(result, spec, fixed)
    path = tmp_path / "policy-actions.jsonl"
    path.write_bytes(content)
    verify_integrated_trace(path, result)


@pytest.mark.parametrize("section,patch", [
    ("episode", {"case_id": "wrong"}), ("episode", {"seed": 10}),
    ("episode", {"steps": 2}), ("episode", {"simulation_duration_seconds": 0.}),
    ("episode", {"success": True}), ("episode", {"outcome": "POLICY_ERROR"}),
    ("provenance", {"case_coverage": .5}), ("provenance", {"policy_process_separation": False}),
    ("provenance", {"integration_plan_sha256": "wrong"}),
])
def test_incomplete_or_inconsistent_cases_are_rejected(section, patch):
    result, spec, fixed, _ = evidence()
    (result["episodes"][0] if section == "episode" else result["provenance"]).update(patch)
    with pytest.raises(RuntimeError):
        validate_integrated_score(result, spec, fixed)


def test_accepted_policy_error_counts_as_failed_case_even_after_native_success():
    result, spec, fixed, _ = evidence("maniskill")
    result["episodes"][0].update(outcome="POLICY_ERROR", policy_error="inference failed", native_success=True)
    result["provenance"]["policy_error_cases"] = 1
    validate_integrated_score(result, spec, fixed)
    result["episodes"][0]["success"] = True
    with pytest.raises(RuntimeError):
        validate_integrated_score(result, spec, fixed)


def test_trace_file_is_bound_to_report_and_actual_native_commands(tmp_path):
    result, _, _, content = evidence()
    path = tmp_path / "policy-actions.jsonl"
    with pytest.raises(RuntimeError):
        verify_integrated_trace(path, result)
    path.write_bytes(content.replace(b'"step": 1', b'"step": 2'))
    altered = copy.deepcopy(result)
    altered["provenance"]["action_trace"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(RuntimeError, match="顺序"):
        verify_integrated_trace(path, altered)
    path.write_bytes(content + b"extra\n")
    with pytest.raises(RuntimeError):
        verify_integrated_trace(path, result)
