"""Actual CPU MuJoCo state restoration and bounded resource trial contracts."""
import copy
import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest

from local_platform.generation.portable.engines import MujocoEngine
from local_platform.generation.portable.task import HOME, Kinematics, scene, script_targets
from local_platform.resource_execution import worker
from local_platform.native.worker_identity import worker_code_identity


def execute(request):
    return worker.execute(dict(request, implementation_sha256=worker_code_identity(worker.WORKER_MODULE)))


@pytest.fixture
def sampled():
    pytest.importorskip("mujoco")
    settings = scene(42)
    return settings, execute({"operation": "sample", "settings": settings})


def test_native_sample_saves_complete_integration_state_and_physical_pose(sampled):
    import mujoco

    settings, result = sampled
    kin = Kinematics(settings)
    start, _ = script_targets(settings)
    engine = MujocoEngine(settings, kin.solve(start, HOME, iterations=250), rgb=False)
    try:
        spec = mujoco.mjtState.mjSTATE_INTEGRATION
        expected = np.empty(mujoco.mj_stateSize(engine.model, spec))
        mujoco.mj_getState(engine.model, engine.data, expected, spec)
        np.testing.assert_array_equal(result["snapshot"]["values"], expected)
        assert result["snapshot"]["steps"] == 0
        assert result["snapshot"]["origin"] == engine.origin
        assert result["initial_state"]["object_poses"]["cube"]["position"] == result["observation"]["cube_position_m"]
        assert result["initial_state"]["joint_positions"]["robot"] == result["observation"]["joint_position_rad"]
        assert result["observation"]["cube_position_m"][2] != settings["cube_position_m"][2]
    finally:
        engine.close()


def test_native_trial_restores_every_observation_and_result_exactly(sampled):
    settings, sample = sampled
    request = {"operation": "trial", "settings": settings, "snapshot": sample["snapshot"], "max_steps": 120}
    first, second = execute(request), execute(copy.deepcopy(request))
    assert first == second
    assert first["initial_observation"] == sample["observation"]
    assert len(first["observations"]) == 121
    assert first["control_steps"] == 120
    assert first["provenance"]["physics_steps"] == 1440
    assert first["simulation_time"] == pytest.approx(6.0, abs=1e-10)
    assert first["quality"]["native_success"]
    assert first["termination"] == "time_limit"
    assert first["task_result"] == "success"
    assert first["quality"]["cube_displacement_m"] >= 0.09
    assert not first["images"]


def test_short_native_trial_is_not_success(sampled):
    settings, sample = sampled
    result = execute({"operation": "trial", "settings": settings,
                             "snapshot": sample["snapshot"], "max_steps": 2})
    assert not result["quality"]["native_success"]
    assert result["termination"] == "time_limit"
    assert result["task_result"] == "failure"
    assert result["control_steps"] == 2
    assert result["provenance"]["physics_steps"] == 24


def test_restored_saved_state_matches_direct_native_replay_instead_of_default_reset(sampled):
    import mujoco

    settings, sample = sampled
    snapshot = copy.deepcopy(sample["snapshot"])
    kin = Kinematics(settings)
    start, targets = script_targets(settings)
    engine = MujocoEngine(settings, kin.solve(start, HOME, iterations=250), rgb=False)
    try:
        spec = mujoco.mjtState.mjSTATE_INTEGRATION
        values = np.asarray(snapshot["values"])
        mujoco.mj_setState(engine.model, engine.data, values, spec)
        engine.data.qpos[7] += 0.001
        engine.data.qvel[7] = 0.01
        mujoco.mj_getState(engine.model, engine.data, values, spec)
        snapshot["values"] = values.tolist()
        mujoco.mj_forward(engine.model, engine.data)
        expected = [worker._observation(engine)]
        for target in targets[:8]:
            engine.step(kin.solve(target, engine.data.qpos[:7]))
            expected.append(worker._observation(engine))
    finally:
        engine.close()
    result = execute({"operation": "trial", "settings": settings, "snapshot": snapshot, "max_steps": 8})
    assert result["initial_observation"] != sample["observation"]
    assert result["observations"] == expected


