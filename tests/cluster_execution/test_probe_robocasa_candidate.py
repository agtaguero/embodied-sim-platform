"""Exercise the offline scene probe's boundaries without any device, model or site."""
from hashlib import sha256
import json
import os
import signal
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.native import allocated_resources as allocation, cpu_resources
from local_platform.robocasa_execution import io, native, reference
from scripts.dev import probe_robocasa_candidate as probe


@pytest.fixture
def lease(monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_CPU_SLOTS", "4")
    monkeypatch.setenv("SIM_PLATFORM_CPU_THREADS", "4")
    monkeypatch.setenv("SIM_PLATFORM_CONTAINER_GPU_COUNT", "1")
    monkeypatch.setenv("SIM_PLATFORM_ASSIGNED_GPU", "GPU-sample")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-sample")
    monkeypatch.setenv("MUJOCO_EGL_DEVICE_ID", "1")
    monkeypatch.setenv("MUJOCO_GL", "egl")
    monkeypatch.setenv("PYOPENGL_PLATFORM", "egl")
    monkeypatch.setattr(cpu_resources, "available_slots", lambda: 4)
    checked = []
    monkeypatch.setattr(allocation, "_verify_cuda", checked.append)
    monkeypatch.setattr(allocation, "_egl_devices", lambda: [(1, "GPU-other"), (3, "GPU-sample")])
    return checked


def test_probe_uses_lease_and_maps_egl_by_uuid(lease):
    probe.bind_device()
    assert lease == ["GPU-sample"]
    assert os.environ["MUJOCO_EGL_DEVICE_ID"] == "3"


@pytest.mark.parametrize("key,value", [("CUDA_VISIBLE_DEVICES", "0"), ("SIM_PLATFORM_CPU_SLOTS", "2"),
                                       ("SIM_PLATFORM_CONTAINER_GPU_COUNT", "2"), ("SIM_PLATFORM_ASSIGNED_GPU", "")])
def test_reject_invalid_lease_before_talking_to_driver(lease, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    with pytest.raises((ValueError, RuntimeError)):
        probe.bind_device()
    assert not lease


def test_reject_excess_cpu_and_missing_device(lease, monkeypatch):
    monkeypatch.setattr(cpu_resources, "available_slots", lambda: 3)
    with pytest.raises(ValueError, match="CPU budget"):
        probe.bind_device()
    assert not lease
    monkeypatch.setattr(cpu_resources, "available_slots", lambda: 4)
    monkeypatch.setattr(allocation, "_egl_devices", lambda: [(0, "GPU-other")])
    with pytest.raises(RuntimeError, match="exactly one"):
        probe.bind_device()
    assert lease == ["GPU-sample"]


def test_application_and_assets_must_be_direct_read_only_mounts(tmp_path, monkeypatch):
    root = tmp_path.resolve()
    (root / "tree").mkdir()
    (root / "alias").symlink_to(root / "tree")
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_flag=os.ST_RDONLY if p == root else 0))
    with pytest.raises(ValueError, match="read-only"):
        probe.check_mounts(root, ["tree"])
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(f_flag=os.ST_RDONLY))
    with pytest.raises(ValueError, match="direct"):
        probe.check_mounts(root, ["alias"])
    probe.check_mounts(root, ["tree"])


@pytest.mark.parametrize("full", [True, False])
def test_manifest_and_full_verification_are_distinct(tmp_path, monkeypatch, full):
    from local_platform import robocasa_assets

    collected = []
    monkeypatch.setattr(probe, "check_mounts", lambda root, names: collected.extend(names))
    snapshot = dict(manifest_sha256="m", file_count=12, size_bytes=90, content_digest="d", assets_verified=full)

    def read(root, *, verify_assets):
        assert verify_assets is full and root == tmp_path
        return dict(snapshot, trees={"private": "never in report"})

    monkeypatch.setattr(reference, "asset_identity", read)
    assert probe.assets(tmp_path, full) == snapshot
    assert set(collected) == {robocasa_assets.MANIFEST, *robocasa_assets.TREES.values()}
    snapshot["assets_verified"] = not full
    with pytest.raises(ValueError, match="verification scope"):
        probe.assets(tmp_path, full)


def observation():
    raw = {name: np.arange(size, dtype=np.float32) for name, size in io.STATE_FIELDS}
    raw[io.INSTRUCTION] = "test instruction"
    for i, name in enumerate(io.CAMERAS):
        raw[name] = np.zeros((256, 256, 3), dtype=np.uint8)
        raw[name][0, 1] = i + 1
    return raw


