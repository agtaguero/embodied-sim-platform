"""Native command/transition tests without importing GPU runtimes."""
import json
from pathlib import Path
import random
import sys
import time
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.native import (
    CandidateStop, EpisodeBuffer, candidate_seed, generation_loop, isolated_seed,
)
from local_platform.generation.maniskill_shared.common import ManiSkillTrajectory, RecordingEnv, native_state_arrays
from local_platform.generation.native_maniskill import drawing_planner_type
from local_platform.generation.robotwin_shared.expert import RecordingScene, drive_command, require_unsolved_initial_state


def buffer(max_steps=10, max_bytes=1_000_000):
    return EpisodeBuffer(max_steps, max_bytes, time.monotonic() + 30)


def frame(value=0):
    return {"obs__rgb": np.full((2, 2, 3), value, dtype=np.uint8),
            "obs__joint_position": np.asarray([value], dtype=np.float32),
            "state__object_position": np.asarray([value + 10], dtype=np.float32)}


class FakeEnv:
    def __init__(self, success_at=2):
        self.unwrapped = self
        self.single_action_space = SimpleNamespace(shape=(2,), low=np.array([-1., -1.]), high=np.array([1., 1.]))
        self.control_timestep = .05
        self.success_at, self.steps, self.applied = success_at, 0, []

    def reset(self, seed):
        self.seed = seed
        return frame(), {}

    def step(self, action):
        self.applied.append(action.copy())
        self.steps += 1
        return frame(self.steps), float(self.steps), False, False, {"success": self.steps == self.success_at}


def test_maniskill_records_actual_commands_and_terminal_observation():
    native, data = FakeEnv(), ManiSkillTrajectory(10, 1000000, time.monotonic() + 30)
    wrapped = RecordingEnv(native, data, seed=42, capture=lambda env, obs: obs)
    wrapped.reset(seed=42)
    action = np.array([.2, -.7])
    wrapped.step(action)
    wrapped.step(np.array([.5, .9]))
    assert wrapped.success
    action[:] = 0  # recording must not alias the caller's action buffer
    arrays = data.finish()
    np.testing.assert_array_equal(arrays["command__environment_action"], native.applied)
    np.testing.assert_array_equal(arrays["obs__joint_position"].ravel(), [0, 1, 2])
    np.testing.assert_array_equal(arrays["sim_time_ns"], [0, 50_000_000, 100_000_000])
    assert not arrays["state__native_terminated"].any()
    assert arrays["state__native_success"][1:].tolist() == [False, True]
    assert arrays["rewards"].tolist() == [1., 2.]
    with pytest.raises(CandidateStop, match="episode_already_completed"):
        wrapped.step(np.zeros(2))
    assert native.steps == 2
    with pytest.raises(ValueError, match="second reset"):
        wrapped.reset(seed=42)


def test_ppo_publication_retains_through_last_success_and_records_original_horizon():
    from local_platform.generation.maniskill_shared.ppo_runtime import PpoTrajectory

    trajectory = PpoTrajectory(4, 100000, float("inf"))
    trajectory.reset(frame())
    for step, success in enumerate((True, False, True, False), start=1):
        trajectory.record(np.array([step]), frame(step), float(step), success, step == 4, success, step)
    trajectory.retain_through_last_success()
    assert trajectory.outcome() == {"first_success_step": 1, "last_success_step": 3,
                                    "success_at_end": True, "rollout_steps": 4, "success_at_horizon": False}
    arrays = trajectory.finish()
    assert arrays["sim_time_ns"].tolist() == [0, 1, 2, 3]
    assert arrays["rewards"].tolist() == [1., 2., 3.]
    assert arrays["state__native_success"].tolist() == [False, True, False, True]
    assert arrays["state__native_truncated"].tolist() == [False] * 4
    assert arrays["terminated"].tolist() == [False, False, True]


def test_maniskill_native_signals_survive_success_loss_and_early_time_limit():
    from local_platform.data_assets.dataset import validate_arrays

    trajectory = ManiSkillTrajectory(3, 100000, float("inf"))
    trajectory.reset(frame())
    for step, success in enumerate((True, False, True), start=1):
        trajectory.record(np.zeros(2), frame(step), 0., success, step >= 2, success, step)
    arrays = trajectory.finish()
    validate_arrays(arrays, profile={"benchmark_id": "maniskill"})
    assert trajectory.outcome() == {"first_success_step": 1, "success_at_end": True}
    assert arrays["state__native_success"].tolist() == [False, True, False, True]
    assert arrays["state__native_terminated"].tolist() == [False, True, False, True]
    assert arrays["state__native_truncated"].tolist() == [False, False, True, True]
    assert arrays["terminated"].tolist() == [False, False, True]
    assert not arrays["truncated"].any()


