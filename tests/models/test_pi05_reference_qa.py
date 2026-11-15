"""CPU checks for independent reference comparison, transport and source loading."""
import ast
import copy
import importlib.util
import io
import json
from pathlib import Path
import struct
import sys
import types

import numpy as np
import pytest

QA = Path(__file__).resolve().parents[2] / "scripts/QA"
spec = importlib.util.spec_from_file_location("independent_pi05_qa_common", QA / "_pi05_common.py")
common = importlib.util.module_from_spec(spec)
spec.loader.exec_module(common)


def row():
    return {"step": 1, "action": [0.] * 7, "state_after": [0.] * 9, "reward": 0.,
            "simulation_time_seconds": .05, "native_done": False, "native_success": False,
            "chunk_offset": 0, "prediction_horizon": 10, "execution_horizon": 5}


def compare(expected, actual, **kwargs):
    return common.compare_traces(expected, actual, expected_warmup="same", actual_warmup="same", **kwargs)


def test_exact_and_tolerant_are_distinguished():
    left = row()
    assert compare([left], [left])["exact_numeric_equal"]
    right = copy.deepcopy(left)
    right["action"][1] = 5e-7
    report = compare([left], [right])
    assert report["within_tolerance"] and not report["exact_numeric_equal"]
    right["action"][1] = 1e-3
    report = compare([left], [right])
    assert not report["within_tolerance"] and report["first_difference"]["field"] == "action"


@pytest.mark.parametrize("field,value", [("reward", 1.), ("native_done", True), ("native_success", True),
    ("chunk_offset", 1), ("execution_horizon", 10), ("prediction_horizon", 5), ("simulation_time_seconds", .1), ("step", 2)])
def test_same_outcome_cannot_hide_step_differences(field, value):
    right = row()
    right[field] = value
    report = compare([row()], [right])
    assert not report["within_tolerance"]
    assert report["first_difference"]["field"] == field


def test_preserves_all_differences_and_warmup_identity():
    right = row()
    right["action"][0] = .1
    right["state_after"][8] = 1e-7
    report = common.compare_traces([row(), row()], [right], expected_warmup="A", actual_warmup="B")
    assert {entry["field"] for entry in report["differences"]} == {
        "trace_length", "state_after_warmup_sha256", "action", "state_after"}


@pytest.mark.parametrize("value", [[0.] * 6, [float("nan")] * 7, [float("inf")] * 7])
def test_invalid_action_never_becomes_parity(value):
    right = row()
    right["action"] = value
    with pytest.raises(ValueError):
        compare([row()], [right])


def test_packet_exact_roundtrip_and_partial_writes():
    class ShortWrites(io.BytesIO):
        def write(self, value):
            return super().write(value[:17])
    stream = ShortWrites()
    values = {"camera": np.arange(768, dtype=np.uint8).reshape(16, 16, 3), "pose": np.array([.1, -.2], dtype=np.float32)}
    common.write_packet(stream, {"operation": "infer", "prompt": "中文"}, values)
    stream.seek(0)
    meta, actual = common.read_packet(stream)
    assert meta == {"operation": "infer", "prompt": "中文"}
    for key in values:
        assert values[key].dtype == actual[key].dtype
        np.testing.assert_array_equal(values[key], actual[key])


@pytest.mark.parametrize("values", [{"x": np.array([{}], dtype=object)}, {"__qa_metadata__": np.zeros(1)}])
def test_packet_forbids_object_arrays_and_metadata_injection(values):
    with pytest.raises(ValueError):
        common.write_packet(io.BytesIO(), {}, values)


def test_packet_rejects_unbounded_size_and_truncation():
    with pytest.raises(ValueError):
        common.read_packet(io.BytesIO(struct.pack("!Q", common.MAX_PACKET + 1)))
    with pytest.raises(EOFError):
        common.read_packet(io.BytesIO(struct.pack("!Q", 10) + b"x"))


def test_official_loop_is_loaded_without_rewriting_or_imports(tmp_path):
    source = tmp_path / "official.py"
    source.write_text("raise RuntimeError('module side effects forbidden')\ndef official(x):\n    return x + 7\n")
    namespace = {}
    common.official_functions(source, {"official"}, namespace)
    assert namespace["official"](4) == 11
    with pytest.raises(ValueError):
        common.official_functions(source, {"unknown"}, {})


