"""Shared manual capture/resource physics checks, without RGB or GPU rendering."""
import numpy as np
import pytest

from local_platform.generation.portable.task import HOME, Kinematics, quality, scene, script_targets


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


def test_static_cube_near_goal_is_not_success_without_a_push():
    settings = scene(42)
    settings["goal_position_m"] = settings["cube_position_m"][:]
    measured = {"cube_position_m": np.asarray([settings["cube_position_m"]]*2),
                "cube_velocity_m_s": np.zeros((2, 3))}
    assert not quality(measured, settings)["native_success"]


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