def test_pinned_drawing_constructor_preserves_planner_options_without_gripper_flag():
    class BasePlanner:
        def __init__(self, env, debug=False, vis=True, base_pose=None,
                     print_env_info=True, joint_vel_limits=.9, joint_acc_limits=.9):
            self.options = (env, debug, vis, base_pose, print_env_info, joint_vel_limits, joint_acc_limits)

        def plan(self):
            return self.MOVE_GROUP

    class BrokenStickPlanner(BasePlanner):
        MOVE_GROUP = "panda_hand_tcp"

        def __init__(self, env, debug=False, vis=True, base_pose=None,
                     visualize_target_grasp_pose=True, print_env_info=True,
                     joint_vel_limits=.9, joint_acc_limits=.9):
            super().__init__(env, debug, vis, base_pose, visualize_target_grasp_pose,
                             print_env_info, joint_vel_limits, joint_acc_limits)

    with pytest.raises(TypeError):
        BrokenStickPlanner("env")
    fixed = drawing_planner_type(BrokenStickPlanner)(
        "env", debug=True, vis=False, base_pose="pose", visualize_target_grasp_pose=False,
        print_env_info=False, joint_vel_limits=.3, joint_acc_limits=.7)
    assert fixed.options == ("env", True, False, "pose", False, .3, .7)
    assert fixed.plan() == "panda_hand_tcp"
    with pytest.raises(TypeError):
        BrokenStickPlanner("env")  # The installed class was never patched.


def test_drawing_scene_preserves_every_actor_in_bounded_array_contract():
    actors = {f"dot_{index}": np.full((1, 13), index, np.float32) for index in range(301)}
    states = native_state_arrays({"actors": actors, "articulations": {"panda": np.zeros((1, 27), np.float32)}})
    assert set(states) == {"actors_packed", "articulations_panda"}
    np.testing.assert_array_equal(states["actors_packed"],
                                  np.concatenate([actors[name] for name in sorted(actors)]))
    assert states["actors_packed"].shape == (301, 13)
    # Ordinary manipulation tasks retain their existing field layout.
    regular = native_state_arrays({"actors": {"cube": np.zeros((1, 13), np.float32)}})
    assert set(regular) == {"actors_cube"}
    actors["dot_0"] = np.zeros((2, 13), np.float32)
    with pytest.raises(ValueError, match="one 13-value"):
        native_state_arrays({"actors": actors})


def test_maniskill_step_budget_never_executes_extra_action():
    native, data = FakeEnv(success_at=100), ManiSkillTrajectory(1, 1000000, time.monotonic() + 30)
    wrapped = RecordingEnv(native, data, seed=42, capture=lambda env, obs: obs)
    wrapped.reset(seed=42)
    wrapped.step(np.zeros(2))
    with pytest.raises(CandidateStop, match="step_budget"):
        wrapped.step(np.zeros(2))
    assert native.steps == 1


def test_maniskill_rejects_already_solved_native_reset_before_any_action():
    native, data = FakeEnv(), buffer()
    native.reset = lambda seed: (frame(), {"success": np.asarray([True])})
    wrapped = RecordingEnv(native, data, seed=42, capture=lambda env, obs: obs)
    with pytest.raises(CandidateStop, match="initial_state_success"):
        wrapped.reset(seed=42)
    assert native.steps == 0
    assert data.frames == []


def test_maniskill_rejects_changed_seed_and_illegal_action_before_step():
    native, data = FakeEnv(), buffer()
    wrapped = RecordingEnv(native, data, seed=42, capture=lambda env, obs: obs)
    with pytest.raises(ValueError, match="seed"):
        wrapped.reset(seed=43)
    wrapped.reset(seed=42)
    with pytest.raises(CandidateStop, match="command_out_of_bounds"):
        wrapped.step(np.array([2., 0.]))
    assert native.steps == 0


def test_drive_command_is_target_not_measured_joint_action():
    joint = SimpleNamespace(get_drive_target=lambda: np.array([1.2]),
                            get_drive_velocity_target=lambda: np.array([.3]))
    entity = SimpleNamespace(get_active_joints=lambda: [joint], get_qf=lambda: np.array([.8]),
                             get_qpos=lambda: np.array([-9.]))
    commands = drive_command([entity])
    np.testing.assert_allclose(commands["joint_drive_position"], [1.2])
    np.testing.assert_allclose(commands["joint_drive_velocity"], [.3])
    np.testing.assert_allclose(commands["feedforward_force"], [.8])


def test_robotwin_rejects_already_solved_native_setup():
    require_unsolved_initial_state(SimpleNamespace(check_success=lambda: False))
    with pytest.raises(CandidateStop, match="initial_state_success"):
        require_unsolved_initial_state(SimpleNamespace(check_success=lambda: np.bool_(True)))


