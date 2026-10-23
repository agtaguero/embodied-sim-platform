"""Native controller laws with fake environments, no weights or simulator imports."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.benchmarks.base import hold_controller, maniskill_arm_command, simple_arm_command, pose_xyzw
from local_platform.benchmarks.libero import LiberoAdapter
from local_platform.benchmarks.maniskill import ManiSkillAdapter
from local_platform.benchmarks.simpler import SimplerAdapter
from local_platform.benchmarks.robocasa import RoboCasaAdapter
from local_platform.benchmarks.robotwin import RoboTwinAdapter, measured_gripper_open
from local_platform.integration.processors import decode_source_action, quaternion_to_matrix, rotvec_to_quaternion


def command():
    return decode_source_action(np.array([.2, -.4, .6, .02, -.04, .06, -1.], np.float32))


def controller(low, high, **config):
    low, high = np.array(low), np.array(high)
    return NS(config=NS(**config), action_space_low=low, action_space_high=high, qpos=(low + high) / 2)


def test_maniskill_inverts_physical_scale_and_actual_native_negative_rotation_scale():
    ctrl = NS(config=NS(use_delta=True, frame="root_translation:root_aligned_body_rotation",
                       normalize_action=True, pos_lower=-.1, pos_upper=.1, rot_lower=-.1))
    target = command()
    action = maniskill_arm_command(ctrl, target)
    np.testing.assert_allclose(action[:3] * .1, target["delta_position"], atol=1e-7)
    x, y, z = action[3:] * ctrl.config.rot_lower
    cx, cy, cz, sx, sy, sz = np.cos(x), np.cos(y), np.cos(z), np.sin(x), np.sin(y), np.sin(z)
    rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    np.testing.assert_allclose(rx @ ry @ rz, quaternion_to_matrix(rotvec_to_quaternion(target["delta_rotation"])), atol=1e-7)
    ctrl.config.frame = "body_translation:body_aligned_body_rotation"
    with pytest.raises(ValueError, match="semantics"):
        maniskill_arm_command(ctrl, target)


def test_holds_use_measured_absolute_joint_position_or_zero_delta():
    ctrl = controller([0, 2], [2, 4], use_delta=False, normalize_action=True)
    ctrl.qpos = np.array([.5, 3.5])
    np.testing.assert_allclose(hold_controller(ctrl), [-.5, .5])
    ctrl = controller([-2, -2], [2, 2], use_delta=True, normalize_action=True)
    np.testing.assert_array_equal(hold_controller(ctrl), [0, 0])


@pytest.mark.parametrize("from_last", [False, True])
def test_widowx_target_accumulator_is_compensated_from_measured_pose(from_last):
    current = NS(p=np.array([1., 2., 3.]), q=np.array([1., 0., 0., 0.]))
    previous_q = rotvec_to_quaternion([0, 0, .2])
    previous = NS(p=np.array([1.2, 2.1, 3.]), q=previous_q[[3, 0, 1, 2]])
    measured_qpos, last_qpos = object(), object()
    ctrl = NS(config=NS(use_delta=True, frame="ee_align2", normalize_action=False,
                       use_target=True, delta_target_from_last_drive_target=from_last),
        qpos=measured_qpos, _last_drive_qpos_targets=last_qpos, _target_pose=previous,
        compute_fk=lambda value: current if value is measured_qpos else previous)
    cmd = command()
    action = simple_arm_command(ctrl, cmd)
    native_rotation = quaternion_to_matrix(rotvec_to_quaternion(action[3:]))
    # Execute the actual upstream ee_align2 transform about current EE origin.
    actual_position = current.p + action[:3] + native_rotation @ (previous.p - current.p)
    actual_rotation = native_rotation @ quaternion_to_matrix(previous_q)
    np.testing.assert_allclose(actual_position, current.p + cmd["delta_position"], atol=2e-7)
    np.testing.assert_allclose(actual_rotation, quaternion_to_matrix(rotvec_to_quaternion(cmd["delta_rotation"])), atol=1e-7)


def test_maniskill_native_action_layout_holds_fetch_body_and_base():
    obj = ManiSkillAdapter.__new__(ManiSkillAdapter)
    obj.steps, obj.frequency = 0, 20.
    obj.arm = controller([-1] * 6, [1] * 6, use_delta=True, normalize_action=True,
        frame="root_translation:root_aligned_body_rotation", pos_lower=-.1, pos_upper=.1, rot_lower=-.1)
    obj.gripper = controller([0], [.04], use_delta=False, normalize_action=True)
    body = controller([0], [.4], use_delta=False, normalize_action=True)
    body.qpos = np.array([.3])
    base = controller([-1] * 3, [1] * 3, use_delta=True, normalize_action=True)
    obj.controller = NS(controllers=dict(body=body, base=base, arm=obj.arm, gripper=obj.gripper))
    seen = []
    obj.env = NS(action_space=NS(low=-np.ones(11), high=np.ones(11)), unwrapped=NS(sim_freq=100),
        step=lambda action: (seen.append(action) or {}, np.array([.2]), np.array([False]), np.array([False]), {"success": np.array([False])}))
    step = obj.step(command(), np.zeros(7, np.float32))
    np.testing.assert_allclose(seen[0][:4], [.5, 0, 0, 0])
    assert seen[0][-1] == 1 and step.physics_steps == 5 and step.simulation_time == .05


@pytest.mark.parametrize("google, expected", [(True, -1), (False, 1)])
def test_simpler_native_arm_units_and_embodiment_gripper_direction(google, expected):
    obj = SimplerAdapter.__new__(SimplerAdapter)
    obj.arm = NS(config=NS(use_delta=True, frame="ee_align" if google else "ee_align2", normalize_action=False))
    obj.google, obj.steps, obj.frequency = google, 0, 3.
    obj.controller = NS(controllers={"arm": obj.arm, "gripper": object()},
                        from_action_dict=lambda a: np.concatenate((a["arm"], a["gripper"])))
    obj.env = NS(action_space=NS(shape=(7,)), unwrapped=NS(sim_freq=513),
        step=lambda action: ({}, 0., False, False, {"success": False}))
    result = obj.step(command(), np.zeros(7))
    np.testing.assert_allclose(result.command[:6], [*command()["delta_position"], *command()["delta_rotation"]])
    assert result.command[-1] == expected and result.simulation_time == pytest.approx(1/3)
    assert result.physics_steps == 171
    obj.arm.config.normalize_action = True
    with pytest.raises(ValueError, match="physical-action"):
        simple_arm_command(obj.arm, command())


def test_robocasa_arm_scaling_and_mobile_actuator_hold():
    obj = RoboCasaAdapter.__new__(RoboCasaAdapter)
    obj.steps, obj.time_origin, obj.arm_key, obj.gripper_key = 0, 0., "right", "right_gripper"
    obj.arm = NS(output_min=np.array([-.05] * 3 + [-.5] * 3), output_max=np.array([.05] * 3 + [.5] * 3),
                 input_min=-np.ones(6), input_max=np.ones(6))
    captured = {}
    def create_action(values):
        captured.update(values)
        return np.concatenate((values["right"], values["right_gripper"], values["base"], values["torso"], [values["base_mode"]]))
    obj.composite = NS(part_controllers={"right": obj.arm, "right_gripper": object(),
        "base": NS(control_dim=3), "torso": NS(control_dim=1, input_type="delta")}, create_action_vector=create_action)
    clock = NS(time=0.)
    def step(action):
        clock.time += .05
        return {}, 0., False, {}
    obj.env = NS(action_spec=(-np.ones(12), np.ones(12)), sim=NS(data=clock), model_timestep=.002,
                 step=step, _check_success=lambda: False)
    result = obj.step(command(), np.zeros(7))
    np.testing.assert_allclose(captured["right"], [.2, -.4, .6, .02, -.04, .06], atol=1e-7)
    np.testing.assert_array_equal(captured["base"], [0, 0, 0])
    assert captured["right_gripper"][0] == -1 and captured["base_mode"] == -1
    assert result.physics_steps == 25 and result.simulation_time == .05


def test_robotwin_ee_targets_hold_inactive_arm_and_record_variable_physics_time():
    obj = RoboTwinAdapter.__new__(RoboTwinAdapter)
    obj.active_arm, obj.steps = "left", 0
    obj.obs = {"endpose": {"left_endpose": [1., 2., 3., 1., 0., 0., 0.], "left_gripper": .3,
                           "right_endpose": [4., 5., 6., 1., 0., 0., 0.], "right_gripper": .7}}
    obj.held_pose, obj.held_grip = np.asarray(obj.obs["endpose"]["right_endpose"]), .7
    scene = NS(steps=0, get_timestep=lambda: 1/250)
    captured = []
    def execute(action, action_type):
        assert action_type == "ee"
        captured.append(action.copy())
        scene.steps += 43 + len(captured)
        obj.obs["endpose"]["right_endpose"][0] += .1  # drift must not change hold target
    obj.env = NS(scene=scene, take_action=execute, get_obs=lambda: obj.obs,
                 eval_success=False, check_success=lambda: False)
    one = obj.step(command(), np.zeros(7))
    two = obj.step(command(), np.zeros(7))
    np.testing.assert_allclose(captured[0][:3], [1.01, 1.98, 3.03], atol=1e-6)
    np.testing.assert_allclose(captured[0][8:], [4., 5., 6., 1., 0., 0., 0., .7])
    np.testing.assert_allclose(captured[1][8:], captured[0][8:])
    assert one.physics_steps == 44 and two.physics_steps == 89
    assert two.simulation_time == pytest.approx(89/250)
    assert two.info["physics_steps_this_command"] == 45


def test_libero_preserves_original_normalized_source_command():
    obj = LiberoAdapter.__new__(LiberoAdapter)
    obj.steps, obj.time_origin = 0, 1.
    seen = []
    obj.env = NS(env=NS(model_timestep=.002), sim=NS(data=NS(time=1.05)), check_success=lambda: True,
                 step=lambda action: (seen.append(action.copy()) or {}, 1., False, {}))
    action = np.array([.2, -.4, .6, .02, -.04, .06, -1], np.float32)
    result = obj.step(decode_source_action(action), action)
    np.testing.assert_array_equal(seen[0], action)
    assert result.success and result.physics_steps == 25


def test_sapien_scalar_first_quaternion_is_explicitly_converted():
    pos, quat = pose_xyzw(NS(p=np.array([[1, 2, 3]]), q=np.array([[1, 0, 0, 0]])))
    np.testing.assert_array_equal(pos, [1, 2, 3])
    np.testing.assert_array_equal(quat, [0, 0, 0, 1])


def test_robotwin_gripper_reads_actual_joint_not_cached_command():
    joint = object()
    entity = NS(get_active_joints=lambda: [joint], get_qpos=lambda: np.array([.12]))
    robot = NS(left_entity=entity, left_gripper=[(joint, 2., .1)], left_gripper_scale=[0., .04], left_gripper_val=1.)
    assert measured_gripper_open(robot, "left") == pytest.approx(.25)
