"""Panda controller descriptions and validation without task/provider parameters."""
from pathlib import Path

import numpy as np

from ..native import array
from .ppo_controllers import controller_class

ARM_JOINTS = [f'panda_joint{i}' for i in range(1, 8)]
FINGER_JOINTS = ['panda_finger_joint1', 'panda_finger_joint2']
EE_CONTROLLERS = {
    'pd_ee_delta_pos': {'action_dimension': 4, 'controller_class': 'PDEEPosController', 'frame': 'root_translation'},
    'pd_ee_delta_pose': {'action_dimension': 7, 'controller_class': 'PDEEPoseController', 'frame': 'root_translation:root_aligned_body_rotation'},
}


def validate_joint(native, assets):
    agent = native.agent
    if (agent.uid != 'panda' or native.control_mode != 'pd_joint_delta_pos'
            or native.obs_mode != 'state' or not native.gpu_sim_enabled
            or native.num_envs != 1 or list(agent.arm_joint_names) != ARM_JOINTS
            or [j.name for j in agent.robot.get_active_joints()] != ARM_JOINTS + FINGER_JOINTS
            or Path(agent.urdf_path).resolve() != Path(assets['urdf_path'])):
        raise ValueError('PPO native state, robot or GPU environment differs')
    space = native.single_action_space
    if (tuple(space.shape) != (8,) or not np.all(np.asarray(space.low) == -1)
            or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('PPO native normalized action space differs')
    control = agent.controller
    if (list(control.controllers) != ['arm', 'gripper']
            or dict(control.action_mapping) != {'arm': (0, 7), 'gripper': (7, 8)}):
        raise ValueError('PPO controller component order differs')
    if type(control.controllers['arm']) is not controller_class('PDJointPosController'):
        raise ValueError('PPO native arm controller class differs')
    for key, joints, bounds, delta in [('arm', ARM_JOINTS, (-.1, .1), True),
                                       ('gripper', FINGER_JOINTS, (-.01, .04), False)]:
        config = control.controllers[key].config
        if (list(config.joint_names) != joints or not config.normalize_action
                or config.use_delta != delta or config.use_target or config.interpolate
                or config.drive_mode != 'force'
                or not np.all(np.asarray(config.lower) == bounds[0])
                or not np.all(np.asarray(config.upper) == bounds[1])):
            raise ValueError('PPO native delta-arm/absolute-gripper mapping differs')
    gripper = control.controllers['gripper']
    if (type(gripper) is not controller_class('PDJointPosMimicController')
            or gripper.config.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
            or array(gripper.control_joint_indices).tolist() != [0]):
        raise ValueError('PPO native Panda gripper mimic differs')


def validate_ee(native, assets, mode):
    fixed, agent = EE_CONTROLLERS[mode], native.agent
    if (agent.uid != 'panda' or native.control_mode != mode or native.obs_mode != 'state'
            or not native.gpu_sim_enabled or native.num_envs != 1
            or list(agent.arm_joint_names) != ARM_JOINTS
            or [joint.name for joint in agent.robot.get_active_joints()] != ARM_JOINTS + FINGER_JOINTS
            or Path(agent.urdf_path).resolve() != Path(assets['urdf_path'])):
        raise ValueError('EE PPO native robot, state or GPU binding differs')
    dimension = fixed['action_dimension']
    space = native.single_action_space
    if (tuple(space.shape) != (dimension,) or not np.all(np.asarray(space.low) == -1)
            or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('EE PPO native declared action bounds differ')
    controller = agent.controller
    if (list(controller.controllers) != ['arm', 'gripper'] or dict(controller.action_mapping)
            != {'arm': (0, dimension - 1), 'gripper': (dimension - 1, dimension)}):
        raise ValueError('EE PPO native controller action order differs')
    arm, gripper = controller.controllers['arm'], controller.controllers['gripper']
    config = arm.config
    if (type(arm) is not controller_class(fixed['controller_class']) or list(config.joint_names) != ARM_JOINTS
            or config.frame != fixed['frame'] or not config.use_delta or config.use_target
            or config.interpolate or not config.normalize_action or config.root_link_name is not None
            or config.ee_link != 'panda_hand_tcp' or config.drive_mode != 'force'
            or config.pos_lower != -.1 or config.pos_upper != .1
            or config.delta_solver_config != {'type': 'levenberg_marquardt', 'alpha': 1.0}
            or Path(config.urdf_path).resolve() != Path(assets['urdf_path'])
            or not arm.kinematics.use_gpu_ik):
        raise ValueError('EE PPO official EE frame, mapping or GPU IK differs')
    if mode == 'pd_ee_delta_pose' and (config.rot_lower != -.1 or config.rot_upper != .1):
        raise ValueError('EE PPO official rotation scale differs')
    config = gripper.config
    if (type(gripper) is not controller_class('PDJointPosMimicController')
            or list(config.joint_names) != FINGER_JOINTS or not config.normalize_action
            or config.use_delta or config.use_target or config.interpolate
            or config.lower != -.01 or config.upper != .04
            or config.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
            or array(gripper.control_joint_indices).tolist() != [0]):
        raise ValueError('EE PPO absolute mimic gripper mapping differs')


def joint_profile(native, parameters):
    offset, fields = 0, []
    for field, width in parameters['state_fields']:
        fields.append({'field': field, 'offset_start': offset, 'offset_stop_exclusive': offset + width})
        offset += width
    return dict(benchmark_id='maniskill', backend_id='sapien', robot_id='panda',
        control_mode='pd_joint_delta_pos', control_frequency_hz=float(native.control_freq),
        physics_frequency_hz=float(native.sim_freq), observation_mode='state+recorded_rgb+proprioception',
        camera_resolution=[128, 128],
        observation_fields={'policy_state': {'dimension': parameters['state_dimension'], 'dtype': 'float32', 'fields_in_order': fields,
            'ordering': 'native get_obs state flatten insertion order; no sorting or normalization',
            'poses': 'world xyz metres plus quaternion wxyz; position differences in world frame',
            'policy_input': True},
            'rgb_*': {'layout': 'HWC', 'channels': 'RGB', 'dtype': 'uint8', 'range': [0, 255], 'policy_input': False},
            'qpos': {'joint_order': ARM_JOINTS + FINGER_JOINTS, 'units': ['rad'] * 7 + ['m'] * 2, 'policy_input': False},
            'qvel': {'joint_order': ARM_JOINTS + FINGER_JOINTS, 'units': ['rad/s'] * 7 + ['m/s'] * 2, 'policy_input': False}},
        command_fields={'environment_action': {'joint_order': ARM_JOINTS + ['gripper_mimic_normalized'],
            'units': ['normalized_-1_1'] * 8, 'normalize_action': True,
            'arm_mapping': 'measured qpos + 0.1 * normalized command radians; use_target=False',
            'gripper_mapping': 'absolute finger target = 0.015 + 0.025 * normalized command metres; finger2 mimics finger1',
            'policy_output': 'deterministic official actor_mean; finite checked then clipped [-1,1] as native controller does',
            'applied_at': 'one native env.step per transition'}},
        state_fields_scope=f"privileged native get_state_dict; policy uses only native {parameters['state_dimension']}D state",
        state_fields_layout={'actors_*': 'world xyz(m), quaternion(wxyz), linear velocity(m/s), angular velocity(rad/s)',
            'articulations_*': 'world root pose/velocity, qpos and qvel in observation joint order'},
        end_condition=f"first native success with complete terminal frame; otherwise native horizon {parameters['horizon']} or request budget",
        official_evaluation_difference=f"platform stops at first native success; official script evaluates {parameters['horizon']} steps with ignore_terminations",
        official_demonstration_commit=next(iter(parameters['modes'].values()))['official_demonstration_commit'],
        compatibility_scope='new rollout under fixed ManiSkill 3.0.1, not replication of historical 1024-environment evaluation')


def ee_profile(native, assets, mode, parameters):
    result = joint_profile(native, parameters)
    result['control_mode'] = mode
    result['official_demonstration_commit'] = parameters['modes'][mode]['official_demonstration_commit']
    order = ['delta_tcp_x', 'delta_tcp_y', 'delta_tcp_z']
    if mode == 'pd_ee_delta_pose':
        order += ['delta_rotation_x', 'delta_rotation_y', 'delta_rotation_z']
    result['command_fields'] = {'environment_action': {
        'order': order + ['gripper_mimic'], 'dtype': 'float32',
        'units': ['raw_normalized_policy_input'] * EE_CONTROLLERS[mode]['action_dimension'],
        'mode': 'raw official actor_mean submitted unchanged to native env.step',
        'declared_native_box': [-1, 1], 'raw_actor_output_may_exceed_declared_box': True,
        'recording_clipping': False, 'native_normalize_action': True,
        'frame': EE_CONTROLLERS[mode]['frame'],
        'translation_mapping': 'native componentwise clip to [-1,1], then scale by 0.1 metres',
        'rotation_mapping': ('native projects original vector r/max(1,L2norm(r)), then multiplies rot_lower=-0.1; no pre-projection'
                             if mode == 'pd_ee_delta_pose' else 'three zero rotation deltas appended by native controller'),
        'gripper_mapping': 'native absolute finger target = 0.015 + 0.025*clip(g,-1,1) metres; finger2 mimics finger1',
        'ik': 'official GPU Jacobian Levenberg-Marquardt delta solve, alpha1, damping0.0001, use_target=False',
        'applied_at': 'one native env.step per transition; recorded values are the exact requested raw action'}}
    result['ik_dependency_versions'] = {name: value['version'] for name, value in assets['ik_dependencies'].items()}
    return result


def panda_profile(native, assets, mode, parameters):
    return (joint_profile(native, parameters) if mode == 'pd_joint_delta_pos'
            else ee_profile(native, assets, mode, parameters))
