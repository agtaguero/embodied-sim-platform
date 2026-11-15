"""Verify both native arms, original flatten wrapper and all three real cameras."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..maniskill_shared.ppo_controllers import controller_class
from ..native import array
from .assets import MODES

ARM_JOINTS = [f'panda_joint{i}' for i in range(1, 8)]
FINGER_JOINTS = ['panda_finger_joint1', 'panda_finger_joint2']
ROBOT_UIDS = ('panda_wristcam', 'panda_wristcam')
AGENT_KEYS = ('panda_wristcam-0', 'panda_wristcam-1')
CAMERAS = ('base_camera', *(key + '-hand_camera' for key in AGENT_KEYS))


def normalized_box(space, dimension):
    if (getattr(space, 'shape', None) != (dimension,)
            or np.dtype(space.dtype) != np.dtype('float32')
            or not np.all(np.asarray(space.low) == -1)
            or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('TwoRobotStackCube PPO native declared action bounds differ')


def validate_native(env, assets, mode):
    if mode not in MODES:
        raise ValueError('Unsupported TwoRobotStackCube PPO controller')
    native = env.unwrapped
    agent = native.agent
    half_size = array(native.cube_half_size)
    if (native.goal_radius != .06 or native.robot_init_qpos_noise != .02
            or half_size.dtype != np.float32 or half_size.shape != (3,)
            or not np.array_equal(half_size, np.full(3, .02, dtype=np.float32))
            or any(getattr(native, name).name != name for name in ('cubeA', 'cubeB', 'goal_region'))):
        raise ValueError('TwoRobotStackCube PPO native cubes, goal radius or initialization noise differs')
    modes = {key: mode for key in AGENT_KEYS}
    if (tuple(native.robot_uids) != ROBOT_UIDS or assets['robot_uids'] != list(ROBOT_UIDS)
            or native.control_mode != modes or agent.control_mode != modes
            or native.obs_mode != 'state' or not native.gpu_sim_enabled or native.num_envs != 1
            or native.control_freq != 20 or native.sim_freq != 100
            or len(agent.agents) != 2 or list(agent.agents_dict) != list(AGENT_KEYS)
            or native.left_agent is not agent.agents[0] or native.right_agent is not agent.agents[1]):
        raise ValueError('TwoRobotStackCube PPO native dual robot, controller, state or GPU binding differs')
    if (type(env).__name__ != 'FlattenActionSpaceWrapper'
            or type(env).__module__ != 'mani_skill.utils.wrappers.flatten'
            or list(native.single_action_space.keys()) != list(AGENT_KEYS)
            or list(env._orig_single_action_space.keys()) != list(AGENT_KEYS)):
        raise ValueError('TwoRobotStackCube PPO requires the original ordered action flatten wrapper')
    normalized_box(env.single_action_space, 16)
    for index, key in enumerate(AGENT_KEYS):
        arm_agent = agent.agents[index]
        if (agent.agents_dict[key] is not arm_agent or arm_agent.uid != ROBOT_UIDS[index]
                or arm_agent.control_mode != mode or arm_agent.robot.name != f'panda_wristcam-agent-{index}'
                or list(arm_agent.arm_joint_names) != ARM_JOINTS
                or [joint.name for joint in arm_agent.robot.get_active_joints()] != ARM_JOINTS + FINGER_JOINTS
                or arm_agent.ee_link_name != 'panda_hand_tcp'
                or Path(arm_agent.urdf_path).name != 'panda_v3.urdf'
                or Path(arm_agent.urdf_path).resolve() != Path(assets['urdf_path'])):
            raise ValueError('TwoRobotStackCube PPO native arm order, joints or PandaWristCam URDF differs')
        normalized_box(native.single_action_space[key], 8)
        normalized_box(env._orig_single_action_space[key], 8)
        normalized_box(arm_agent.single_action_space, 8)
        controller = arm_agent.controller
        if (list(controller.controllers) != ['arm', 'gripper'] or dict(controller.action_mapping)
                != {'arm': (0, 7), 'gripper': (7, 8)}):
            raise ValueError('TwoRobotStackCube PPO native per-arm action mapping differs')
        arm, gripper = controller.controllers['arm'], controller.controllers['gripper']
        for part in (arm, gripper):
            cfg = part.config
            if (cfg.use_target or cfg.interpolate or not cfg.normalize_action or cfg.drive_mode != 'force'
                    or not np.all(np.asarray(cfg.stiffness) == 1000)
                    or not np.all(np.asarray(cfg.damping) == 100)
                    or not np.all(np.asarray(cfg.force_limit) == 100)
                    or not np.all(np.asarray(cfg.friction) == 0)):
                raise ValueError('TwoRobotStackCube PPO official controller properties differ')
        cfg = arm.config
        if (type(arm) is not controller_class('PDJointPosController') or list(cfg.joint_names) != ARM_JOINTS
                or not cfg.use_delta or cfg.lower != -.1 or cfg.upper != .1):
            raise ValueError('TwoRobotStackCube PPO official arm delta mapping differs')
        cfg = gripper.config
        if (type(gripper) is not controller_class('PDJointPosMimicController') or list(cfg.joint_names) != FINGER_JOINTS
                or cfg.use_delta or cfg.lower != -.01 or cfg.upper != .04
                or cfg.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
                or array(gripper.control_joint_indices).tolist() != [0]):
            raise ValueError('TwoRobotStackCube PPO official absolute mimic gripper mapping differs')
    if (set(native._sensor_configs) != set(CAMERAS) or set(native._sensors) != set(CAMERAS)
            or agent._sensor_config_agent_map != {CAMERAS[1]: 0, CAMERAS[2]: 1}):
        raise ValueError('TwoRobotStackCube PPO requires all three native cameras')
    defaults = {value.uid: value for value in native._default_sensor_configs}
    for index, name in enumerate(CAMERAS):
        cfg = native._sensor_configs[name]
        if (cfg.uid != name or cfg.width != 128 or cfg.height != 128
                or not np.isclose(cfg.fov, np.pi / 2) or cfg.near != .01 or cfg.far != 100
                or cfg.intrinsic is not None or cfg.shader_pack != 'minimal'
                or native._sensors[name].config is not cfg):
            raise ValueError('TwoRobotStackCube PPO native camera geometry or rendering differs')
        if index:
            if (cfg.mount is not agent.agents[index - 1].robot.links_map['camera_link']
                    or not np.array_equal(array(cfg.pose.raw_pose).reshape(7), [0, 0, 0, 1, 0, 0, 0])):
                raise ValueError('TwoRobotStackCube PPO wrist camera mounting differs')
        elif (cfg.mount is not None or cfg.entity_uid is not None
                or not np.array_equal(array(cfg.pose.raw_pose), array(defaults[name].pose.raw_pose))):
            raise ValueError('TwoRobotStackCube PPO native base camera pose differs')


def recording_quality(arrays, steps):
    result = {}
    for name in CAMERAS:
        image = arrays['obs__rgb_' + name]
        if image.dtype != np.uint8 or image.shape != (steps + 1, 128, 128, 3):
            raise ValueError('TwoRobotStackCube PPO camera sequence is not complete T+1 RGB')
        result[name] = {'frames': steps + 1, 'shape': list(image.shape), 'dtype': str(image.dtype),
            'changed_from_initial': bool(np.any(image[1:] != image[0])),
            'initial_nonuniform': bool(np.any(image[0] != image[0, 0, 0])),
            'terminal_nonuniform': bool(np.any(image[-1] != image[-1, 0, 0]))}
        if not all(result[name][key] for key in ('changed_from_initial', 'initial_nonuniform', 'terminal_nonuniform')):
            raise ValueError('TwoRobotStackCube PPO camera recording is uniform or unchanged: ' + name)
    return result