def test_robotwin_dense_chunks_keep_all_applied_commands_and_partial_tail():
    class Scene:
        steps = 0
        def step(self):
            self.steps += 1
        def get_timestep(self):
            return .004
    native, data = Scene(), buffer()
    data.reset(frame())
    scene = RecordingScene(native, data, lambda: {"joint_drive_position": np.asarray([native.steps + .5], dtype=np.float32)},
                           lambda: frame(native.steps), stride=3)
    for _ in range(5):
        scene.step()
    scene.flush()
    arrays = data.finish()
    np.testing.assert_allclose(arrays["command__joint_drive_position"][:, :, 0], [[.5, 1.5, 2.5], [3.5, 4.5, 0.]])
    assert arrays["command__valid_substeps"].tolist() == [[True, True, True], [True, True, False]]
    assert arrays["obs__joint_position"].ravel().tolist() == [0, 3, 5]
    assert arrays["sim_time_ns"].tolist() == [0, 12_000_000, 20_000_000]
    assert native.steps == 5


def test_buffer_rejects_schema_drift_nonfinite_and_byte_overflow():
    data = buffer(max_bytes=50)
    data.reset(frame())
    with pytest.raises(CandidateStop, match="byte_budget"):
        data.append({"command__x": np.zeros(10)}, frame(1), 0, False, False, 1)
    data = buffer()
    data.reset(frame())
    with pytest.raises(ValueError, match="nonfinite"):
        data.append({"command__x": np.array([np.nan])}, frame(1), 0, False, False, 1)
    with pytest.raises(ValueError, match="schema"):
        data.append({"command__x": np.zeros(1)}, {"obs__other": np.zeros(1)}, 0, False, False, 1)


def test_seed_isolation_restores_host_rng_and_is_candidate_order_independent():
    random.seed(19)
    np.random.seed(19)
    original = random.getstate(), np.random.get_state()
    with isolated_seed(candidate_seed(11, 2)):
        first = random.random(), np.random.random()
    assert random.getstate() == original[0]
    np.testing.assert_array_equal(np.random.get_state()[1], original[1][1])
    with isolated_seed(candidate_seed(11, 99)):
        random.random()
    with isolated_seed(candidate_seed(11, 2)):
        assert first == (random.random(), np.random.random())
    assert candidate_seed(11, 2) != candidate_seed(11, 1)


def fake_dataset(monkeypatch):
    written = []
    def write_episode(output_dir, candidate_id, arrays, metadata, *, max_bytes):
        path = Path(output_dir) / "episodes" / (candidate_id + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(metadata))
        written.append((candidate_id, arrays, metadata))
        return str(path.relative_to(output_dir))
    monkeypatch.setitem(sys.modules, "local_platform.data_assets.dataset", SimpleNamespace(write_episode=write_episode))
    return written


def spec():
    return {"sha256": "a" * 64, "request": {"target_episodes": 2, "max_candidates": 4,
            "max_wall_seconds": 30, "max_steps": 10, "max_bytes": 100_000, "seed": 10},
            "recipe": {"id": "test", "task_id": "PickCube-v1", "release": "1"}}


def accepted_candidate(index, seed, deadline, max_bytes):
    data = EpisodeBuffer(10, max_bytes, deadline)
    data.reset(frame())
    data.append({"command__x": np.zeros(1)}, frame(1), 1, True, False, 1)
    return data.finish(), {"command_fields": {"x": {"units": "m"}}}, {"native_success": True}, {"seed": seed}


def test_generation_rejection_budget_resume_and_candidate_events(tmp_path, monkeypatch):
    written = fake_dataset(monkeypatch)
    plan = spec()
    plan["resume"] = {"completed_indices": [0], "accepted_episodes": 1}
    invoked, events = [], []
    def run(index, seed, deadline, max_bytes):
        invoked.append(index)
        if index == 1:
            raise CandidateStop("motion_plan_failed")
        return accepted_candidate(index, seed, deadline, max_bytes)
    report = generation_loop(plan, tmp_path, lambda kind, **item: events.append((kind, item)), run)
    assert invoked == [1, 2]
    assert report["stopped_reason"] == "target_reached"
    assert [r["status"] for r in report["candidates"]] == ["rejected", "accepted"]
    assert written[0][0] == "candidate-000002"
    assert written[0][2]["quality"]["accepted"] is True
    assert [event[0] for event in events] == ["progress", "candidate", "progress", "candidate"]


def test_generation_exhaustion_does_not_shrink_target(tmp_path, monkeypatch):
    fake_dataset(monkeypatch)
    plan = spec()
    def rejected(*args):
        raise CandidateStop("native_task_failure")
    report = generation_loop(plan, tmp_path, lambda *a, **kw: None, rejected)
    assert len(report["candidates"]) == 4
    assert report["accepted_episodes"] == 0
    assert report["stopped_reason"] == "candidate_budget"
    assert plan["request"]["target_episodes"] == 2


def test_large_job_budget_does_not_expand_single_episode_memory_limit(tmp_path, monkeypatch):
    fake_dataset(monkeypatch)
    plan = spec()
    plan["request"].update(max_bytes=8 * 1024 ** 3, target_episodes=1)
    budgets = []
    def run(index, seed, deadline, max_bytes):
        budgets.append(max_bytes)
        return accepted_candidate(index, seed, deadline, max_bytes)
    generation_loop(plan, tmp_path, lambda *a, **kw: None, run)
    assert budgets == [512 * 1024 ** 2]
