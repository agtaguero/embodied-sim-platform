"""Exact native controller contracts shared by every reviewed ManiSkill replay."""
from pathlib import Path

import numpy as np

from ..native import array

ARM = [f'panda_joint{i}' for i in range(1, 8)]
FINGERS = ['panda_finger_joint1', 'panda_finger_joint2']


def native_controller_types(mode):
    from mani_skill.agents.controllers.pd_joint_pos import (
        PDJointPosController, PDJointPosControllerConfig,
        PDJointPosMimicController, PDJointPosMimicControllerConfig,
    )
    if mode == 'pd_joint_delta_pos':
        arm, config = PDJointPosController, PDJointPosControllerConfig
    elif mode in {'pd_ee_delta_pos', 'pd_ee_delta_pose'}:
        from mani_skill.agents.controllers.pd_ee_pose import (
            PDEEPosController, PDEEPosControllerConfig, PDEEPoseController, PDEEPoseControllerConfig,
        )
        arm, config = ((PDEEPosController, PDEEPosControllerConfig) if mode == 'pd_ee_delta_pos'
                       else (PDEEPoseController, PDEEPoseControllerConfig))
    else:
        raise ValueError('Unsupported reviewed replay controller mode')
    return arm, config, PDJointPosMimicController, PDJointPosMimicControllerConfig


def _drive(config):
    return (config.drive_mode == 'force' and config.normalize_action and not config.use_target
            and not config.interpolate and np.all(np.asarray(config.stiffness) == 1000)
            and np.all(np.asarray(config.damping) == 100) and np.all(np.asarray(config.force_limit) == 100)
            and np.all(np.asarray(config.friction) == 0))


def validate_native(native, assets, binding, controller_types):
    mode, robot = binding['control_mode'], binding['robot_id']
    label = binding['runtime']['label']
    if any(getattr(native, key) != expected for key, expected in binding['runtime']['native_task_constants'].items()):
        raise ValueError(f'{label} native task geometry differs')
    arm_type, arm_config_type, gripper_type, gripper_config_type = controller_types
    fingers = FINGERS if robot == 'panda' else []
    arm_width = {'pd_joint_delta_pos': 7, 'pd_ee_delta_pos': 3, 'pd_ee_delta_pose': 6}[mode]
    dimension = arm_width + bool(fingers)
    urdf = Path(assets['robot']['urdf_paths'][robot] if binding['assets']['robot_identity'] == 'source_registry'
                else assets['robot']['urdf_path'])
    agent = native.agent
    if (agent.uid != robot or native.control_mode != mode or agent.control_mode != mode
            or native.obs_mode != 'rgb' or not native.gpu_sim_enabled or native.num_envs != 1
            or list(agent.arm_joint_names) != ARM or agent.ee_link_name != 'panda_hand_tcp'
            or [joint.name for joint in agent.robot.get_active_joints()] != ARM + fingers
            or Path(agent.urdf_path).resolve() != urdf
            or urdf.name != ('panda_v2.urdf' if fingers else 'panda_stick.urdf')
            or float(native.control_freq) != 20 or float(native.sim_freq) != 100):
        raise ValueError(f'{label} replay native embodiment/controller/GPU/frequency differs')
    space = native.single_action_space
    if (tuple(space.shape) != (dimension,) or np.dtype(space.dtype) != np.dtype('float32')
            or not np.all(np.asarray(space.low) == -1) or not np.all(np.asarray(space.high) == 1)):
        raise ValueError(f'{label} replay native action space differs')
    control = agent.controller
    mapping = {'arm': (0, arm_width)}
    if fingers:
        mapping['gripper'] = (arm_width, dimension)
    if list(control.controllers) != list(mapping) or dict(control.action_mapping) != mapping:
        raise ValueError(f'{label} replay native command order differs')
    arm = control.controllers['arm']
    config = arm.config
    if (type(arm) is not arm_type or type(config) is not arm_config_type or list(config.joint_names) != ARM
            or not config.use_delta or not _drive(config)):
        raise ValueError(f'{label} replay native arm controller contract differs')
    if mode == 'pd_joint_delta_pos':
        if not np.all(np.asarray(config.lower) == -.1) or not np.all(np.asarray(config.upper) == .1):
            raise ValueError(f'{label} replay measured-qpos joint delta mapping differs')
    else:
        frame = 'root_translation' if mode == 'pd_ee_delta_pos' else 'root_translation:root_aligned_body_rotation'
        if (config.frame != frame or config.root_link_name is not None or config.ee_link != 'panda_hand_tcp'
                or config.pos_lower != -.1 or config.pos_upper != .1
                or config.delta_solver_config != {'type': 'levenberg_marquardt', 'alpha': 1.0}
                or Path(config.urdf_path).resolve() != urdf or not arm.kinematics.use_gpu_ik
                or mode == 'pd_ee_delta_pose' and (config.rot_lower != -.1 or config.rot_upper != .1)):
            raise ValueError(f'{label} replay official EE frame/rotation/GPU IK differs')
    if fingers:
        gripper = control.controllers['gripper']
        config = gripper.config
        if (type(gripper) is not gripper_type or type(config) is not gripper_config_type
                or list(config.joint_names) != fingers or config.use_delta or not _drive(config)
                or config.lower != -.01 or config.upper != .04
                or config.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
                or array(gripper.control_joint_indices).tolist() != [0]):
            raise ValueError(f'{label} replay native absolute mimic gripper differs')
