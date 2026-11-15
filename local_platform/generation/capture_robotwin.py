"""Bounded single-arm RoboTwin teleoperation; never calls take_action/play_once."""
from __future__ import annotations

import copy
import importlib
import os
from pathlib import Path

import numpy as np

from .capture_assets import robotwin_identity
from .capture_native import NativeCaptureSession
from .native import isolated_seed
from .robotwin_shared.expert import _activate, drive_command, observation_frame, robot_entities
from .robotwin_augmentation_kinematics import Kinematics, pose_vector


def increment_pose(pose, velocity, angular, dt, sapien):
    """World-frame angular velocity -> quaternion left multiplication, wxyz."""
    vector = np.asarray(angular, float) * dt
    angle = float(np.linalg.norm(vector))
    quaternion = np.r_[np.cos(angle / 2), vector * (np.sin(angle / 2) / angle if angle else .5)]
    rotation = sapien.Pose(q=quaternion) * sapien.Pose(q=pose.q)
    # SAPIEN Pose multiplication uses float32 and does not renormalize. Without
    # this, thousands of valid angular increments cease to describe a rigid
    # rotation, making inverse link/TCP transforms disagree with native IK.
    orientation = np.asarray(rotation.q, dtype=float)
    orientation /= np.linalg.norm(orientation)
    return sapien.Pose(np.asarray(pose.p) + np.asarray(velocity) * dt, orientation)


def drive_target_limits(physical_limits, joints, robot):
    """Arm targets obey URDF limits; fingers use native drive scale/mimic.

    A negative native finger target applies holding force against the physical
    zero lower stop. It must not be confused with a negative measured qpos.
    """
    bounds = np.asarray(physical_limits, float).copy()
    if bounds.shape != (len(joints), 2):
        raise ValueError('Native articulation limit shape changed')
    fingers = set()
    for side in ('left', 'right'):
        low, high = getattr(robot, side + '_gripper_scale')
        if not np.isfinite([low, high]).all() or low >= high:
            raise ValueError('Invalid native gripper target range')
        for joint, multiplier, offset in getattr(robot, side + '_gripper'):
            index = joints.index(joint)
            if index in fingers or not np.isfinite([multiplier, offset]).all() or multiplier == 0:
                raise ValueError('Invalid native gripper mimic mapping')
            fingers.add(index)
            bounds[index] = sorted([low * multiplier + offset, high * multiplier + offset])
    return bounds


def drive_limit_profile(bounds):
    """JSON null denotes an unbounded endpoint, never a changed drive limit."""
    bounds = np.asarray(bounds, float)
    if (bounds.ndim != 2 or bounds.shape[1] != 2 or np.isnan(bounds).any()
            or np.isposinf(bounds[:, 0]).any() or np.isneginf(bounds[:, 1]).any()
            or np.any(bounds[:, 0] > bounds[:, 1])):
        raise ValueError('Invalid native drive target bounds')
    return [[float(value) if np.isfinite(value) else None for value in row] for row in bounds]


