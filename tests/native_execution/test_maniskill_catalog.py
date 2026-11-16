"""Catalog coverage and evaluation semantics; fixtures are not native evidence."""
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import gymnasium as gym
import numpy as np
import pytest

from local_platform.runners import maniskill as runner


def test_catalog_covers_registry_including_control_tasks_but_not_empty_templates():
    data = runner.catalog()
    tasks = data["tasks"]
    ids = {task["id"] for task in tasks}
    excluded = {task["native_id"] for task in data["excluded_tasks"]}
    assert data["source"]["version"] == "3.0.1"
    assert len(tasks) == len(ids) == 62
    assert len(excluded) == 12
    assert len(ids | excluded) == data["source"]["official_registry_count"] == 74
    assert not ids & excluded
    assert not any("SceneManipulation" in t for t in ids)
    assert "Empty-v1" not in ids and "RoboCasaKitchen-v1" not in ids
    assert {"control", "tabletop", "dexterity", "humanoid", "quadruped", "mobile_manipulation", "digital_twins", "drawing", "fmb"} == {t["suite"] for t in tasks}
    assert {t for t in ids if t.startswith("MS-")} == {
        "MS-CartpoleBalance-v1", "MS-CartpoleSwingUp-v1", "MS-HopperStand-v1", "MS-HopperHop-v1",
        "MS-HumanoidStand-v1", "MS-HumanoidWalk-v1", "MS-HumanoidRun-v1", "MS-AntWalk-v1", "MS-AntRun-v1",
    }
    assert {"PickCube-v1", "PushCube-v1", "TwoRobotPickCube-v1", "AssemblingKits-v1", "PutCarrotOnPlateInScene-v1", "DrawSVG-v1"} <= ids
    assert data["unsupported_scope"][0]["id"] == "maniskill2_soft_body"
    for task in tasks:
        assert task["native_id"] == task["id"]
        assert task["default_robot"] in task["supported_robots"]
        assert task["default_reward_mode"] in task["supported_reward_modes"]
        assert task["default_observation_mode"] in task["supported_observation_modes"]
        assert task["max_episode_steps"] > 0
        assert len(task["source_sha256"]) == 64
        assert "/v3.0.1/" in task["task_card_url"]
        for asset in task["required_assets"]:
            assert not Path(asset["path"]).is_absolute()
            assert ".." not in Path(asset["path"]).parts
            # MS_ASSET_DIR is a root; ManiSkill appends data/ internally.
            assert Path(asset["path"]).parts[0] == "data"


def test_catalog_does_not_import_native_dependencies():
    import subprocess
    probe = "import sys; from local_platform.runners.maniskill import catalog; catalog(); assert 'torch' not in sys.modules; assert 'mani_skill' not in sys.modules"
    subprocess.run([sys.executable, "-c", probe], check=True)


@pytest.mark.parametrize("task_id,robot", [
    ("MS-CartpoleBalance-v1", "cart_pole"), ("MS-CartpoleSwingUp-v1", "cart_pole"),
    ("MS-HopperStand-v1", "hopper"), ("MS-HopperHop-v1", "hopper"),
    ("MS-AntWalk-v1", "ant"), ("MS-AntRun-v1", "ant"),
])
def test_embedded_control_robots_keep_the_native_class_default(task_id, robot):
    task = runner.task_metadata(task_id)
    assert task["default_robot"] == robot and task["fixed_robot"] is True
    assert task["supported_robots"] == [robot] and task["robot_assets"] == {robot: []}
    assert task["default_reward_mode"] == "normalized_dense"
    kwargs = runner._make_kwargs(task, {"robot_id": robot, "simulation_backend": "physx_cpu"}, False, False)
    assert "robot_uids" not in kwargs
    assert kwargs["render_backend"] == ("gpu" if robot == "cart_pole" else "none")
    with pytest.raises(ValueError, match="not supported"):
        runner._make_kwargs(task, {"robot_id": "panda", "simulation_backend": "physx_cpu"}, False, False)


