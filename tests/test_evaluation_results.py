"""Reject incomplete, altered, or unexecuted multi-benchmark score evidence."""
import copy
import hashlib
import json

import pytest

from local_platform.evaluation_results import validate_integrated_score, verify_integrated_trace
from local_platform.integration import make_evaluation_protocol, resolve_binding
from local_platform.model_control import digest
from local_platform.runners.model_evaluation import rpc_episode_id


def evidence(benchmark="libero", *, legacy=False):
    model = {"id": "local-model", "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY"}
    task = {"id": "case", "benchmark_id": benchmark, "suite": "libero_spatial" if benchmark == "libero" else "default"}
    options = {"max_steps": 1, "seed": 9}
    plan = resolve_binding(model, task, options)
    protocol = make_evaluation_protocol(model, task, options, plan)
    if legacy:
        from local_platform.integration.bindings import LEGACY_SCHEMA_VERSION, LEGACY_INPUT_PROFILE, LEGACY_OUTPUT_PROFILE
        plan.update(schema_version=LEGACY_SCHEMA_VERSION, input_profile=LEGACY_INPUT_PROFILE, output_profile=LEGACY_OUTPUT_PROFILE)
        for key in ("checkpoint_profile", "observation_mapping", "action_mapping"):
            plan.pop(key)
        for key in ("frame", "reference_point"):
            plan["target"].pop(key)
        plan["sha256"] = digest({key: value for key, value in plan.items() if key != "sha256"})
        protocol.update(id=f"{benchmark}-bound-policy.v1", io_profile_id=LEGACY_INPUT_PROFILE,
                        output_profile_id=LEGACY_OUTPUT_PROFILE, integration_plan_sha256=plan["sha256"])
    spec = {key: protocol[key] for key in ("benchmark_id", "task_id", "backend_id", "episodes", "max_steps", "seed")}
    case = f"{benchmark}:case:episode-1:seed-9" + (":init-0" if benchmark == "libero" else "")
    episode = {"episode": 1, "seed": 9, "case_id": case, "steps": 1, "success": False, "native_success": False,
               "outcome": "TASK_FAILURE", "terminated": False, "truncated": True,
               "simulation_duration_seconds": .05, "init_state_index": 0}
    row = {"episode": 1, "case_id": case, "step": 1, "inference_seq": 1, "action": [0.] * 7,
           "source_action": [0.] * 7, "simulation_time_seconds": .05}
    if not legacy:
        episode.update(rpc_episode_id=rpc_episode_id(case), success_at_end=False)
        row.update(rpc_episode_id=episode["rpc_episode_id"],
            semantic_action={"schema_version": "robot-action.v1", "sample_period_s": .05, "source_observation_seq": 1,
                "groups": [{"name": "arm", "kind": "ee_delta_pose", "values": [0.] * 6,
                            "frame": plan["target"]["frame"], "reference_point": plan["target"]["reference_point"],
                            "reference": "measured", "units": "m,rad"},
                           {"name": "gripper", "kind": "gripper_direction", "values": [0.], "units": "direction", "positive": "close"}],
                "source": {"profile": "libero-panda-osc-command-v1", "values": [0.] * 7}},
            conversion_diagnostics={"action_accepted": True, "clipped": False},
            observation_payload_sha256="a" * 64, chunk_id="chunk-1", chunk_offset=0,
            execution_horizon=plan["execution_horizon"], prediction_horizon=plan["prediction_horizon"],
            prediction_compute_ns=1, physics_steps=10, native_success=False, native_done=False, native_truncated=True)
    content = (json.dumps(row) + "\n").encode()
    trace = {"file": "policy-actions.jsonl", "schema": "model-executed-actions.v2" if legacy else "model-executed-actions.v3", "row_count": 1,
             "size_bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()}
    result = {"episodes": [episode], "provenance": {"evaluation_protocol": protocol, "integration_plan_sha256": plan["sha256"],
              "inference_mode": "REMOTE_GRPC", "policy_process_separation": True, "case_coverage": 1.,
              "policy_error_cases": 0, "action_trace": trace, "integration_plan": plan}}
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


def test_legacy_v2_evidence_remains_readable(tmp_path):
    result, spec, fixed, content = evidence(legacy=True)
    validate_integrated_score(result, spec, fixed)
    path = tmp_path / "policy-actions.jsonl"
    path.write_bytes(content)
    verify_integrated_trace(path, result)


@pytest.mark.parametrize("change", ["units", "reference_point", "rpc_identity", "chunk_offset", "source_seq", "missing_source_seq", "native_success", "source", "missing_semantic"])
def test_semantic_trace_rejects_wrong_mapping_and_inconsistent_evidence(tmp_path, change):
    result, _, _, content = evidence()
    row = json.loads(content)
    if change == "units": row["semantic_action"]["groups"][0]["units"] = "normalized"
    elif change == "reference_point": row["semantic_action"]["groups"][0]["reference_point"] = "other_tcp"
    elif change == "rpc_identity": row["rpc_episode_id"] = "different-case"
    elif change == "chunk_offset": row["chunk_offset"] = 1
    elif change == "source_seq": row["semantic_action"]["source_observation_seq"] = 2
    elif change == "missing_source_seq": row["semantic_action"].pop("source_observation_seq")
    elif change == "native_success": row["native_success"] = True
    elif change == "source": row["source_action"][0] = 1.
    else: row.pop("semantic_action")
    content = (json.dumps(row) + "\n").encode()
    result["provenance"]["action_trace"].update(size_bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
    path = tmp_path / "policy-actions.jsonl"
    path.write_bytes(content)
    with pytest.raises(RuntimeError):
        verify_integrated_trace(path, result)