@pytest.mark.parametrize("field,value", [
    ("model_xml_sha256", "0" * 64), ("runtime_identity", {}),
    ("spec", "mjSTATE_QPOS"), ("values", [0.]), ("steps", 12), ("origin", 0.),
])
def test_snapshot_mismatch_is_rejected(sampled, field, value):
    settings, sample = sampled
    snapshot = copy.deepcopy(sample["snapshot"])
    snapshot[field] = value
    with pytest.raises(ValueError):
        execute({"operation": "trial", "settings": settings, "snapshot": snapshot})


@pytest.mark.parametrize("injection", ["nan", "control", "velocity", "external_force"])
def test_snapshot_cannot_inject_invalid_dynamics(sampled, injection):
    import mujoco

    settings, sample = sampled
    snapshot = copy.deepcopy(sample["snapshot"])
    kin = Kinematics(settings)
    start, _ = script_targets(settings)
    engine = MujocoEngine(settings, kin.solve(start, HOME, iterations=250), rgb=False)
    try:
        spec = mujoco.mjtState.mjSTATE_INTEGRATION
        values = np.asarray(snapshot["values"])
        mujoco.mj_setState(engine.model, engine.data, values, spec)
        if injection == "nan":
            engine.data.qpos[0] = np.nan
        elif injection == "control":
            engine.data.ctrl[0] += 0.1
        elif injection == "velocity":
            engine.data.qvel[7] = 2.
        else:
            engine.data.xfrc_applied[engine.model.body("cube").id, 0] = 1.
        mujoco.mj_getState(engine.model, engine.data, values, spec)
        snapshot["values"] = values.tolist()
    finally:
        engine.close()
    with pytest.raises(ValueError):
        execute({"operation": "trial", "settings": settings, "snapshot": snapshot})


def test_runtime_identity_includes_resource_and_portable_sources():
    pytest.importorskip("mujoco")
    identity = worker.runtime_identity()
    assert "local_platform/resource_execution/worker.py" in identity["sources"]
    for name in ("__init__.py", "task.py", "engines.py"):
        assert f"local_platform/generation/portable/{name}" in identity["sources"]
    assert all(identity["versions"][key] for key in ("python", "numpy", "mujoco"))
    assert len(identity["sha256"]) == 64


@pytest.mark.parametrize("updates", [{"settings": {**scene(42), "ignored": 1}},
                                      {"max_steps": 0}, {"max_steps": True},
                                      {"render": "false"}, {"operation": "evaluate"}])
def test_unsupported_request_fields_are_rejected(sampled, updates):
    settings, sample = sampled
    request = {"operation": "trial", "settings": settings, "snapshot": sample["snapshot"], **updates}
    with pytest.raises(ValueError):
        execute(request)


def test_cli_writes_structured_failure_and_limits_input(tmp_path):
    request = tmp_path / "request.json"
    output = tmp_path / "result.json"
    request.write_text('{"operation":"trial","settings":{}}')
    process = subprocess.run([sys.executable, "-m", "local_platform.resource_execution.worker", str(request), str(output)],
                             cwd=Path(__file__).resolve().parents[2], capture_output=True, timeout=30)
    assert process.returncode == 1
    result = json.loads(output.read_text())
    assert result["status"] == "failed"
    assert result["error"]["type"] == "ValueError"
    request.write_bytes(b" " * (worker.MAX_JSON_BYTES + 1))
    assert worker.main([str(request), str(output)]) == 1
    assert "size limit" in json.loads(output.read_text())["error"]["message"]
    assert not list(tmp_path.glob("*.tmp"))


def test_output_size_is_bounded(monkeypatch):
    monkeypatch.setattr(worker, "MAX_JSON_BYTES", 100)
    with pytest.raises(ValueError, match="size limit"):
        worker._json_bytes({"oversized": "x" * 100})


@pytest.fixture
def mocked_service_limits(monkeypatch):
    import ctypes
    import resource
    import signal
    from types import SimpleNamespace

    calls = []
    def prctl(*args):
        calls.append(("prctl", args))
        return 0
    monkeypatch.setenv("SIM_PLATFORM_RESOURCE_PARENT_PID", "1234")
    monkeypatch.setattr(worker.sys, "platform", "linux")
    monkeypatch.setattr(worker.os, "getppid", lambda: 1234)
    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(prctl=prctl))
    monkeypatch.setattr(signal, "signal", lambda *args: calls.append(("signal", args)))
    monkeypatch.setattr(signal, "alarm", lambda seconds: calls.append(("alarm", seconds)))
    monkeypatch.setattr(resource, "getrlimit", lambda which: (resource.RLIM_INFINITY, resource.RLIM_INFINITY))
    monkeypatch.setattr(resource, "setrlimit", lambda *args: calls.append(("setrlimit", args)))
    return calls