def test_assets_are_visible_before_native_execution(tmp_path):
    task = runner.task_metadata("PickSingleYCB-v1")
    ready, reason = runner.task_availability(task, tmp_path)
    assert not ready and "ycb" in reason
    for asset in task["required_assets"]:
        path = tmp_path / asset["path"]
        path.mkdir(parents=True)
    assert not runner.task_availability(task, tmp_path)[0]  # failed download's empty directory
    for asset in task["required_assets"]:
        (tmp_path / asset["path"] / "fixture.txt").write_text("test asset fixture")
    assert runner.task_availability(task, tmp_path) == (True, None)
    (tmp_path / task["required_assets"][0]["path"] / ".sim-platform-incomplete").write_text("failed download")
    assert runner.task_availability(task, tmp_path)[0] is False
    path = tmp_path / task["required_assets"][0]["path"]
    (path / ".sim-platform-incomplete").unlink()
    path.with_name(path.name + ".sim-platform-incomplete").write_text("extraction in progress")
    assert runner.task_availability(task, tmp_path)[0] is False


def test_cuda_alone_does_not_make_visual_tasks_available(monkeypatch):
    import json
    probe = {"version": "3.0.1", "physx_version": "fixture", "cuda_available": True,
             "render_device_available": False, "svgpathtools": True,
             "tasks": [task["native_id"] for task in runner.catalog()["tasks"]]}
    monkeypatch.setattr(runner.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=json.dumps(probe)))
    monkeypatch.setattr(runner, "task_availability", lambda *a: (True, None))
    status = runner.runtime_status(sys.executable)
    assert status["tasks"]["PickCube-v1"]["available"]
    assert status["tasks"]["MS-HopperHop-v1"]["available"]
    assert not status["tasks"]["MS-CartpoleBalance-v1"]["available"]
    assert not status["tasks"]["MS-CartpoleSwingUp-v1"]["available"]
    assert not status["tasks"]["PutCarrotOnPlateInScene-v1"]["available"]
    assert not status["tasks"]["DrawTriangle-v1"]["available"]
    assert "rendering device" in status["tasks"]["PutCarrotOnPlateInScene-v1"]["reason"]


def test_kwargs_use_each_tasks_robot_reward_and_observation_contract():
    task = runner.task_metadata("PlugCharger-v1")
    kwargs = runner._make_kwargs(task, {"simulation_backend": "physx_cpu"}, False, False)
    assert kwargs["reward_mode"] == task["supported_reward_modes"][0] == "none"
    assert "robot_uids" not in kwargs and "control_mode" not in kwargs
    task = runner.task_metadata("TwoRobotPickCube-v1")
    assert runner._make_kwargs(task, {"control_mode": "pd_joint_delta_pos", "simulation_backend": "physx_cpu"}, False, False)["control_mode"] == ["pd_joint_delta_pos"] * 2
    with pytest.raises(ValueError, match="Robot"):
        runner._make_kwargs(task, {"robot_id": "panda", "simulation_backend": "physx_cpu"}, False, False)
    digital = runner.task_metadata("PutCarrotOnPlateInScene-v1")
    with pytest.raises(RuntimeError, match="CUDA-enabled"):
        runner._make_kwargs(digital, {}, False, False)
    with pytest.raises(ValueError, match="observation"):
        runner._make_kwargs(digital, {"observation_mode": "state"}, False, True)
    assert runner._make_kwargs(digital, {}, False, True)["obs_mode"] == "rgb+segmentation"
    assert runner._make_kwargs(runner.task_metadata("DrawTriangle-v1"), {}, False, True)["render_backend"] == "gpu"
    with pytest.raises(ValueError, match="simulation_backend"):
        runner._make_kwargs(task, {"simulation_backend": "arbitrary"}, False, True)
    with pytest.raises(ValueError, match="control mode"):
        runner._make_kwargs(task, {"control_mode": "../../arbitrary"}, False, True)
    assert "arbitrary_kwarg" not in runner._make_kwargs(task, {"arbitrary_kwarg": 1, "simulation_backend": "physx_cpu"}, False, False)


def test_dict_actions_and_observations_preserve_multi_robot_structure():
    space = gym.spaces.Dict({"left": gym.spaces.Box(-1, 1, (1, 3)), "right": gym.spaces.Box(0.1, 1, (1, 2))})
    action = runner._zero_action(space)
    assert space.contains(action)
    assert set(action) == {"left", "right"}
    assert np.array_equal(action["left"], [[0, 0, 0]])
    obs = {"agent": {"left": {"qpos": np.array([[1., 2.]])}, "right": {"qpos": np.array([[3., 4.]])}},
           "sensor_data": {"camera": {"rgb": np.full((1, 2, 2, 3), 255)}}}
    assert runner._observation_values(obs).tolist() == [1, 2, 3, 4]


