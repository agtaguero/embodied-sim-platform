"""Validate the floating ANYmalC body controller and its real root-mounted camera."""
from __future__ import annotations

from pathlib import Path

import numpy as np

from ..maniskill_shared.ppo_controllers import controller_class
from ..native import array
from .assets import MODES

JOINTS = [leg + '_' + axis for axis in ('HAA', 'HFE', 'KFE') for leg in ('LF', 'RF', 'LH', 'RH')]
STANDING_QPOS = [.03, -.03, .03, -.03, .4, .4, -.4, -.4, -.8, -.8, .8, .8]
CAMERAS = ('base_camera',)


def validate_native(env, assets, mode):
    if mode not in MODES:
        raise ValueError('Unsupported AnymalC-Reach PPO controller')
    native = env.unwrapped
    agent = native.agent
    if (native.robot_uids != 'anymal_c' or assets['robot_uid'] != 'anymal_c' or agent.uid != 'anymal_c'
            or type(native).__name__ != 'AnymalCReachEnv'
            or type(native).__module__ != 'mani_skill.envs.tasks.quadruped.quadruped_reach'
            or native.control_mode != mode or agent.control_mode != mode
            or native.obs_mode != 'state' or not native.gpu_sim_enabled or native.num_envs != 1
            or native.control_freq != 20 or native.sim_freq != 100):
        raise ValueError('AnymalC-Reach PPO native robot, controller, state or GPU binding differs')
    active_names = [joint.name for joint in agent.robot.get_active_joints()]
    if (agent.robot.name != 'anymal_c' or list(agent.joint_names) != JOINTS
            or len(active_names) != 12 or set(active_names) != set(JOINTS)
            or Path(agent.urdf_path).resolve() != Path(assets['urdf_path'])
            or native.goal.name != 'goal' or native._UNDESIRED_CONTACT_LINK_NAMES != JOINTS[8:]
            or not np.array_equal(array(native.default_qpos), np.asarray(STANDING_QPOS))):
        raise ValueError('AnymalC-Reach PPO native joints, URDF, goal or standing configuration differs')
    if (agent.fix_root_link or not agent.disable_self_collisions
            or np.any(array(agent.robot.fixed_root_link))
            or agent.robot.links[0].name != 'base'
            or np.any(array(agent.robot.links[0].disable_gravity))
            or any(not np.all(array(link.disable_gravity)) for link in agent.robot.links[1:])
            or agent._controller_configs[mode]['balance_passive_force'] is not False):
        raise ValueError('AnymalC-Reach PPO floating root, collision or native gravity configuration differs')
    for space in (native.single_action_space, agent.single_action_space):
        if (space.shape != (12,) or np.dtype(space.dtype) != np.dtype('float32')
                or not np.all(np.asarray(space.low) == -1) or not np.all(np.asarray(space.high) == 1)):
            raise ValueError('AnymalC-Reach PPO declared native action bounds differ')
    controller = agent.controller
    if list(controller.controllers) != ['body'] or dict(controller.action_mapping) != {'body': (0, 12)}:
        raise ValueError('AnymalC-Reach PPO native body action mapping differs')
    body = controller.controllers['body']
    cfg = body.config
    if (type(body) is not controller_class('PDJointPosController') or list(cfg.joint_names) != JOINTS
            or [joint.name for joint in body.joints] != JOINTS
            or array(body.active_joint_indices).tolist() != [active_names.index(name) for name in JOINTS]
            or not cfg.use_delta or cfg.use_target or cfg.interpolate or not cfg.normalize_action
            or cfg.lower != -.225 or cfg.upper != .225 or cfg.drive_mode != 'force'
            or not np.all(np.asarray(cfg.stiffness) == 80) or not np.all(np.asarray(cfg.damping) == 2)
            or not np.all(np.asarray(cfg.force_limit) == 100) or not np.all(np.asarray(cfg.friction) == 0)):
        raise ValueError('AnymalC-Reach PPO official joint delta controller properties differ')
    if set(native._sensor_configs) != set(CAMERAS) or set(native._sensors) != set(CAMERAS):
        raise ValueError('AnymalC-Reach PPO requires the single native base camera')
    cfg = native._sensor_configs['base_camera']
    default = native._default_sensor_configs[0]
    if (cfg.uid != 'base_camera' or cfg.width != 128 or cfg.height != 128
            or not np.isclose(cfg.fov, np.pi / 2) or cfg.near != .01 or cfg.far != 100
            or cfg.intrinsic is not None or cfg.shader_pack != 'minimal' or cfg.entity_uid is not None
            or native._sensors['base_camera'].config is not cfg
            or cfg.mount is not agent.robot.links[0]
            or not np.array_equal(array(cfg.pose.raw_pose), array(default.pose.raw_pose))):
        raise ValueError('AnymalC-Reach PPO root camera mounting, geometry or rendering differs')


def recording_quality(arrays, steps):
    image = arrays['obs__rgb_base_camera']
    if image.dtype != np.uint8 or image.shape != (steps + 1, 128, 128, 3):
        raise ValueError('AnymalC-Reach PPO camera sequence is not complete T+1 RGB')
    quality = {'frames': steps + 1, 'shape': list(image.shape), 'dtype': str(image.dtype),
        'changed_from_initial': bool(np.any(image[1:] != image[0])),
        'initial_nonuniform': bool(np.any(image[0] != image[0, 0, 0])),
        'terminal_nonuniform': bool(np.any(image[-1] != image[-1, 0, 0]))}
    if not all(quality[key] for key in ('changed_from_initial', 'initial_nonuniform', 'terminal_nonuniform')):
        raise ValueError('AnymalC-Reach PPO camera recording is uniform or unchanged')
    return {'base_camera': quality}
