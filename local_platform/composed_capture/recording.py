"""Bounded T+1/T recording and the saved Panda push task's native success gate."""
from pathlib import Path
import time

import numpy as np

from local_platform.data_assets.dataset import source_fingerprint, write_episode
from local_platform.generation.capture_input import CaptureLimit
from local_platform.generation.native import EpisodeBuffer

STABLE_WINDOWS = 5
MAX_SETTLE_WINDOWS = 25
DEFAULT_MAX_BYTES = 160 * 1024**2


def push_predicate(initial, observation, success_parameters, contact_steps, previous_consecutive=0, *, settling=False):
    # Match NativePushRuntime.trial without changing the sampler identity bound
    # into existing snapshots. Only explicit settle windows count toward success.
    initial_position = np.asarray(initial['object_position_m'])
    goal = np.asarray(initial['goal_position_m'])
    direction = goal[:2] - initial_position[:2]
    direction = np.r_[direction / np.linalg.norm(direction), 0.]
    position = np.asarray(observation['object_position_m'])
    distance = float(np.linalg.norm(position - goal))
    progress = float((position - initial_position) @ direction)
    height = abs(float(position[2] - initial_position[2]))
    speed = float(np.linalg.norm(observation['object_linear_velocity_m_s']))
    checks = {'near_goal': distance <= success_parameters['tolerance_m'],
              'displaced_toward_goal': progress >= success_parameters['min_displacement_m'],
              'height_preserved': height <= success_parameters['height_tolerance_m'],
              'low_velocity': speed <= success_parameters['max_linear_speed_m_s'],
              'physically_supported': bool(observation['contacts']['object_supported']),
              'robot_contact_observed': contact_steps > 0}
    return {'checks': checks, 'final_distance_m': distance, 'displacement_toward_goal_m': progress,
            'height_error_m': height, 'linear_speed_m_s': speed, 'robot_contact_control_steps': contact_steps,
            'required_consecutive_success_steps': STABLE_WINDOWS,
            'consecutive_success_steps': previous_consecutive + 1 if settling and all(checks.values()) else 0}


def _frame(state, rgb):
    measured = {'state__' + name: np.asarray(value, np.float64) for name, value in state.items() if name != 'contacts'}
    measured.update({'state__contacts_' + name: np.asarray(value, np.bool_) for name, value in state['contacts'].items()})
    return {**measured, 'obs__rgb_overview': np.asarray(rgb)}


def _command(runtime, packet, target, contact):
    return {'command__device_velocity_world_m_s': np.asarray(packet.velocity_m_s if packet else [0., 0., 0.], np.float64),
            'command__device_sequence': np.int64(packet.sequence if packet else 0),
            'command__device_deadman': np.bool_(packet is not None),
            'command__phase': np.int8(0 if packet else 1),
            'command__joint_position_targets': runtime.data.ctrl[runtime.actuators],
            'command__actuator_controls': runtime.data.ctrl,
            'command__tcp_target_m': target,
            'command__robot_object_contact': np.bool_(contact)}