@pytest.fixture
def native_fixture(monkeypatch):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    state = SimpleNamespace(success_steps={1}, failures=set(), no_success=False, closes=0, events=[], made=[], steps=0)
    space = gym.spaces.Dict({"robot-a": gym.spaces.Box(-1, 1, (1, 2)), "robot-b": gym.spaces.Box(-1, 1, (1, 2))})

    class Env:
        action_space = space
        control_freq = 20
        agent = SimpleNamespace(control_mode={"robot-a": "pd_joint_delta_pos", "robot-b": "pd_joint_delta_pos"})

        def __init__(self):
            self.unwrapped = self

        def reset(self, seed):
            self.step_num = 0
            return {"agent": {"qpos": np.array([[0., 0.]])}}, {}

        def step(self, action):
            assert space.contains(action)
            state.steps += 1
            self.step_num += 1
            success = self.step_num in state.success_steps
            info = {"fail": np.array([self.step_num in state.failures])}
            if not state.no_success:
                info["success"] = np.array([success])
            return {"agent": {"qpos": np.array([[self.step_num, 0.]])}}, np.array([1.]), np.array([success]), np.array([False]), info

        def close(self):
            state.closes += 1

    def make(task_id, **kwargs):
        state.made.append((task_id, kwargs))
        return Env()

    mani_skill = ModuleType("mani_skill")
    envs = ModuleType("mani_skill.envs")
    utils = ModuleType("mani_skill.utils")
    download = ModuleType("mani_skill.utils.download_asset")
    download.prompt_yes_no = lambda message: True
    utils.download_asset = download
    registration = ModuleType("mani_skill.utils.registration")
    registration.REGISTERED_ENVS = {"TwoRobotPickCube-v1": SimpleNamespace()}
    modules = {"mani_skill": mani_skill, "mani_skill.envs": envs, "mani_skill.utils": utils,
               "mani_skill.utils.download_asset": download, "mani_skill.utils.registration": registration,
               "torch": SimpleNamespace(set_num_threads=lambda n: None, cuda=SimpleNamespace(is_available=lambda: False))}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(gym, "make", make)
    monkeypatch.setattr(runner, "_verify_native_task", lambda task, native: None)
    monkeypatch.setattr(runner.importlib.metadata, "version", lambda name: "3.0.1" if name == "mani-skill" else "fixture")
    state.spec = {"simulation_backend": "physx_cpu", "task": "TwoRobotPickCube-v1", "policy": "zero", "episodes": 1, "max_steps": 3, "seed": 7}
    state.emit = lambda *args, **kwargs: state.events.append((args, kwargs))
    state.record = lambda trajectory, episode, step, observation: trajectory.append({"step":step,"values":observation.tolist()})
    return state


def test_success_once_and_success_at_end_differ_without_early_stop(native_fixture):
    state = native_fixture
    episodes, trajectory, versions, details = runner.run(state.spec, state.emit, state.record)
    assert episodes[0]["success"] is True
    assert episodes[0]["success_once"] is True
    assert episodes[0]["success_at_end"] is False
    assert episodes[0]["steps"] == 3 and episodes[0]["reward"] == 3
    assert len(trajectory) == 4 and state.closes == 1
    assert details["robot"] == ["panda_wristcam"] * 2
    assert "control_mode" not in state.made[0][1]


def test_native_failure_stops_and_missing_success_stays_unknown(native_fixture):
    state = native_fixture
    state.no_success, state.success_steps, state.failures = True, set(), {2}
    episodes, *_ = runner.run(state.spec, state.emit, state.record)
    assert episodes[0]["steps"] == 2
    assert episodes[0]["success"] is None
    assert episodes[0]["success_once"] is None
    assert episodes[0]["success_at_end"] is None


def test_native_horizon_is_never_extended(native_fixture):
    state = native_fixture
    state.spec["max_steps"] = 300
    episodes, _, _, details = runner.run(state.spec, state.emit, state.record)
    assert episodes[0]["steps"] == details["effective_max_episode_steps"] == 100


def test_rejects_unregistered_tasks_before_importing_simulator():
    with pytest.raises(ValueError, match="Unregistered"):
        runner.run({"task":"Empty-v1"}, lambda *a,**k: None, lambda *a: None)


def test_default_prefers_gpu_and_cpu_must_be_explicit():
    task = runner.task_metadata("PickCube-v1")
    assert runner._make_kwargs(task, {}, False, True)["sim_backend"] == "physx_cuda"
    assert runner._make_kwargs(task, {"simulation_backend": "physx_cpu"}, False, False)["sim_backend"] == "physx_cpu"
    with pytest.raises(RuntimeError, match="CUDA-enabled"):
        runner._make_kwargs(task, {}, False, False)
