"""Pinned official function execution is optional when sources are not installed."""
import os
from pathlib import Path

import pytest

from scripts.validation import audit_native_reference_semantics as audit


def test_extraction_executes_original_body_without_module_import_side_effects(tmp_path):
    source = tmp_path / "official.py"
    raw = b"raise RuntimeError('native imports must not execute')\ndef score(success, steps, horizon):\n    return success or steps >= horizon\n"
    source.write_bytes(raw)
    scope = {}
    evidence = audit.extract(source, ("score",), scope, expected_sha256=audit.digest(raw))
    assert scope["score"](False, 3, 3) is True
    assert scope["score"](False, 2, 3) is False
    assert evidence["functions"]["score"]["line"] == 2
    assert len(evidence["functions"]["score"]["sha256"]) == 64


def test_changed_official_source_is_rejected_before_execution(tmp_path):
    source = tmp_path / "official.py"
    original = b"def score():\n    return 1\n"
    source.write_bytes(original.replace(b"return 1", b"return 2"))
    scope = {}
    with pytest.raises(ValueError, match="digest differs"):
        audit.extract(source, ("score",), scope, expected_sha256=audit.digest(original))
    assert "score" not in scope


@pytest.fixture(scope="module")
def report():
    runtime = Path(os.environ.get("SIM_PLATFORM_RUNTIME_ROOT", audit.ROOT)) / ".runtimes"
    if not (runtime / "sources/robotwin-source" / audit.RW_FILE).is_file() or not (runtime / "sources/openpi-robocasa-source" / audit.RC_FILE).is_file():
        pytest.skip("Pinned official sources absent; set SIM_PLATFORM_RUNTIME_ROOT to existing runtime owner")
    return audit.audit(runtime)


@pytest.mark.parametrize("benchmark,scenario", [
    ("robotwin", name) for name in ("success", "horizon", "expert_rejection", "zero_action_error",
        "post_action_error", "five_zero_action_errors", "unconsumed_nan_tail")
] + [("robocasa", name) for name in ("success", "horizon", "native_exception", "policy_exception", "unconsumed_nan_tail")])
def test_actual_platform_runner_matches_pinned_official_control_flow(report, benchmark, scenario):
    row = next(row for row in report["scenarios"] if (row["benchmark"], row["scenario"]) == (benchmark, scenario))
    assert row["equal"], row
    assert row["platform"]["reference_denominator"] == (100 if benchmark == "robotwin" else 50)
    if scenario == "horizon":
        assert row["platform"]["success"] == 0
        assert row["platform"]["returned_actions"] == (2 if benchmark == "robotwin" else 450)
    if scenario == "five_zero_action_errors":
        assert row["official"]["raised"] and row["platform"]["status"] == "halted"


def test_protective_differences_are_reported_without_claiming_full_conformance(report):
    assert report["passed"]
    assert report["reference_pipeline_conformance"] == "NOT_VERIFIED"
    assert not report["official_score_available"] and not report["real_native_or_model_execution"]
    guard = next(row for row in report["scenarios"] if row["scenario"] == "premature_done_guard")
    assert not guard["equal"] and not guard["expected_equal"]
    assert guard["official"]["scored"] == 1 and guard["platform"]["scored"] == 0
    assert guard["platform"]["status"] == "error"
    for row in report["scenarios"]:
        if row["benchmark"] == "robocasa" and row["scenario"] in {"native_exception", "policy_exception"}:
            assert not row["official"]["native_closed"] and row["platform"]["native_closed"]