class DemonstrationRecorder:
    def __init__(self, payload, runtime, source, rgb, deadline):
        self.payload, self.runtime, self.source = payload, runtime, source
        self.buffer = EpisodeBuffer(runtime.task['data']['max_steps'], payload.get('max_bytes', DEFAULT_MAX_BYTES), deadline)
        initial = _frame(runtime.baseline, rgb)
        command = _command(runtime, None, runtime.tcp(), False)
        # Reserve NPY headers for read_episode's uncompressed archive limit, in
        # addition to the writer's numeric-array budget. T is bounded by 600.
        self.headers_bytes = 256 * (len(initial) + len(command) + 4)
        self.transition_bytes = sum(v.nbytes for v in (*initial.values(), *command.values())) + 14
        self.buffer.reset(initial)
        self.contact_steps, self.settle_steps = 0, 0
        self.predicate = push_predicate(runtime.baseline, runtime.baseline, runtime.s, 0)
        self.rgb_valid = self._valid_rgb(initial['obs__rgb_overview'])

    def _valid_rgb(self, rgb):
        return (rgb.dtype == np.uint8 and rgb.shape == (self.source['rgb_height'], self.source['rgb_width'], 3)
                and any(np.ptp(rgb[:, :, channel]) > 1 for channel in range(3)))

    def reserve(self):
        if time.monotonic() >= self.buffer.deadline:
            raise CaptureLimit('wall_budget')
        if self.buffer.steps >= self.buffer.max_steps:
            raise CaptureLimit('step_budget')
        if self.buffer.nbytes + self.transition_bytes + self.headers_bytes > self.buffer.max_bytes:
            raise CaptureLimit('byte_budget')

    def append(self, packet, target, contact, state, rgb):
        measured = _frame(state, rgb)
        self.contact_steps += int(contact)
        self.settle_steps += int(packet is None)
        self.predicate = push_predicate(self.runtime.baseline, state, self.runtime.s, self.contact_steps,
                                       self.predicate['consecutive_success_steps'], settling=packet is None)
        success = self.predicate['consecutive_success_steps'] >= STABLE_WINDOWS
        self.rgb_valid = self.rgb_valid and self._valid_rgb(measured['obs__rgb_overview'])
        elapsed = state['simulation_seconds'] - self.runtime.baseline['simulation_seconds']
        self.buffer.append(_command(self.runtime, packet, target, contact), measured, float(success), success, False,
                           round(elapsed * 1e9))

    def write(self, output_dir, reason):
        native_success = self.predicate['consecutive_success_steps'] >= STABLE_WINDOWS
        accepted = native_success and self.rgb_valid
        quality = {'accepted': accepted, 'native_success': native_success, 'complete_episode': accepted, 'finite': True,
                   'rgb_valid': self.rgb_valid, 'steps': self.buffer.steps,
                   'physics_steps': self.buffer.steps * self.runtime.p['control_substeps'],
                   'rgb_frames_per_camera': self.buffer.steps + 1, 'keyboard_steps': self.buffer.steps - self.settle_steps,
                   'settle_steps': self.settle_steps, 'robot_object_contact_steps': self.contact_steps,
                   'goal_distance_m': self.predicate['final_distance_m'], 'predicate': self.predicate,
                   'reason': 'success' if accepted else 'invalid_rgb' if native_success else reason}
        if not accepted:
            return {'quality': quality, 'episode_path': None}
        arrays = self.buffer.finish()
        p = self.runtime.p
        units = {'device_velocity_world_m_s': 'm/s', 'device_sequence': 'sequence', 'device_deadman': 'boolean',
                 'phase': 'code', 'joint_position_targets': 'rad', 'actuator_controls': 'native actuator units',
                 'tcp_target_m': 'm', 'robot_object_contact': 'boolean'}
        profile = {'capture_schema': 'composed-capture.v1', 'input_protocol': 'local-capture-input.v1',
                   'robot_id': self.runtime.robot_node, 'control_mode': 'joint_position',
                   'command_fields': {'command__' + key: {'units': value} for key, value in units.items()},
                   'phase_codes': {'keyboard': 0, 'finish_settle': 1}, 'control_dt_seconds': self.runtime.dt,
                   'control_substeps': p['control_substeps'], 'joint_names': p['joint_names'], 'actuator_names': p['actuator_names'],
                   'arm_actuator_ids': self.runtime.actuators,
                   'device_frame': 'MuJoCo world XYZ, metres, right-handed Z-up',
                   'time_origin': 'saved absolute state__simulation_seconds[0]; sim_time_ns is relative to it',
                   'settle_command': 'hold the previous joint servo targets; no device input, sequence zero',
                   'auxiliary_controls': p['auxiliary_controls'], 'camera': self.source['camera']}
        metadata = {'task_id': self.source['task']['resource_id'], 'profile': profile, 'quality': quality, 'split': 'TRAIN',
                    'source_family_id': 'source-' + self.source['instance']['content_sha256'],
                    'provenance': {'capture_id': self.payload['capture_id'],
                                   'capture_code_sha256': self.payload['implementation_sha256'],
                                   'method': 'HUMAN_TELEOPERATION', 'source_kind': 'native_teleoperation',
                                   'device': 'keyboard_mouse', 'input_protocol': 'local-capture-input.v1',
                                   'source': self.source, 'initial_snapshot': self.payload['snapshot'],
                                   'task_expert_executed': False, 'hardware_validation_claimed': False}}
        fingerprint = source_fingerprint(metadata, arrays)
        relative = write_episode(output_dir, 'capture-episode', arrays, metadata, max_bytes=self.buffer.max_bytes)
        index = Path(output_dir) / relative
        archive = index.with_suffix('.npz')
        if index.stat().st_size + archive.stat().st_size > self.buffer.max_bytes or time.monotonic() >= self.buffer.deadline:
            archive.unlink()
            index.unlink()
            raise CaptureLimit('wall_budget' if time.monotonic() >= self.buffer.deadline else 'byte_budget')
        return {'quality': quality, 'episode_path': relative, 'recording_sha256': fingerprint}