def test_qa_has_no_platform_import_or_source_exec():
    for path in QA.glob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(not alias.name.startswith("local_platform") for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("local_platform")


@pytest.mark.native
@pytest.mark.skipif(not (common.ROOT / ".runtimes/sources/openpi-source/examples/libero/main.py").exists(),
                    reason="Optional frozen native OpenPI checkout is not installed")
def test_frozen_official_args_class_compiles_in_real_module():
    import dataclasses
    module = types.ModuleType("qa_test_official_args")
    module.dataclasses = dataclasses
    sys.modules[module.__name__] = module
    try:
        common.official_functions(common.ROOT / ".runtimes/sources/openpi-source/examples/libero/main.py", {"Args"}, module.__dict__)
        assert module.Args(seed=42).replan_steps == 5
    finally:
        sys.modules.pop(module.__name__, None)


@pytest.fixture
def frozen_comparison(tmp_path):
    baseline = tmp_path / "original-run"
    baseline.mkdir()
    result = {"provenance": {"weights_sha256": "weights", "model_id": "model", "model_manifest_sha256": "manifest",
                             "evaluation_protocol": {"seed": 42, "task_id": "task0"}}}
    (baseline / "result.json").write_text(json.dumps(result))
    (baseline / "policy-actions.jsonl").write_text(json.dumps(row()) + "\n")
    identity = {"baseline_run": baseline.name, "baseline_result_sha256": common.sha256(baseline / "result.json"),
                "baseline_trace_sha256": common.sha256(baseline / "policy-actions.jsonl"), "weights_sha256": "weights",
                "protocol": {"seed": 42, "task_id": "task0"}}
    return baseline, result, {"identity": identity}


def test_original_complete_result_hash_binds_legacy_identity(frozen_comparison):
    baseline, result, reference = frozen_comparison
    verified = common.verify_comparison_identity(baseline, result, reference)
    assert verified["model_manifest_sha256"] == "manifest"
    # A different model with numerically identical actions must not compare.
    result["provenance"]["model_id"] = "different-model"
    (baseline / "result.json").write_text(json.dumps(result))
    with pytest.raises(ValueError, match="baseline_result_sha256"):
        common.verify_comparison_identity(baseline, result, reference)


def test_same_trace_under_another_baseline_name_is_rejected(frozen_comparison):
    import shutil
    baseline, result, reference = frozen_comparison
    other = baseline.with_name("different-run")
    shutil.copytree(baseline, other)
    with pytest.raises(ValueError, match="baseline_run"):
        common.verify_comparison_identity(other, result, reference)


@pytest.mark.parametrize("field,value", [("weights_sha256", "different"), ("protocol", {"seed": 99}),
    ("model_id", "other"), ("model_manifest_sha256", "changed"), ("evaluation_protocol_sha256", "changed")])
def test_comparison_rejects_model_or_protocol_identity_mismatch(frozen_comparison, field, value):
    baseline, result, reference = frozen_comparison
    reference["identity"][field] = value
    with pytest.raises(ValueError, match=field):
        common.verify_comparison_identity(baseline, result, reference)


def test_comparison_cannot_omit_frozen_identity(frozen_comparison):
    baseline, result, _ = frozen_comparison
    with pytest.raises(ValueError, match="no frozen baseline identity"):
        common.verify_comparison_identity(baseline, result, {})


@pytest.mark.parametrize("false_field", [None, "all_raw_equal", "all_prepared_equal", "warmup_state_matches_baseline"])
def test_first_input_exit_code_requires_every_comparison_to_pass(false_field):
    namespace = {}
    common.official_functions(QA / "pi05_capture_initial_input.py", {"comparison_exit_code"}, namespace)
    report = {key: True for key in ("all_raw_equal", "all_prepared_equal", "warmup_state_matches_baseline")}
    if false_field:
        report[false_field] = False
    assert namespace["comparison_exit_code"](report) == (1 if false_field else 0)
