"""Actual CPU manipulation and retargeting gates, without a GPU test dependency."""
import copy

import numpy as np
import pytest

from local_platform.generation.portable import ByteBudgetExceeded, _source_episode, run_episode
from local_platform.generation.portable.task import (HOME, ROBOT_ID, TASK_ID, Kinematics,
    quality, retarget_targets, scene, script_targets, task_identity)


def _native_episode(settings, targets=None, start=None):
    pytest.importorskip("mujoco")
    from local_platform.generation.portable.engines import MujocoEngine
    kin = Kinematics(settings)
    default_start, default_targets = script_targets(settings)
    start = default_start if start is None else start
    targets = default_targets if targets is None else targets
    q = kin.solve(start, HOME, iterations=250)
    engine = MujocoEngine(settings, q, rgb=False)
    states, commands = [engine.state()], []
    for target in targets:
        q = kin.solve(target, q)
        engine.step(q)
        states.append(engine.state())
        commands.append(q.copy())
    measured = {k: np.stack([s[k] for s in states]) for k in states[0]}
    return engine, measured, np.stack(commands)


def test_real_mujoco_robot_pushes_free_cube_by_contact():
    settings = scene(42)
    engine, measured, commands = _native_episode(settings)
    assert quality(measured, settings)["native_success"]
    assert engine.steps == 1440
    assert measured["joint_position_rad"].shape == (121, 7)
    assert not np.array_equal(commands, measured["joint_position_rad"][1:])
    # The cube has an unconstrained physical freejoint; no weld or object
    # position update is used to make the task pass.
    assert engine.model.neq == 0
    assert engine.model.joint("cube_free").type == 0
    assert np.linalg.norm(measured["cube_position_m"][-1] - measured["cube_position_m"][0]) > .09
    engine.close()


def test_object_frame_retarget_rotates_and_translates_cartesian_targets():
    source = {"cube_position_m": [1., 2., 3.], "reference_yaw_rad": 0.}
    target = {"cube_position_m": [-1., 4., 3.], "reference_yaw_rad": np.pi/2}
    waypoints = np.array([[2., 2., 3.], [1., 2., 4.]])
    result = retarget_targets(waypoints, source, target)
    np.testing.assert_allclose(result, [[-1., 5., 3.], [-1., 4., 4.]], atol=1e-10)
    np.testing.assert_array_equal(waypoints, [[2., 2., 3.], [1., 2., 4.]])


def test_augmented_targets_are_reexecuted_in_new_physical_scene():
    source, destination = scene(42), scene(1_000_045)
    initial, targets = script_targets(source)
    first_engine, _, first_commands = _native_episode(source)
    new_targets = retarget_targets(targets, source, destination)
    new_start = retarget_targets(initial[None], source, destination)[0]
    second_engine, states, second_commands = _native_episode(destination, new_targets, new_start)
    assert quality(states, destination)["native_success"]
    assert np.linalg.norm(np.asarray(source["cube_position_m"])-destination["cube_position_m"]) > .001
    assert not np.allclose(first_commands, second_commands, atol=1e-3)
    assert second_engine.steps == len(targets)*12
    first_engine.close(); second_engine.close()


def test_static_cube_near_goal_is_not_success_without_a_push():
    settings = scene(42)
    settings["goal_position_m"] = settings["cube_position_m"][:]
    measured = {"cube_position_m": np.asarray([settings["cube_position_m"]]*2),
                "cube_velocity_m_s": np.zeros((2, 3))}
    assert not quality(measured, settings)["native_success"]


def test_truncated_motion_has_aligned_arrays_and_is_not_accepted():
    pytest.importorskip("mujoco")
    from local_platform.generation.portable.engines import MujocoEngine
    settings = scene(42); kin = Kinematics(settings)
    start, targets = script_targets(settings); q = kin.solve(start, HOME, iterations=250)
    engine = MujocoEngine(settings, q, rgb=False)
    arrays, result = run_episode(engine, kin, targets, q, settings, max_steps=5)
    assert result["accepted"] is False
    assert result["native_success"] is False
    assert arrays["truncated"].tolist() == [False]*4+[True]
    assert arrays["command__joint_position_target_rad"].shape == (5, 7)
    assert arrays["obs__joint_position_rad"].shape == (6, 7)
    np.testing.assert_array_equal(arrays["sim_time_ns"], np.arange(6)*50_000_000)
    engine.close()


def test_memory_budget_stops_before_accumulating_rgb(monkeypatch):
    pytest.importorskip("mujoco")
    from local_platform.generation.portable.engines import MujocoEngine
    settings = scene(42); kin = Kinematics(settings)
    start, targets = script_targets(settings); q = kin.solve(start, HOME, iterations=250)
    engine = MujocoEngine(settings, q, rgb=False)
    monkeypatch.setattr(engine, "image", lambda: np.zeros((120, 160, 3), dtype=np.uint8))
    with pytest.raises(ByteBudgetExceeded, match="observation"):
        run_episode(engine, kin, targets, q, settings, max_bytes=1024)
    assert engine.steps == 0
    engine.close()


