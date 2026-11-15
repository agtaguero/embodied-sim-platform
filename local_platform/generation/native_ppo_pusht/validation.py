"""Validate the actual seven-joint PandaStick, with no gripper action channel."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..maniskill_shared.ppo_controllers import controller_class
from .assets import MODES

ARM_JOINTS = [f'panda_joint{i}' for i in range(1, 8)]


def validate_native(native, assets, mode):
    if mode not in MODES:
        raise ValueError('Unsupported PushT PPO controller')
    fixed, agent = MODES[mode], native.agent
    if (agent.uid != 'panda_stick' or native.control_mode != mode or native.obs_mode != 'state'
            or not native.gpu_sim_enabled or native.num_envs != 1
            or list(agent.arm_joint_names) != ARM_JOINTS
            or [joint.name for joint in agent.robot.get_active_joints()] != ARM_JOINTS
            or agent.ee_link_name != 'panda_hand_tcp'
            or Path(agent.urdf_path).resolve() != Path(assets['urdf_path'])
            or Path(agent.urdf_path).name != 'panda_stick.urdf'):
        raise ValueError('PushT PPO native PandaStick, state or GPU binding differs')
    dimension = fixed['action_dimension']
    space = native.single_action_space
    if (tuple(space.shape) != (dimension,) or np.dtype(space.dtype) != np.dtype('float32')
            or not np.all(np.asarray(space.low) == -1) or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('PushT PPO native declared action bounds differ')
    controller = agent.controller
    if (list(controller.controllers) != ['arm']
            or dict(controller.action_mapping) != {'arm': (0, dimension)}):
        raise ValueError('PushT PPO requires an arm-only controller action mapping')
    arm = controller.controllers['arm']
    config = arm.config
    if (type(arm) is not controller_class(fixed['controller_class']) or list(config.joint_names) != ARM_JOINTS
            or not config.use_delta or config.use_target or config.interpolate
            or not config.normalize_action or config.drive_mode != 'force'
            or not np.all(np.asarray(config.stiffness) == 1000)
            or not np.all(np.asarray(config.damping) == 100)
            or not np.all(np.asarray(config.force_limit) == 100)
            or not np.all(np.asarray(config.friction) == 0)):
        raise ValueError('PushT PPO official arm controller properties differ')
    if mode == 'pd_joint_delta_pos':
        if (not np.all(np.asarray(config.lower) == -.1)
                or not np.all(np.asarray(config.upper) == .1)):
            raise ValueError('PushT PPO official joint delta scale differs')
    else:
        if (config.frame != fixed['frame'] or config.root_link_name is not None
                or config.ee_link != 'panda_hand_tcp' or config.pos_lower != -.1 or config.pos_upper != .1
                or config.delta_solver_config != {'type': 'levenberg_marquardt', 'alpha': 1.0}
                or Path(config.urdf_path).resolve() != Path(assets['urdf_path'])
                or not arm.kinematics.use_gpu_ik):
            raise ValueError('PushT PPO official EE frame, mapping or GPU IK differs')
        if mode == 'pd_ee_delta_pose' and (config.rot_lower != -.1 or config.rot_upper != .1):
            raise ValueError('PushT PPO official rotation scale differs')
