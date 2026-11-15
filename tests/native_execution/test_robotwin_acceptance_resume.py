import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def acceptance(tmp_path):
    path = Path(__file__).resolve().parents[2] / "config/runtime-specs/robotwin/finish_install.py"
    spec = importlib.util.spec_from_file_location("robotwin_resume_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    digest = module.manifest_digest("robotwin")
    state = {"benchmark_id": "robotwin", "manifest_sha256": digest,
             "configs": {"clean": {"status": "failed", "passed": 46, "failed": 4},
                         "randomized": {"status": "pending"}}}
    report = {"completed": True, "planned_tasks": 50, "task_config": "clean",
              "manifest_sha256": digest, "passed": 46, "failed": 4}
    (tmp_path / "clean").mkdir()
    (tmp_path / "state.json").write_text(json.dumps(state))
    (tmp_path / "clean/report.json").write_text(json.dumps(report))
    return module, tmp_path, state, report


def test_resume_preserves_failed_completed_checks_and_pending_assets(acceptance):
    module, path, state, _ = acceptance
    assert module.resume_state(path) == state


@pytest.mark.parametrize("field,value", [("completed", False), ("passed", 50), ("manifest_sha256", "changed")])
def test_resume_rejects_incomplete_or_changed_evidence(acceptance, field, value):
    module, path, _, report = acceptance
    report[field] = value
    (path / "clean/report.json").write_text(json.dumps(report))
    with pytest.raises(ValueError, match="inconsistent"):
        module.resume_state(path)


def test_resume_never_skips_a_running_native_check(acceptance):
    module, path, state, _ = acceptance
    state["configs"]["clean"]["status"] = "running"
    (path / "state.json").write_text(json.dumps(state))
    with pytest.raises(ValueError, match="running native validation"):
        module.resume_state(path)
