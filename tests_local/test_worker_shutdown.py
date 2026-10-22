"""The native simulator may terminate the process inside its close callback."""

import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def run_worker_with_native_exit(tmp_path, *, fail):
    """Use a child process so both prctl and os._exit stay outside pytest."""
    spec_path = tmp_path / "spec.json"
    output = tmp_path / "output"
    spec_path.write_text(json.dumps({
        "benchmark_id": "physics-lab", "task_id": "cube-drop",
        "backend_id": "physx", "policy_id": "passive",
        "episodes": 1, "max_steps": 1, "seed": 42,
    }))
    program = '''
import json
import os
import sys
import types
from pathlib import Path
from local_platform import worker

spec_path, output_path, failure = sys.argv[1:]
output = Path(output_path)

def native_shutdown(*, exit_code):
    # Persist what was observable at the exact native shutdown boundary.
    result = output / "result.json"
    evidence = {
        "exit_code": exit_code,
        "result": json.loads(result.read_text()) if result.exists() else None,
        "temporary_result_exists": (output / "result.json.tmp").exists(),
    }
    (output / "shutdown.json").write_text(json.dumps(evidence))
    os._exit(exit_code)

def run(spec, emit, record, register_shutdown):
    register_shutdown(native_shutdown)
    if failure == "1":
        raise RuntimeError("injected native step failure")
    return ([{"episode": 1, "seed": 42, "reward": 0.0, "steps": 1,
              "success": True, "terminated": False, "truncated": True}],
            [], {"isaacsim": "6.2.0"}, {"active_physics_engine": "physx"})

runner = types.ModuleType("local_platform.runners.isaac62")
runner.run = run
sys.modules[runner.__name__] = runner
sys.argv = ["worker", "--spec", spec_path, "--output-dir", output_path]
worker.main()
raise AssertionError("Native shutdown unexpectedly returned")
'''
    process = subprocess.run(
        [sys.executable, "-c", program, str(spec_path), str(output), str(int(fail))],
        cwd=ROOT, capture_output=True, text=True, timeout=15,
    )
    shutdown = json.loads((output / "shutdown.json").read_text())
    events = [json.loads(line) for line in process.stdout.splitlines()]
    return process, output, shutdown, events


def test_result_is_persisted_and_flushed_before_native_success_exit(tmp_path):
    process, output, shutdown, events = run_worker_with_native_exit(tmp_path, fail=False)

    assert process.returncode == 0, process.stderr
    assert shutdown["exit_code"] == 0
    assert not shutdown["temporary_result_exists"]
    result = json.loads((output / "result.json").read_text())
    assert shutdown["result"] == result
    assert result["summary"]["completed_episodes"] == 1
    assert result["provenance"]["active_physics_engine"] == "physx"
    assert result["provenance"]["is_mock"] is False
    assert result["provenance"]["eligible_for_comparison"] is False
    result_events = [event for event in events if event["type"] == "result"]
    assert len(result_events) == 1
    assert result_events[0]["summary"] == result["summary"]


def test_runner_failure_preserves_nonzero_native_exit_without_success_artifact(tmp_path):
    process, output, shutdown, events = run_worker_with_native_exit(tmp_path, fail=True)

    assert process.returncode == 1
    assert shutdown["exit_code"] == 1
    assert shutdown["result"] is None
    assert not shutdown["temporary_result_exists"]
    assert not (output / "result.json").exists()
    assert not any(event["type"] == "result" for event in events)
    assert any(event.get("level") == "error" and "injected native step failure" in event["message"]
               for event in events)
    assert "RuntimeError: injected native step failure" in process.stderr
