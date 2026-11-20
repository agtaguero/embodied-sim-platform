"""Single-reset Panda capture using native pd_ee_delta_pos control."""
from __future__ import annotations

from local_platform.native.cpu_resources import assigned_cpu_threads

import os
import numpy as np

from .capture_assets import verify_panda_assets
from .capture_native import NativeCaptureSession
from . import capture_pickcube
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
        self.pickcube = recipe['task_id'] == 'PickCube-v1'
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
            self.buffer.reset(self.capture(obs, info))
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
            if self.pickcube:
                self.profile.update(self.pickcube_layout, capture_schema='native-capture.v2', input_protocol='local-capture-input.v2',
                                    device_frame='native world XYZ metres, right-handed Z-up; angular velocity world rad/s',
                                    device_arm_codes={'single': 0, 'left': 1, 'right': 2}, num_envs=1,
                                    sim_backend='physx_cpu', render_backend='gpu', obs_mode='rgb', shader_pack='minimal',
                                    goal_threshold_m=float(self.native.goal_thresh), robot_static_threshold_rad_s=.2,
                                    physics_steps_per_control=self.substeps, reward_mode=task['default_reward_mode'],
                                    end_condition='operator finish and current native evaluate()[success] with complete native RGB',
                                    command_fields={
                                        'command__environment_action': {'units': 'native normalized xyz and gripper'},
                                        'command__device_velocity_world_m_s': {'units': 'm/s'},
                                        'command__device_angular_velocity_world_rad_s': {'units': 'rad/s'},
                                        'command__device_gripper_normalized': {'units': 'normalized [-1,1]'},
                                        'command__arm_joint_position_target': {'units': 'rad'},
                                        'command__gripper_joint_position_target': {'units': 'm'},
                                        'command__drive_position_target': {'units': 'rad for arm, m for fingers'},
                                        'command__drive_velocity_target': {'units': 'rad/s for arm, m/s for fingers'},
                                        'command__ee_target_world_wxyz': {'units': 'm and unit quaternion wxyz'},
                                        'command__device_arm': {'units': 'arm code'}, 'command__device_deadman': {'units': 'boolean'},
                                        'command__device_sequence': {'units': 'sequence'}})
        except BaseException:
            self.close()
            raise

    def capture(self, obs, info):
        if self.pickcube:
            frame, layout = capture_pickcube.capture_frame(self.native, obs, info)
            if hasattr(self, 'pickcube_layout') and self.pickcube_layout != layout:
                raise ValueError('Native PickCube raw observation or state schema changed after reset')
            self.pickcube_layout = layout
        else:
            frame = observation_frame(self.env, obs)
        return {**frame,
                'state__tcp_pose_world_wxyz': array(self.native.agent.tcp.pose.raw_pose)[0],
                'state__controller_root_pose_world_wxyz': array(self.arm.root_link.pose.raw_pose)[0],
                'state__object_pose_world_wxyz': array(self.obj.pose.raw_pose)[0],
                'state__goal_pose_world_wxyz': array(self.goal.pose.raw_pose)[0]}

    def native_success(self):
        return bool(scalar(self.native.evaluate()['success']))

    def device_commands(self, packet):
        result = super().device_commands(packet)
        if self.pickcube:
            # Preserve the received finite device values before conversion to
            # the native normalized float32 environment action.
            result.update(command__device_velocity_world_m_s=np.asarray(packet.velocity_m_s, np.float64),
                          command__device_angular_velocity_world_rad_s=np.asarray(packet.angular_velocity_rad_s, np.float64),
                          command__device_gripper_normalized=np.float64(packet.gripper), command__device_deadman=np.bool_(packet.deadman))
        return result

    def advance(self, packet):
        rotation = array(self.arm.root_link.pose.to_transformation_matrix())[0, :3, :3]
        action = world_velocity_action(packet.velocity_m_s, rotation, self.dt, packet.gripper)
        target = array(self.native.agent.tcp.pose.raw_pose)[0].copy()
        target[:3] += np.asarray(packet.velocity_m_s) * self.dt
        self.native_execution_started = True
        obs, reward, terminated, truncated, info = self.env.step(action)
        self.physics_steps += self.substeps
        self.success = bool(scalar(info['success'])) if self.pickcube else self.native_success()
        frame = self.capture(obs, info)
        commands = {'command__environment_action': action, 'command__ee_target_world_wxyz': target,
                    'command__arm_joint_position_target': array(self.arm._target_qpos)[0]}
        if self.pickcube:
            gripper = self.native.agent.controller.controllers['gripper']
            commands.update(command__gripper_joint_position_target=array(gripper._target_qpos)[0],
                            command__drive_position_target=frame['state__drive_position_target'],
                            command__drive_velocity_target=frame['state__drive_velocity_target'])
        self.append(packet, commands, frame, float(scalar(reward)), bool(scalar(terminated)), bool(scalar(truncated)))

    def finish(self, directory):
        if self.pickcube:
            return capture_pickcube.finish(self, directory)
        return super().finish(directory)

    def close(self):
        if self.env is not None:
            self.env.close()
            self.env = None
        if self.download is not None:
            self.download.prompt_yes_no = self.previous_prompt