class RoboTwinCapture(NativeCaptureSession):
    success_definition = 'current native check_success() with actual object poses and commanded gripper cache'

    def __init__(self, spec):
        super().__init__(spec)
        self.env = None
        self.previous_cwd = Path.cwd()
        recipe, execution = spec['recipe'], spec['execution']
        if recipe['task_id'] != 'stack_blocks_two' or recipe['robot_id'] != 'aloha-agilex' or recipe.get('robotwin_task_config') != 'clean':
            raise ValueError('Unregistered RoboTwin capture binding')
        from local_platform.runners.robotwin import source_identity, asset_reason, _configuration
        from local_platform.runners.robocasa import catalog
        identity = source_identity(execution['source_path'])
        if identity['revision'] != execution['source_commit'] or identity['assets'] != execution['asset_identity']:
            raise ValueError('Native RoboTwin source/assets changed after capture freeze')
        source = Path(identity['source_path']).resolve()
        assets = robotwin_identity(source)
        if assets != execution.get('capture_robot_assets'):
            raise ValueError('Capture RoboTwin robot geometry changed after freeze')
        task = next(t for t in catalog('robotwin')['tasks'] if t['id'] == recipe['task_id'])
        reason = asset_reason(source, task, 'clean')
        if reason:
            raise ValueError(reason)
        try:
            os.chdir(source)
            _activate(source, Path(execution['cache_root']))
            import torch
            import sapien.core as sapien
            self.sapien = sapien
            args, robot = _configuration(source, {'task': task['id'], 'robot_id': recipe['robot_id'],
                                                  'robotwin_task_config': 'clean', 'control_mode': 'qpos'})
            args.update(eval_mode=False, need_plan=True, save_data=False, collect_data=False, save_freq=None,
                        save_path=str(Path(spec['output_dir']) / 'native-scratch'))
            cls = getattr(importlib.import_module('envs.' + task['native_id']), task['native_id'])
            self.env = cls()
            with isolated_seed(spec['request']['seed'], torch):
                self.env.setup_demo(now_ep_num=0, seed=spec['request']['seed'], is_test=False, **copy.deepcopy(args))
            if self.native_success():
                raise ValueError('Capture cannot begin from an already successful scene')
            self.robot = self.env.robot
            if any(str(Path(getattr(self.robot, side + '_urdf_path')).resolve()) != assets['urdf'] for side in ('left', 'right')):
                raise ValueError('Native RoboTwin loaded a different robot URDF')
            self.entities = robot_entities(self.robot)
            self.actors = list(self.env.scene.get_all_actors())
            self.kin = Kinematics(self.robot, sapien)
            self.entity, self.joints = self.kin.entity, self.kin.joints
            # Verify FK against live native TCP without teleporting/resetting state.
            derived = self.kin.forward(self.entity.get_qpos())
            for side, pose in zip(('left', 'right'), derived):
                actual = np.asarray(getattr(self.robot, 'get_' + side + '_tcp_pose')())
                if np.max(np.abs(pose.p - actual[:3])) > 2e-5 or 1 - abs(np.dot(pose.q, actual[3:])) > 2e-5:
                    raise ValueError('Capture native TCP/FK conversion mismatch')
            self.physics_dt = float(self.env.scene.get_timestep())
            self.position = drive_command(self.entities)['joint_drive_position'].astype(float)
            self.targets = self.kin.forward(self.position)
            self.grippers = list(self.robot.get_normal_real_gripper_val())
            self.bounds = drive_target_limits(self.entity.get_qlimits(), self.joints, self.robot)
            self.profile = {'benchmark_id': 'robotwin', 'backend_id': 'sapien', 'robot_id': robot,
                            'control_mode': 'native_dense_joint_position_velocity',
                            'physics_frequency_hz': 1 / self.physics_dt, 'control_frequency_hz': 1 / (15 * self.physics_dt),
                            'joint_order': ['entity0:' + j.get_name() for j in self.joints],
                            'state_actor_order': [str(i) + ':' + actor.get_name() for i, actor in enumerate(self.actors)],
                            'state_pose_convention': 'native world xyz m + quaternion wxyz', 'tcp_frame': self.kin.profile(),
                            'semantic_objects': {'block1': self.actors.index(self.env.block1.actor), 'block2': self.actors.index(self.env.block2.actor)},
                            'command_fields': {k: {'chunk_shape': [15, len(self.joints)], 'mode': 'actual native request before every physics step'}
                                               for k in ('joint_drive_position', 'joint_drive_velocity', 'feedforward_force')},
                            'gripper_mapping': {side: {'range': list(getattr(self.robot, side + '_gripper_scale')),
                                                      'mimic': [{'joint': j.get_name(), 'multiplier': m, 'offset': o} for j, m, o in getattr(self.robot, side + '_gripper')]}
                                                for side in ('left', 'right')},
                            'drive_target_limits': drive_limit_profile(self.bounds),
                            'drive_target_limit_encoding': 'null lower/upper endpoint means negative/positive infinity; continuous native joints remain unbounded',
                            'gripper_limit_semantics': 'native scale/mimic target domain; negative holding target permitted while measured joints obey physical URDF limits',
                            'reward_available': False, 'reward_definition': 'zero placeholder; task exposes success only',
                            'control_window': 'exactly 15 physical steps per deadman-enabled packet; other arm held'}
            self.profile['command_fields']['valid_substeps'] = {'chunk_shape': [15], 'meaning': 'all 15 rows applied; no padding'}
            self.provenance = {'backend': 'SAPIEN', 'source': identity, 'robot_assets': assets, 'sampling_preset': 'clean',
                               'sapien_version': getattr(sapien, '__version__', 'unknown')}
            self.buffer.reset(self.capture())
        except BaseException:
            self.close()
            raise

    def capture(self):
        drive = drive_command(self.entities)
        return {**observation_frame(self.env, self.entities, self.actors),
                'state__object_pose_world_wxyz': np.stack([pose_vector(self.env.block1.actor.get_pose()), pose_vector(self.env.block2.actor.get_pose())]),
                'state__tcp_pose_world_wxyz': np.asarray([self.robot.get_left_tcp_pose(), self.robot.get_right_tcp_pose()], np.float32),
                'state__controller_tcp_target_world_wxyz': np.stack([pose_vector(p) for p in self.targets]),
                'state__gripper_normalized': np.asarray([self.robot.left_gripper_val, self.robot.right_gripper_val], np.float32),
                'state__drive_position': drive['joint_drive_position'], 'state__drive_velocity': drive['joint_drive_velocity'],
                'state__feedforward_force': drive['feedforward_force']}

    def native_success(self):
        return bool(self.env.check_success())

    def plan_packet(self, packet):
        selected = ('left', 'right').index(packet.arm)
        q, targets, grips = self.position.copy(), list(self.targets), list(self.grippers)
        rows, maximum = [], 0.
        for _ in range(15):
            targets[selected] = increment_pose(targets[selected], packet.velocity_m_s, packet.angular_velocity_rad_s, self.physics_dt, self.sapien)
            solution, error = self.kin.inverse(q, targets, [int(selected == 0), int(selected == 1)])
            maximum = max(maximum, error)
            low, high = getattr(self.robot, packet.arm + '_gripper_scale')
            desired = (packet.gripper + 1) / 2
            grips[selected] += np.clip(desired - grips[selected], -.2 * self.physics_dt / (high - low), .2 * self.physics_dt / (high - low))
            for joint, multiplier, offset in getattr(self.robot, packet.arm + '_gripper'):
                solution[self.joints.index(joint)] = (low + grips[selected] * (high - low)) * multiplier + offset
            velocity = (solution - q) / self.physics_dt
            arm_indices = self.kin.arms[selected]['indices']
            if (not np.isfinite(solution).all() or np.any(solution < self.bounds[:, 0] - 1e-5)
                    or np.any(solution > self.bounds[:, 1] + 1e-5) or np.max(np.abs(velocity[arm_indices])) > 5):
                raise ValueError('Native capture IK exceeds joint/velocity bounds')
            rows.append((solution.copy(), velocity, list(grips), np.stack([pose_vector(t) for t in targets])))
            q = solution
        return rows, targets, maximum

    def advance(self, packet):
        # Precompute and validate all 15 bounded IK solves before touching physics.
        rows, targets, maximum = self.plan_packet(packet)
        commands, poses, grips = [], [], []
        self.native_execution_started = True
        for position, velocity, gripper, pose in rows:
            self._budget()
            for joint, p, v in zip(self.joints, position, velocity):
                joint.set_drive_target(float(p))
                joint.set_drive_velocity_target(float(v))
            self.entity.set_qf(self.entity.compute_passive_force(gravity=True, coriolis_and_centrifugal=True))
            self.robot.left_gripper_val, self.robot.right_gripper_val = gripper
            commands.append(drive_command(self.entities))
            poses.append(pose)
            grips.append(gripper)
            self.env.scene.step()
            self.physics_steps += 1
        self.position, self.targets, self.grippers = rows[-1][0], targets, rows[-1][2]
        self.success = self.native_success()
        command = {'command__' + k: np.stack([row[k] for row in commands]) for k in commands[0]}
        command.update(command__valid_substeps=np.ones(15, bool), command__ee_target_world_wxyz=np.asarray(poses, np.float32),
                       command__gripper_normalized=np.asarray(grips, np.float32), command__ik_residual=np.asarray(maximum, np.float32))
        self.append(packet, command, self.capture())

    def close(self):
        if self.env is not None and hasattr(self.env, 'scene'):
            self.env.close_env(clear_cache=True)
            self.env = None
        os.chdir(self.previous_cwd)
