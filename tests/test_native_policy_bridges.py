"""Native controller laws with fake environments, no weights or simulator imports."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.benchmarks.base import (hold_controller, maniskill_arm_command, simple_arm_command, pose_xyzw,
    semantic_command, observation_envelope, sapien_pose_matrix, gripper_target, osc_input_from_physical)
from local_platform.benchmarks.libero import LiberoAdapter
from local_platform.benchmarks.maniskill import ManiSkillAdapter
from local_platform.benchmarks.simpler import SimplerAdapter
from local_platform.benchmarks.robocasa import RoboCasaAdapter
from local_platform.benchmarks.robotwin import RoboTwinAdapter, measured_gripper_open, execute_with_planning_feedback
from local_platform.integration.processors import quaternion_to_matrix, rotvec_to_quaternion


def command():
    return {"delta_position": np.array([.01, -.02, .03]), "delta_rotation": np.array([.01, -.02, .03]),
            "gripper_direction": -1., "sample_period_s": .05}


def action_for(adapter, direction=-1, values=None):
    return {"schema_version": "robot-action.v1", "sample_period_s": .05, "groups": [
        {"name": "arm", "kind": "ee_delta_pose", "values": [.01, -.02, .03, .01, -.02, .03] if values is None else values,
         "frame": adapter.action_frame, "reference_point": adapter.reference_point, "reference": "measured", "units": "m,rad"},
        {"name": "gripper", "kind": "gripper_direction", "values": [direction], "positive": "close", "units": "direction"}],
        # Deliberately contradictory audit metadata: native adapters must never consume it.
        "source": {"profile": "unrelated-checkpoint", "values": [99.] * 7}}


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


@pytest.mark.parametrize("direction, expected_grip", [(-1, 1.), (0, -.65), (1, -1.)])
def test_maniskill_native_action_layout_holds_fetch_body_and_base(direction, expected_grip):
    obj = ManiSkillAdapter.__new__(ManiSkillAdapter)
    obj.reference_point = "gripper_link"
    obj.steps, obj.frequency = 0, 20.
    obj.arm = controller([-1] * 6, [1] * 6, use_delta=True, normalize_action=True,
        frame="root_translation:root_aligned_body_rotation", pos_lower=-.1, pos_upper=.1, rot_lower=-.1)
    obj.gripper = controller([0], [.04], use_delta=False, normalize_action=True)
    obj.gripper.qpos = np.array([.007, .007])
    body = controller([0], [.4], use_delta=False, normalize_action=True)
    body.qpos = np.array([.3])
    base = controller([-1] * 3, [1] * 3, use_delta=True, normalize_action=True)
    obj.controller = NS(controllers=dict(body=body, base=base, arm=obj.arm, gripper=obj.gripper))
    seen = []
    obj.env = NS(action_space=NS(low=-np.ones(11), high=np.ones(11)), unwrapped=NS(sim_freq=100),
        step=lambda action: (seen.append(action) or {}, np.array([.2]), np.array([False]), np.array([False]), {"success": np.array([False])}))
    step = obj.step(action_for(obj, direction=direction))
    np.testing.assert_allclose(seen[0][:4], [.5, 0, 0, 0])
    assert seen[0][-1] == pytest.approx(expected_grip) and step.physics_steps == 5 and step.simulation_time == .05


@pytest.mark.parametrize("google", [True, False])
@pytest.mark.parametrize("direction", [-1, 0, 1])
def test_simpler_native_arm_units_and_embodiment_gripper_direction(google, direction):
    obj = SimplerAdapter.__new__(SimplerAdapter)
    obj.reference_point = "link_gripper_tcp" if google else "ee_gripper_link"
    obj.arm = NS(config=NS(use_delta=True, frame="ee_align" if google else "ee_align2", normalize_action=False))
    obj.google, obj.steps, obj.frequency = google, 0, 3.
    obj.gripper = controller([.014], [.038], use_delta=google, normalize_action=True)
    obj.gripper.qpos = np.array([.02, .02])
    obj.controller = NS(controllers={"arm": obj.arm, "gripper": obj.gripper},
                        from_action_dict=lambda a: np.concatenate((a["arm"], a["gripper"])))
    obj.env = NS(action_space=NS(shape=(7,), low=-np.ones(7), high=np.ones(7)), unwrapped=NS(sim_freq=513),
        step=lambda action: ({}, 0., False, False, {"success": False}))
    result = obj.step(action_for(obj, direction=direction))
    np.testing.assert_allclose(result.command[:6], [*command()["delta_position"], *command()["delta_rotation"]])
    expected = direction if google else -direction if direction else -.5
    assert result.command[-1] == pytest.approx(expected) and result.simulation_time == pytest.approx(1/3)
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
    result = obj.step(action_for(obj))
    np.testing.assert_allclose(captured["right"], [.2, -.4, .6, .02, -.04, .06], atol=1e-7)
    np.testing.assert_array_equal(captured["base"], [0, 0, 0])
    assert captured["right_gripper"][0] == -1 and captured["base_mode"] == -1
    assert result.physics_steps == 25 and result.simulation_time == .05


@pytest.mark.parametrize("direction, opening", [(-1, 1.), (0, .3), (1, 0.)])
@pytest.mark.parametrize("planning_status", ["Success", "Failure"])
def test_robotwin_ee_targets_hold_inactive_arm_and_record_variable_physics_time(direction, opening, planning_status):
    obj = RoboTwinAdapter.__new__(RoboTwinAdapter)
    obj.reference_point = "native_left_ee_reference"
    obj.active_arm, obj.steps = "left", 0
    obj.obs = {"endpose": {"left_endpose": [1., 2., 3., 1., 0., 0., 0.], "left_gripper": .3,
                           "right_endpose": [4., 5., 6., 1., 0., 0., 0.], "right_gripper": .7}}
    obj.held_pose, obj.held_grip = np.asarray(obj.obs["endpose"]["right_endpose"]), .7
    scene = NS(steps=0, get_timestep=lambda: 1/250)
    robot = robotwin_robot(.3)
    robot.left_plan_path = lambda _: {"status": planning_status}
    captured = []
    def execute(action, action_type):
        assert action_type == "ee"
        captured.append(action.copy())
        robot.left_plan_path(action[:7])
        robot.right_plan_path(action[8:15])
        scene.steps += 43 + len(captured)
        obj.obs["endpose"]["right_endpose"][0] += .1  # drift must not change hold target
    obj.env = NS(scene=scene, robot=robot, take_action=execute, get_obs=lambda: obj.obs,
                 eval_success=False, check_success=lambda: False)
    one = obj.step(action_for(obj, direction=direction))
    two = obj.step(action_for(obj, direction=direction))
    np.testing.assert_allclose(captured[0][:3], [1.01, 1.98, 3.03], atol=1e-6)
    np.testing.assert_allclose(captured[0][8:], [4., 5., 6., 1., 0., 0., 0., .7])
    np.testing.assert_allclose(captured[1][8:], captured[0][8:])
    assert one.physics_steps == 44 and two.physics_steps == 89
    assert two.simulation_time == pytest.approx(89/250)
    assert two.info["physics_steps_this_command"] == 45
    assert captured[0][7] == pytest.approx(opening)
    assert one.info["action_accepted"] is (planning_status == "Success")
    assert one.info["action_rejected"] is (planning_status != "Success")


@pytest.mark.parametrize("rotation, native_hold", [([.01, -.02, .03], False), ([0., 0., 0.], True)])
def test_libero_inverts_native_scale_without_consuming_model_source_metadata(rotation, native_hold):
    obj = LiberoAdapter.__new__(LiberoAdapter)
    obj.steps, obj.time_origin = 0, 1.
    obj.arm = NS(output_min=np.array([-.05] * 3 + [-.5] * 3), output_max=np.array([.05] * 3 + [.5] * 3),
                 input_min=-np.ones(6), input_max=np.ones(6))
    seen = []
    obj.env = NS(env=NS(model_timestep=.002), sim=NS(data=NS(time=1.05)), check_success=lambda: True,
                 step=lambda action: (seen.append(action.copy()) or {}, 1., False, {}))
    action = np.array([.2, -.4, .6, *[value * 2 for value in rotation], -1], np.float32)
    result = obj.step(action_for(obj, values=[.01, -.02, .03, *rotation]))
    np.testing.assert_allclose(seen[0], action, atol=1e-7)
    assert result.success and result.physics_steps == 25
    assert result.info["conversion"]["zero_rotation_keeps_native_goal"] is native_hold


def test_native_osc_roundtrip_preserves_float32_commands_including_tiny_signed_deltas():
    scale = np.array([.05] * 3 + [.5] * 3)
    ctrl = NS(output_min=-scale, output_max=scale, input_min=-np.ones(6), input_max=np.ones(6))
    source = np.random.default_rng(42).uniform(-1, 1, (256, 6)).astype(np.float32)
    source[:2] = [[1e-9, -1e-9, 0, .2, -.2, .06], [1., -1., 1e-30, -1e-30, .999999, -.999999]]
    for row in source:
        np.testing.assert_array_equal(osc_input_from_physical(ctrl, row.astype(np.float64) * scale), row)


def test_sapien_scalar_first_quaternion_is_explicitly_converted():
    pos, quat = pose_xyzw(NS(p=np.array([[1, 2, 3]]), q=np.array([[1, 0, 0, 0]])))
    np.testing.assert_array_equal(pos, [1, 2, 3])
    np.testing.assert_array_equal(quat, [0, 0, 0, 1])


def test_robotwin_gripper_reads_actual_joint_not_cached_command():
    joint = object()
    entity = NS(get_active_joints=lambda: [joint], get_qpos=lambda: np.array([.12]))
    robot = NS(left_entity=entity, left_gripper=[(joint, 2., .1)], left_gripper_scale=[0., .04], left_gripper_val=1.)
    assert measured_gripper_open(robot, "left") == pytest.approx(.25)


def robotwin_robot(opening):
    joint = object()
    entity = NS(get_active_joints=lambda: [joint], get_qpos=lambda: np.array([opening]))
    return NS(left_entity=entity, left_gripper=[(joint, 1., 0.)], left_gripper_scale=[0., 1.],
              left_plan_path=lambda _: {"status": "Success", "position": np.zeros((50, 6))},
              right_plan_path=lambda _: {"status": "Success", "position": np.zeros((50, 6))})


@pytest.mark.parametrize("direction, expected", [(-1, .04), (0, .007), (1, 0.)])
def test_gripper_direction_uses_endpoints_and_zero_holds_actual_position(direction, expected):
    assert float(gripper_target(direction, .007, 0., .04)) == pytest.approx(expected)


@pytest.mark.parametrize("mutation", ["frame", "reference", "reference_point", "units", "duplicate", "unmapped", "fraction"])
def test_native_command_rejects_mismatched_semantics(mutation):
    obj = NS(action_frame="world", reference_point="tcp")
    action = action_for(obj)
    if mutation in {"frame", "reference", "reference_point", "units"}:
        action["groups"][0][mutation] = "wrong"
    elif mutation == "duplicate":
        action["groups"][1] = action["groups"][0]
    elif mutation == "unmapped":
        action["groups"][1]["name"] = "base"
    else:
        action["groups"][1]["values"] = [.2]
    with pytest.raises(ValueError):
        semantic_command(action, frame="world", reference_point="tcp")


def test_maniskill_rotation_saturation_is_reported():
    ctrl = NS(config=NS(use_delta=True, frame="root_translation:root_aligned_body_rotation",
                       normalize_action=True, pos_lower=-.1, pos_upper=.1, rot_lower=-.1))
    cmd = dict(command(), delta_rotation=np.array([.5, 0, 0]))
    diagnostics = {}
    result = maniskill_arm_command(ctrl, cmd, diagnostics)
    assert diagnostics["clipped"]
    np.testing.assert_allclose(result[3:], [-1, 0, 0])
    np.testing.assert_allclose(diagnostics["applied_delta_euler_xyz"], [.1, 0, 0])


def test_native_observation_keeps_measured_frame_and_real_camera_size():
    pose = NS(p=np.array([.3, -.2, .7]), q=np.array([1., 0, 0, 0]))
    pixels = np.arange(24, dtype=np.uint8).reshape(2, 4, 3)
    obs = observation_envelope(images={"hand": {"data": pixels, "role": "front", "orientation": "upright"}},
        position=[1, 2, 3], quaternion=[0, 0, 0, 1], frame="robot_base", reference_point="actual_tcp",
        gripper_open=.2, world_from_robot_base=sapien_pose_matrix(pose), instruction="pick",
        provenance={"benchmark": "native", "robot": "robot", "controlled_arm": "right"})
    np.testing.assert_array_equal(obs["images"]["hand"]["data"], pixels)
    np.testing.assert_allclose(np.array(obs["frames"]["world_from_robot_base"])[:3, 3], pose.p)
    assert obs["state"]["arm"]["frame"] == "robot_base"


@pytest.mark.parametrize("status", ["Success", "Failure"])
def test_robotwin_planner_status_is_observed_without_inferring_from_50_steps(status):
    robot = robotwin_robot(.3)
    result = {"status": status, "position": np.zeros((50, 6)), "reason": "test result"}
    robot.left_plan_path = lambda _: result
    original = robot.left_plan_path
    seen = []
    feedback = execute_with_planning_feedback(robot, lambda: (
        seen.append(robot.left_plan_path(None)), robot.right_plan_path(None)))
    assert seen[0] is result and robot.left_plan_path is original
    assert feedback["left"]["accepted"] is (status == "Success")
    assert feedback["left"]["trajectory_points"] == 50


def test_robotwin_planner_wrapper_restores_methods_when_native_call_raises():
    robot = robotwin_robot(.3)
    original = robot.left_plan_path
    with pytest.raises(RuntimeError, match="native failed"):
        execute_with_planning_feedback(robot, lambda: (_ for _ in ()).throw(RuntimeError("native failed")))
    assert robot.left_plan_path is original