class Scene:
    def __init__(self):
        self.steps = 0
        self.frame = observation()

    def reset(self, seed):
        assert seed == 7
        return self.frame, {"steps": 0, "native_timestep": 0, "simulation_time": 0.5, "xml": "scene",
                            "xml_sha256": "xml", "identity_sha256": "worker",
                            "initial_observation": io.summary(io.observation(self.frame))}

    def snapshot(self):
        return {"steps": self.steps, "native_timestep": self.steps, "simulation_time": 0.5 + self.steps / 20,
                "rng_sha256": "rng", "sim_state_sha256": str(self.steps)}

    def step(self, action):
        assert action == [0.] * 12
        self.steps += 1
        return dict(Scene.snapshot(self), reward=0, terminated=False, truncated=False,
                    action_dim=12, observation=self.frame)

    def rerender_observation(self):
        redraw = observation()
        redraw[io.CAMERAS[0]][0, 0, 2] = 255
        return redraw


def test_report_keeps_raw_coordinates_and_pixel_differences_separate(capsys):
    env = Scene()
    report = probe.episode(env)
    assert env.steps == len(report["steps"]) == 3
    state = io.summary(io.observation(env.frame))["state"]
    assert state[9] == 2 and report["initial"]["base_outside_unit_box"] is True
    assert report["initial"]["state"] == sha256(json.dumps(state).encode()).hexdigest()
    assert report["redraw"][io.CAMERAS[0]] == {"pixels": 1, "max": 255}
    assert report["redraw"][io.CAMERAS[1]] == {"pixels": 0, "max": 0}
    probe.event("finished", **report)
    line = capsys.readouterr().out
    assert "test instruction" not in line and json.loads(line.removeprefix("RESULT "))["scene"] == "xml"


@pytest.mark.parametrize("fault", ["blank", "duplicate", "wrong_dtype", "nan"])
def test_bad_frames_or_states_cannot_pass(fault):
    env = Scene()
    if fault == "blank":
        env.frame[io.CAMERAS[0]].fill(0)
    elif fault == "duplicate":
        env.frame[io.CAMERAS[1]] = env.frame[io.CAMERAS[0]]
    elif fault == "nan":
        env.frame["state.base_position"][0] = np.nan
    else:
        env.frame[io.CAMERAS[0]] = env.frame[io.CAMERAS[0]].astype(np.int32)
    with pytest.raises(ValueError):
        probe.episode(env)


@pytest.mark.parametrize("key,value", [("simulation_time", 0.54), ("steps", 2), ("native_timestep", 0),
                                       ("terminated", True), ("truncated", True), ("action_dim", 11),
                                       ("reward", float("nan")), ("sim_state_sha256", "stale")])
def test_bad_step_cannot_pass(monkeypatch, key, value):
    env = Scene()
    monkeypatch.setattr(env, "step", lambda action: {**Scene.step(env, action), key: value})
    with pytest.raises(ValueError, match="cycle|advance"):
        probe.episode(env)


@pytest.mark.parametrize("key", ["steps", "native_timestep", "rng_sha256", "sim_state_sha256", "simulation_time"])
def test_redraw_must_preserve_the_episode(monkeypatch, key):
    env = Scene()
    monkeypatch.setattr(env, "snapshot", lambda: {**Scene.snapshot(env), key: "different"})
    with pytest.raises(ValueError, match="Redraw"):
        probe.episode(env)


@pytest.mark.parametrize("failure", ["cancelled", "error", "cleanup", "horizon", "controller", "ok"])
def test_preconstruction_identity_and_cleanup(tmp_path, monkeypatch, failure):
    proof = dict(files_sha256={"robocasa": "a", "robosuite": "b"}, controller_sha256="c")
    identity = dict(source={"files_sha256": "a"}, robosuite_source={"files_sha256": "b"},
                    controller_config_sha256="bad" if failure == "controller" else "c",
                    requirements_drift=[], platform_source_sha256={"native.py": "d"})
    settings = {"horizon": 2 if failure == "horizon" else 3, "control_freq": 20}
    monkeypatch.setattr(native, "inspect_runtime", lambda *args: (tmp_path, settings, identity))
    calls = []

    def create(source, task, split, seed, expected_identity, identity_scope):
        calls.append("created")
        assert (source, task, split, seed) == (tmp_path, probe.TASKS[1], "pretrain", 7)
        assert expected_identity == identity and identity_scope == "preconstruction"
        env = Scene()

        def close():
            calls.append("closed")
            return dict(closed=True, native_viewer_released=True, native_sim_released=failure != "cleanup")

        env.close = close
        if failure == "cancelled":
            env.step = probe.terminate
        if failure == "error":
            env.frame[io.CAMERAS[0]].fill(0)
        return env

    monkeypatch.setattr(native, "NativeRoboCasa", create)
    if failure == "ok":
        result = probe.scene(tmp_path, probe.TASKS[1], 3, proof)
        assert result["closed"]["native_sim_released"] and result["platform"] == identity["platform_source_sha256"]
    else:
        with pytest.raises(SystemExit if failure == "cancelled" else ValueError) as error:
            probe.scene(tmp_path, probe.TASKS[1], 3, proof)
        if failure == "cancelled":
            assert error.value.code == 128 + signal.SIGTERM
    assert calls == ([] if failure in {"controller", "horizon"} else ["created", "closed"])
