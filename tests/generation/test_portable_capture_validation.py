"""CPU protocol tests; these fixtures are not native trajectory evidence."""
from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pytest


SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "validation"
STATE_WIDTHS = {
    "joint_position_rad": 7,
    "joint_velocity_rad_s": 7,
    "tcp_position_m": 3,
    "cube_position_m": 3,
    "cube_quaternion_wxyz": 4,
    "cube_velocity_m_s": 3,
}


def load_script(name):
    spec = importlib.util.spec_from_file_location("portable_validation_test_" + name, SCRIPTS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def audit(monkeypatch):
    # Importing and using the pure helpers must not import a native simulator.
    monkeypatch.setitem(sys.modules, "mujoco", None)
    return load_script("audit_portable_capture")


def batch_record(count=2):
    seeds = list(range(42, 42 + count))
    return {"passed": True, "status": "passed", "accepted_episodes": count,
            "target_episodes": count, "seeds": seeds,
            "candidates": [{"seed": seed, "passed": True, "returncode": 0} for seed in seeds]}


def array_name(state_field):
    return ("obs__" if state_field.startswith("joint_") else "state__") + state_field


def transcript_fixture():
    """Construct transport data with deliberately non-float32-exact values.

    States are distinguishable numeric sentinels, not simulated observations.
    Only the transcript contract is tested; audit_candidate is never invoked.
    """
    count = 120
    initial = np.array([.3251234567890123, -.0212345678901234, .1601234567890123])
    base_velocity = np.array([.0123456789012345, -.0234567890123456, .0345678901234567])
    velocities = np.array([base_velocity * (1 if i % 2 else -1) for i in range(count)])
    targets = []
    target = initial.copy()
    for velocity in velocities:
        target = target + velocity * .05
        targets.append(target.copy())
    arrays = {"command__device_sequence": np.arange(1, count + 1, dtype=np.int64),
              "command__device_velocity_world_m_s": velocities,
              "command__ee_target_world_m": np.array(targets)}
    for ordinal, (field, width) in enumerate(STATE_WIDTHS.items(), start=1):
        arrays[array_name(field)] = (
            np.arange((count + 1) * width, dtype=np.float64).reshape(count + 1, width) / 997
            + ordinal * .0123456789012345
        )

    def view(frame, position):
        return {"steps": frame, "sequence": frame, "target_m": position.tolist(),
                "state": {field: arrays[array_name(field)][frame].tolist() for field in STATE_WIDTHS}}

    report = {"initial_view": view(0, initial), "input_trace": []}
    for index, velocity in enumerate(velocities):
        entry = {"packet": {"protocol": "local-capture-input.v1", "sequence": index + 1,
                            "deadman": True, "velocity_m_s": velocity.tolist()},
                 "response": view(index + 1, arrays["command__ee_target_world_m"][index]),
                 "duplicate": False}
        report["input_trace"].append(entry)
        if index == 0:
            report["input_trace"].append(dict(copy.deepcopy(entry), duplicate=True))
    return report, arrays, initial


@pytest.mark.parametrize("count", [2, 10, 20])
def test_batch_shape_accepts_only_complete_ordered_batches(audit, count):
    audit.validate_batch_shape(batch_record(count), count)


def test_partial_capture_shape_keeps_failed_batch_and_audits_only_qualified_successes(audit):
    batch = batch_record(10)
    batch.update(status='failed', passed=False, accepted_episodes=1)
    batch['candidates'] = batch['candidates'][:2]
    batch['candidates'][0]['dataset_path'] = '/retained/success'
    batch['candidates'][1].update(passed=False, returncode=1)
    original = copy.deepcopy(batch)
    selected = audit.validate_batch_shape(batch, 10, allow_partial=True)
    assert selected == [batch['candidates'][0]] and batch == original
    with pytest.raises(ValueError):
        audit.validate_batch_shape(batch, 10)
    batch['accepted_episodes'] = 0
    with pytest.raises(ValueError, match='qualified'):
        audit.validate_batch_shape(batch, 10, allow_partial=True)
    batch['accepted_episodes'] = 1
    batch['status'] = 'running'
    with pytest.raises(ValueError, match='terminal'):
        audit.validate_batch_shape(batch, 10, allow_partial=True)


@pytest.mark.parametrize("count", [0, 1, 9, 19, 21])
def test_batch_shape_rejects_other_acceptance_targets(audit, count):
    with pytest.raises(ValueError):
        audit.validate_batch_shape(batch_record(count), count)


@pytest.mark.parametrize("fault", [
    "empty_candidates", "empty_seeds", "missing_candidate", "duplicate_seeds",
    "duplicate_candidate", "reordered_candidates", "wrong_candidate_seed", "accepted_count",
    "target_count", "failed_batch", "running_batch", "failed_candidate", "child_failure",
])
def test_batch_shape_rejects_incomplete_or_inconsistent_evidence(audit, fault):
    batch = batch_record()
    if fault == "empty_candidates":
        batch["candidates"] = []
    elif fault == "empty_seeds":
        batch["seeds"] = []
    elif fault == "missing_candidate":
        batch["candidates"].pop()
    elif fault == "duplicate_seeds":
        batch["seeds"][1] = batch["seeds"][0]
        batch["candidates"][1]["seed"] = batch["seeds"][0]
    elif fault == "duplicate_candidate":
        batch["candidates"][1] = copy.deepcopy(batch["candidates"][0])
    elif fault == "reordered_candidates":
        batch["candidates"].reverse()
    elif fault == "wrong_candidate_seed":
        batch["candidates"][0]["seed"] += 100
    elif fault == "accepted_count":
        batch["accepted_episodes"] = 1
    elif fault == "target_count":
        batch["target_episodes"] = 20
    elif fault == "failed_batch":
        batch["passed"] = False
    elif fault == "running_batch":
        batch["status"] = "running"
    elif fault == "failed_candidate":
        batch["candidates"][0]["passed"] = False
    elif fault == "child_failure":
        batch["candidates"][0]["returncode"] = 1
    with pytest.raises(ValueError):
        audit.validate_batch_shape(batch, 2)


def test_transcript_accepts_exact_inputs_and_all_121_response_states(audit):
    report, arrays, initial = transcript_fixture()
    checked = audit.audit_transcript(report, arrays, initial)
    assert checked["original_inputs"] == 120
    assert checked["duplicate_inputs"] == 1
    assert checked["http_response_states_match_saved_bytes"] is True
    assert checked["first_target_integrated"] is True
    assert np.any(arrays["command__device_velocity_world_m_s"] !=
                  arrays["command__device_velocity_world_m_s"].astype(np.float32).astype(np.float64))


@pytest.mark.parametrize("field", ["command__device_velocity_world_m_s", "command__ee_target_world_m"])
@pytest.mark.parametrize("cast_back", [False, True], ids=["float32", "float32_then_float64"])
def test_transcript_rejects_saved_input_quantization_even_after_dtype_restoration(audit, field, cast_back):
    report, arrays, initial = transcript_fixture()
    arrays[field] = arrays[field].astype(np.float32)
    if cast_back:
        arrays[field] = arrays[field].astype(np.float64)
    with pytest.raises(ValueError, match="numeric bytes"):
        audit.audit_transcript(report, arrays, initial)


def test_transcript_rejects_rounded_raw_input(audit):
    report, arrays, initial = transcript_fixture()
    report["input_trace"][0]["packet"]["velocity_m_s"] = (
        arrays["command__device_velocity_world_m_s"][0].astype(np.float32).tolist()
    )
    with pytest.raises(ValueError, match="Submitted velocity"):
        audit.audit_transcript(report, arrays, initial)


def test_transcript_checks_first_target_even_when_all_later_deltas_match(audit):
    report, arrays, initial = transcript_fixture()
    original_deltas = np.diff(arrays["command__ee_target_world_m"], axis=0)
    arrays["command__ee_target_world_m"][:, 0] += .03125
    # A validator that starts from np.diff(targets) misses this constant offset.
    np.testing.assert_allclose(np.diff(arrays["command__ee_target_world_m"], axis=0), original_deltas,
                               rtol=0, atol=1e-15)
    for entry in report["input_trace"]:
        entry["response"]["target_m"] = arrays["command__ee_target_world_m"][entry["packet"]["sequence"] - 1].tolist()
    with pytest.raises(ValueError, match="including first packet"):
        audit.audit_transcript(report, arrays, initial)


@pytest.mark.parametrize("field", list(STATE_WIDTHS))
@pytest.mark.parametrize("frame", [0, 63, 120], ids=["initial", "middle", "final"])
def test_transcript_rejects_one_ulp_state_corruption_at_every_recording_boundary(audit, field, frame):
    report, arrays, initial = transcript_fixture()
    view = report["initial_view"] if frame == 0 else report["input_trace"][frame]["response"]
    view["state"][field][0] = float(np.nextafter(view["state"][field][0], np.inf))
    with pytest.raises(ValueError, match="HTTP " + field):
        audit.audit_transcript(report, arrays, initial)


@pytest.mark.parametrize("fault", ["advanced", "changed_packet", "changed_state", "missing", "extra", "integer_flag"])
def test_transcript_rejects_invalid_duplicate_evidence(audit, fault):
    report, arrays, initial = transcript_fixture()
    duplicate = report["input_trace"][1]
    if fault == "advanced":
        duplicate["response"] = copy.deepcopy(report["input_trace"][2]["response"])
    elif fault == "changed_packet":
        duplicate["packet"]["velocity_m_s"][0] *= -1
    elif fault == "changed_state":
        duplicate["response"]["state"]["tcp_position_m"][0] += .0003
    elif fault == "missing":
        report["input_trace"].pop(1)
    elif fault == "extra":
        report["input_trace"].insert(2, copy.deepcopy(duplicate))
    elif fault == "integer_flag":
        duplicate["duplicate"] = 1
    with pytest.raises(ValueError):
        audit.audit_transcript(report, arrays, initial)


@pytest.mark.parametrize("fault", ["protocol", "deadman", "packet_sequence", "saved_sequence",
                                  "nonfinite_velocity", "component_limit", "vector_limit", "response_sequence"])
def test_transcript_rejects_invalid_or_unaccounted_inputs(audit, fault):
    report, arrays, initial = transcript_fixture()
    entry = report["input_trace"][30]
    packet = entry["packet"]
    if fault == "protocol":
        packet["protocol"] = "local-capture-input.v2"
    elif fault == "deadman":
        packet["deadman"] = False
    elif fault == "packet_sequence":
        packet["sequence"] += 1
    elif fault == "saved_sequence":
        arrays["command__device_sequence"][29] += 1
    elif fault == "nonfinite_velocity":
        packet["velocity_m_s"][0] = float("nan")
    elif fault == "component_limit":
        packet["velocity_m_s"] = [.1001, 0., 0.]
    elif fault == "vector_limit":
        packet["velocity_m_s"] = [.09, .09, .09]
    elif fault == "response_sequence":
        entry["response"]["sequence"] -= 1
    with pytest.raises(ValueError):
        audit.audit_transcript(report, arrays, initial)


@pytest.mark.parametrize("script_name", ["validate_data_capture", "validate_capture_batch"])
def test_portable_entry_points_do_not_request_retired_synthesis(monkeypatch, script_name):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    module = load_script(script_name)
    from local_platform.generation import catalog

    def forbidden(*args, **kwargs):
        raise AssertionError("Manual portable capture must not probe synthesis providers")

    monkeypatch.setattr(catalog, "get_catalog", forbidden)
    if hasattr(module, "get_catalog"):
        monkeypatch.setattr(module, "get_catalog", forbidden)
    if script_name == "validate_capture_batch":
        from local_platform.generation import capture_admission
        monkeypatch.setattr(capture_admission, "get_catalog", lambda value, _: value)
    result = (module.selected_catalog() if script_name == "validate_data_capture"
              else module.task_catalog("portable_panda_push_cube_v1"))
    assert result == {"items": []}


@pytest.mark.parametrize("task", ["PushCube-v1", "PickCube-v1", "stack_blocks_two"])
def test_nonportable_validation_checks_only_selected_upstream(monkeypatch, task):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    module = load_script("validate_capture_batch")
    from local_platform.generation import catalog, capture_admission
    calls, sentinel = [], {"items": []}

    def selected_catalog(config, *, recipe_ids, data_root):
        calls.append(recipe_ids)
        return sentinel

    def inspect_upstream(generation, config, *, include_portable):
        assert not include_portable
        return generation

    monkeypatch.setattr(catalog, "get_catalog", selected_catalog)
    monkeypatch.setattr(capture_admission, "get_catalog", inspect_upstream)
    assert module.task_catalog(task) is sentinel
    expected = (f"maniskill.{task}.script.v1" if task != "stack_blocks_two"
                else "robotwin.stack_blocks_two.clean.script.v1")
    assert calls == [[expected]]