def test_service_limits_arm_parent_death_alarm_and_file_budget(mocked_service_limits):
    import resource
    import signal

    worker._configure_service_limits()
    assert mocked_service_limits == [
        ("prctl", (1, signal.SIGKILL, 0, 0, 0)),
        ("signal", (signal.SIGALRM, signal.SIG_DFL)),
        ("alarm", 85),
        ("setrlimit", (resource.RLIMIT_FSIZE, (worker.MAX_JSON_BYTES, worker.MAX_JSON_BYTES))),
    ]


def test_service_limits_reject_parent_death_race(monkeypatch, mocked_service_limits):
    monkeypatch.setattr(worker.os, "getppid", lambda: 1)
    with pytest.raises(RuntimeError, match="parent PID changed"):
        worker._configure_service_limits()
    assert [name for name, _ in mocked_service_limits] == ["prctl"]


def test_direct_cli_has_no_service_process_limits(monkeypatch, mocked_service_limits):
    monkeypatch.delenv("SIM_PLATFORM_RESOURCE_PARENT_PID")
    worker._configure_service_limits()
    assert mocked_service_limits == []


def test_service_limits_reject_unsupported_platform(monkeypatch, mocked_service_limits):
    monkeypatch.setattr(worker.sys, "platform", "darwin")
    with pytest.raises(RuntimeError, match="requires Linux"):
        worker._configure_service_limits()
    assert mocked_service_limits == []


@pytest.mark.parametrize("pid", ["invalid", "0", "-1"])
def test_service_limits_reject_invalid_parent_pid(monkeypatch, mocked_service_limits, pid):
    monkeypatch.setenv("SIM_PLATFORM_RESOURCE_PARENT_PID", pid)
    with pytest.raises(ValueError, match="positive integer"):
        worker._configure_service_limits()
    assert mocked_service_limits == []


def test_service_limits_preserve_a_stricter_inherited_file_limit(monkeypatch, mocked_service_limits):
    import resource

    monkeypatch.setattr(resource, "getrlimit", lambda which: (1024, 4096))
    worker._configure_service_limits()
    assert mocked_service_limits[-1] == ("setrlimit", (resource.RLIMIT_FSIZE, (1024, 1024)))


def test_service_limits_fail_closed_when_prctl_fails(monkeypatch, mocked_service_limits):
    import ctypes
    from types import SimpleNamespace

    def fail(*args):
        return -1
    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(prctl=fail))
    monkeypatch.setattr(ctypes, "get_errno", lambda: 1)
    with pytest.raises(OSError, match="parent-death protection"):
        worker._configure_service_limits()
    assert mocked_service_limits == []


@pytest.mark.skipif(sys.platform != "linux", reason="Linux parent-death signals")
def test_service_worker_is_killed_when_its_actual_parent_exits():
    # A separate supervisor becomes a subreaper, so the killed grandchild is
    # reaped here instead of leaving an orphan/zombie in the test host.
    script = """
import ctypes
import json
import os
import signal
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
read_fd, write_fd = os.pipe()
parent = os.fork()
if parent == 0:
    child = os.fork()
    if child == 0:
        os.close(read_fd)
        os.environ['SIM_PLATFORM_RESOURCE_PARENT_PID'] = str(os.getppid())
        from local_platform.resource_execution.worker import _configure_service_limits
        _configure_service_limits()
        os.write(write_fd, b'1')
        os.close(write_fd)
        signal.pause()
        os._exit(3)
    os.close(write_fd)
    assert os.read(read_fd, 1) == b'1'
    os.close(read_fd)
    os._exit(0)
os.close(read_fd)
os.close(write_fd)
assert os.waitpid(parent, 0)[1] == 0
_, status = os.waitpid(-1, 0)
assert os.waitstatus_to_exitcode(status) == -signal.SIGKILL
print(json.dumps({'parent_death_signal': 'SIGKILL', 'child_reaped': True}))
"""
    process = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[2],
                             capture_output=True, text=True, timeout=10)
    assert process.returncode == 0, process.stderr
    assert json.loads(process.stdout) == {"parent_death_signal": "SIGKILL", "child_reaped": True}
