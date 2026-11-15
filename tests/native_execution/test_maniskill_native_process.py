"""Real child processes exercise supervision; synthetic results grant no admission."""
import json
from pathlib import Path
import sys

import pytest

from local_platform.maniskill_execution import process as module
from local_platform.native.processes import _live_group


@pytest.fixture
def invocation(tmp_path, monkeypatch):
    output = tmp_path / "attempt"
    monkeypatch.setattr(module, "prepare_workspace", lambda spec: Path(spec["cwd"]).mkdir())
    spec = {"cwd": str(output), "result_directory": str(output / "test_videos"),
            "argv": [sys.executable, "-u", "-c", "print('Evaluating')"],
            "requested_cases": 2, "catalog_sha256": "fixture"}
    return spec


def stopped(spec):
    value = json.loads((Path(spec["cwd"]) / "processes.json").read_text())
    assert not value["pending_gates"]
    assert all(not _live_group(row) for row in value["processes"])
    return value


def test_success_is_collected_only_after_the_native_process_group_has_stopped(invocation, monkeypatch):
    def collect(spec, log, *, exit_code):
        assert exit_code == 0 and stopped(spec)
        assert "Evaluating" in log.read_text()
        return {"status": "completed", "cases": [{"fixture_only": True}], "execution_errors": 0}
    monkeypatch.setattr(module, "collect", collect)
    phases = []
    result = module.execute(invocation, phase=phases.append, ownership={"run_id": "fixture"})
    assert result["status"] == "completed" and result["cleanup_complete"]
    assert phases[0] == "initializing_native" and phases[-2:] == ["cleaning_up", "finished"]
    assert stopped(invocation)["context"] == {"run_id": "fixture"}


def test_cancel_from_initialization_notification_prevents_child_launch(invocation):
    cancel = False
    def phase(name):
        nonlocal cancel
        cancel |= name == "initializing_native"
    result = module.execute(invocation, phase=phase, cancelled=lambda: cancel)
    assert result["status"] == "cancelled" and result["cases"] == []
    assert result["execution_errors"] == 0 and stopped(invocation)["processes"] == []


@pytest.mark.parametrize("mode", ["timeout", "log", "exit", "cancel"])
def test_incomplete_native_execution_is_never_counted_as_task_failure(invocation, mode):
    code = {"timeout": "import time;time.sleep(60)",
            "log": "import time;print('x'*8192,flush=True);time.sleep(60)",
            "exit": "raise SystemExit(3)",
            "cancel": "import time;print('\\nEvaluating',flush=True);time.sleep(60)"}[mode]
    invocation["argv"] = [sys.executable, "-u", "-c", code]
    cancel = False
    def phase(name):
        nonlocal cancel
        if mode == "cancel" and name == "evaluating":
            cancel = True
    result = module.execute(invocation, wall_seconds=1 if mode == "timeout" else 5,
                            log_bytes=1024, phase=phase, cancelled=lambda: cancel)
    assert result["status"] == ("cancelled" if mode == "cancel" else "failed")
    assert result["completed_cases"] == 0 and result["cases"] == []
    assert result["execution_errors"] == (0 if mode == "cancel" else 1)
    assert result["stop_reason"] and result["cleanup_complete"]
    assert len(stopped(invocation)["processes"]) == 1


def test_cleanup_errors_propagate_instead_of_reporting_success(invocation, monkeypatch):
    original = module.OwnedProcesses
    class CleanupFailure(original):
        def close(self):
            super().close()
            raise OSError("synthetic cleanup identity error")
    monkeypatch.setattr(module, "OwnedProcesses", CleanupFailure)
    with pytest.raises(OSError, match="cleanup identity"):
        module.execute(invocation)
    stopped(invocation)
