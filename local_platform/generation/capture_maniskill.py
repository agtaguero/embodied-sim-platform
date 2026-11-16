"""Single-reset Panda capture using native pd_ee_delta_pos control."""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import os
import numpy as np

from .capture_assets import verify_panda_assets
from .capture_native import NativeCaptureSession
from .native import array, scalar
from .maniskill_shared.common import observation_frame, _runtime_paths


def world_velocity_action(velocity, root_rotation, dt, gripper):
    """Native normalized delta: world m/s -> root translation m -> [-1,1]."""
    rotation = np.asarray(root_rotation, float)
    if rotation.shape != (3, 3) or not np.allclose(rotation.T @ rotation, np.eye(3), atol=1e-5):
        raise ValueError('Invalid native root rotation')
    action = np.r_[rotation.T @ np.asarray(velocity) * dt / .1, gripper].astype(np.float32)
    if not np.isfinite(action).all() or np.any(np.abs(action) > 1):
        raise ValueError('Native capture action exceeds normalized controller bounds')
    return action


class ManiSkillCapture(NativeCaptureSession):
    success_definition = 'current native evaluate()[success], not a latched historical success'

    def __init__(self, spec):
        super().__init__(spec)
        self.env = None
        self.download = None
        recipe = spec['recipe']
        if recipe['task_id'] not in {'PushCube-v1', 'PickCube-v1'} or recipe['robot_id'] != 'panda' or recipe['control_mode'] != 'pd_ee_delta_pos':
            raise ValueError('Unregistered ManiSkill capture binding')
        assets = verify_panda_assets(spec['execution'])
        asset_root, cache_root = _runtime_paths(spec['execution'])
        os.environ['MS_ASSET_DIR'] = str(asset_root)
        os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
        try:
            import gymnasium as gym
            import mani_skill.envs  # noqa: F401
            import torch
            from mani_skill.utils import download_asset
            from mani_skill.utils.registration import REGISTERED_ENVS
            from local_platform.runners.maniskill import task_metadata, missing_assets, _verify_native_task
            torch.set_num_threads(assigned_cpu_threads())
            task = task_metadata(recipe['task_id'])
            _verify_native_task(task, REGISTERED_ENVS[recipe['task_id']])
            if missing_assets(task, asset_root, 'panda'):
                raise ValueError('Missing native capture assets')
            self.download, self.previous_prompt = download_asset, download_asset.prompt_yes_no
            def reject_download(message):
                raise RuntimeError('Missing installed capture asset: ' + str(message))
            download_asset.prompt_yes_no = reject_download
            self.env = gym.make(recipe['task_id'], num_envs=1, obs_mode='rgb', control_mode='pd_ee_delta_pos',
                                robot_uids='panda', reward_mode=task['default_reward_mode'], sim_backend='physx_cpu',
                                render_backend='gpu', render_mode=None,
                                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'},
                                max_episode_steps=spec['request']['max_steps'])
            obs, info = self.env.reset(seed=spec['request']['seed'])
            self.native = self.env.unwrapped
            from pathlib import Path
            if str(Path(self.native.agent.urdf_path).resolve()) != assets['urdf']:
                raise ValueError('Native Panda loaded a different URDF')
            controller = self.native.agent.controller.controllers
            self.arm = controller['arm']
            conf, grip = self.arm.config, controller['gripper'].config
            if (conf.frame != 'root_translation' or not conf.use_delta or conf.use_target or not conf.normalize_action
                    or not np.allclose(conf.pos_lower, -.1) or not np.allclose(conf.pos_upper, .1)
                    or not grip.normalize_action or not np.allclose(grip.lower, -.01) or not np.allclose(grip.upper, .04)):
                raise ValueError('Native Panda controller differs from registered capture semantics')
            space = self.native.single_action_space
            if space.shape != (4,) or not np.allclose(space.low, -1) or not np.allclose(space.high, 1):
                raise ValueError('Native capture action space changed')
            self.dt = float(self.native.control_timestep)
            self.physics_dt = float(self.native.sim_timestep)
            self.substeps = round(self.dt / self.physics_dt)
            if self.substeps < 1 or abs(self.substeps * self.physics_dt - self.dt) > 1e-8:
                raise ValueError('Native control/physics timing mismatch')
            self.obj = self.native.obj if recipe['task_id'] == 'PushCube-v1' else self.native.cube
            self.goal = self.native.goal_region if recipe['task_id'] == 'PushCube-v1' else self.native.goal_site
            if self.native_success():
                raise ValueError('Capture cannot begin from an already successful scene')
            self.buffer.reset(self.capture(obs))
            self.profile = {'benchmark_id': 'maniskill', 'backend_id': 'sapien', 'robot_id': 'panda',
                            'control_mode': 'pd_ee_delta_pos', 'control_frequency_hz': 1 / self.dt,
                            'physics_frequency_hz': 1 / self.physics_dt, 'action_shape': [4],
                            'action_semantics': 'normalized root-frame xyz displacement / 0.1 m, then normalized gripper',
                            'gripper_joint_target_range_m': [-.01, .04], 'rotation_supported': False,
                            'state_pose_convention': 'native world xyz m + quaternion wxyz',
                            'semantic_objects': {'object': self.obj.name, 'goal': self.goal.name},
                            'joint_order': [joint.name for joint in self.native.agent.robot.get_active_joints()]}
            self.provenance = {'runtime_version': spec['execution']['versions']['mani-skill'],
                               'backend': 'SAPIEN', 'robot_assets': assets, 'control_mode': 'pd_ee_delta_pos'}
        except BaseException:
            self.close()
            raise

    def capture(self, obs):
        return {**observation_frame(self.env, obs),
                'state__tcp_pose_world_wxyz': array(self.native.agent.tcp.pose.raw_pose)[0],
                'state__controller_root_pose_world_wxyz': array(self.arm.root_link.pose.raw_pose)[0],
                'state__object_pose_world_wxyz': array(self.obj.pose.raw_pose)[0],
                'state__goal_pose_world_wxyz': array(self.goal.pose.raw_pose)[0]}

    def native_success(self):
        return bool(scalar(self.native.evaluate()['success']))

    def advance(self, packet):
        rotation = array(self.arm.root_link.pose.to_transformation_matrix())[0, :3, :3]
        action = world_velocity_action(packet.velocity_m_s, rotation, self.dt, packet.gripper)
        target = array(self.native.agent.tcp.pose.raw_pose)[0].copy()
        target[:3] += np.asarray(packet.velocity_m_s) * self.dt
        self.native_execution_started = True
        obs, reward, terminated, truncated, info = self.env.step(action)
        self.physics_steps += self.substeps
        self.success = self.native_success()
        self.append(packet, {'command__environment_action': action,
                             'command__ee_target_world_wxyz': target,
                             'command__arm_joint_position_target': array(self.arm._target_qpos)[0]},
                    self.capture(obs), float(scalar(reward)), bool(scalar(terminated)), bool(scalar(truncated)))

    def close(self):
        if self.env is not None:
            self.env.close()
            self.env = None
        if self.download is not None:
            self.download.prompt_yes_no = self.previous_prompt