@pytest.mark.parametrize("mutation", ["split", "robot", "task", "success", "missing_target"])
def test_incompatible_source_is_rejected_before_simulator_start(monkeypatch, mutation):
    from local_platform.generation import dataset
    metadata = {"sha256": "source-sha", "task_id": TASK_ID, "split": "TRAIN",
                "profile": {"robot_id": ROBOT_ID}, "quality": {"native_success": True},
                "provenance": {"task_spec_sha256": task_identity(), "scene": scene(42)}}
    arrays = {"command__ee_target_world_m": np.ones((2, 3))}
    if mutation == "split": metadata["split"] = "TEST"
    elif mutation == "robot": metadata["profile"]["robot_id"] = "different"
    elif mutation == "task": metadata["provenance"]["task_spec_sha256"] = "different"
    elif mutation == "success": metadata["quality"]["native_success"] = False
    else: arrays.clear()
    monkeypatch.setattr(dataset, "read_episode", lambda *args: (copy.deepcopy(metadata), arrays))
    spec = {"request": {"split": "TRAIN"}, "source": {"directory": "/unused",
        "manifest": {"episodes": [{"path": "episode.json", "sha256": "source-sha"}]}}}
    with pytest.raises(ValueError):
        _source_episode(spec, 0)


def test_mujoco_records_post_step_fk_object_pose_and_rgb_without_advancing_time():
    pytest.importorskip('mujoco')
    from local_platform.generation.portable.engines import MujocoEngine
    settings = scene(42)
    kin = Kinematics(settings)
    start, targets = script_targets(settings)
    q = kin.solve(start, HOME, iterations=250)
    engine = MujocoEngine(settings, q, rgb=False)

    class ReadOnlyRenderer:
        def update_scene(self, data, camera):
            np.testing.assert_allclose(data.site_xpos[engine.model.site('tcp').id],
                                       kin.forward(data.qpos[:7]), atol=1e-12, rtol=0)
            np.testing.assert_allclose(data.xpos[engine.model.body('cube').id], data.qpos[7:10], atol=1e-12, rtol=0)
        def render(self):
            return np.zeros((120, 160, 3), dtype=np.uint8)
        def close(self):
            pass

    engine.renderer = ReadOnlyRenderer()
    try:
        for index in range(31):
            if index:
                q = kin.solve(targets[index - 1], q)
                engine.step(q)
            qpos, qvel = engine.data.qpos.copy(), engine.data.qvel.copy()
            timestamp, steps = float(engine.data.time), engine.steps
            state = engine.state()
            np.testing.assert_allclose(state['tcp_position_m'], kin.forward(qpos[:7]), atol=1e-12, rtol=0)
            np.testing.assert_allclose(state['cube_position_m'], qpos[7:10], atol=1e-12, rtol=0)
            np.testing.assert_allclose(state['cube_quaternion_wxyz'], qpos[10:14], atol=1e-12, rtol=0)
            assert engine.image().shape == (120, 160, 3)
            np.testing.assert_array_equal(engine.data.qpos, qpos)
            np.testing.assert_array_equal(engine.data.qvel, qvel)
            assert engine.data.time == timestamp and engine.steps == steps == index * 12
    finally:
        engine.close()


def test_episode_storage_preserves_actual_submitted_commands_and_measured_precision(monkeypatch):
    """Small command rounding can change contact dynamics during replay."""
    pytest.importorskip('mujoco')
    from local_platform.generation.portable.engines import MujocoEngine
    settings = scene(59)
    kin = Kinematics(settings)
    start, targets = script_targets(settings)
    q = kin.solve(start, HOME, iterations=250)
    engine = MujocoEngine(settings, q, rgb=False)
    measured, submitted = [engine.state()], []
    step = engine.step

    def record_step(actual_command):
        submitted.append(actual_command.copy())
        step(actual_command)
        measured.append(engine.state())

    monkeypatch.setattr(engine, 'step', record_step)
    monkeypatch.setattr(engine, 'image', lambda: np.arange(120*160*3, dtype=np.uint8).reshape(120, 160, 3))
    try:
        arrays, _ = run_episode(engine, kin, targets, q, settings, max_steps=8)
        expected = np.stack(submitted)
        assert expected.dtype == arrays['command__joint_position_target_rad'].dtype
        np.testing.assert_array_equal(arrays['command__joint_position_target_rad'], expected)
        np.testing.assert_array_equal(arrays['command__ee_target_world_m'], targets[:8])
        for name in measured[0]:
            expected = np.stack([state[name] for state in measured])
            key = ('obs__' if name.startswith('joint_') else 'state__')+name
            assert arrays[key].dtype == expected.dtype
            np.testing.assert_array_equal(arrays[key], expected)
    finally:
        engine.close()


@pytest.mark.parametrize('failed_report', [True, False])
def test_same_frame_audit_cannot_pass_failed_report_or_empty_ready_dataset(tmp_path, failed_report):
    import json
    from scripts.validation.audit_mujoco_same_frame import audit
    from local_platform.generation.dataset import DATASET_SCHEMA, digest
    directory = tmp_path / 'datasets' / 'empty'
    directory.mkdir(parents=True)
    manifest = {'schema_version': DATASET_SCHEMA, 'status': 'READY', 'accepted_episodes': 0, 'episodes': []}
    manifest['sha256'] = digest(manifest)
    (directory/'manifest.json').write_text(json.dumps(manifest))
    report = tmp_path/'report.json'
    report.write_text(json.dumps({'status': 'failed' if failed_report else 'passed',
                                  'data_directory': str(tmp_path), 'dataset_id': 'empty'}))
    message = 'successful native validation' if failed_report else 'nonempty READY'
    with pytest.raises(AssertionError, match=message):
        audit(report)
