"""Device packet accounting shared by the native benchmark capture backends."""
from __future__ import annotations

import base64
import io
import time
import numpy as np

from .capture_input import worker_packet, CaptureLimit
from local_platform.data_assets.dataset import write_episode
from .native import EpisodeBuffer, array


class NativeCaptureSession:
    def __init__(self, spec):
        self.spec = spec
        self.started = time.monotonic()
        self.buffer = EpisodeBuffer(spec['request']['max_steps'], spec['request']['max_bytes'],
                                    self.started + spec['request']['max_wall_seconds'])
        self.last_sequence, self.last_input = 0, None
        self.success, self.done, self.physics_steps = False, False, 0
        self.profile, self.provenance = {}, {}
        self.native_execution_started = False

    def _budget(self, additional=0):
        if time.monotonic() >= self.buffer.deadline:
            raise CaptureLimit('wall_budget')
        if self.buffer.nbytes + additional > self.buffer.max_bytes:
            raise CaptureLimit('byte_budget')

    def view(self):
        from PIL import Image
        frame = self.buffer.frames[-1]
        image = io.BytesIO()
        Image.fromarray(next(value for key, value in frame.items() if key.startswith('obs__rgb_'))).save(image, format='JPEG', quality=80)
        return {'steps': self.buffer.steps, 'sequence': self.last_sequence,
                'frame_jpeg': base64.b64encode(image.getvalue()).decode(),
                'state': {key: value.tolist() for key, value in frame.items() if not key.startswith('obs__rgb_')},
                'elapsed_seconds': round(time.monotonic() - self.started, 2),
                'buffer_bytes': self.buffer.nbytes, 'native_success': self.success,
                'episode_complete': self.done, 'physics_steps': self.physics_steps,
                'controls': self.spec['recipe']['controls']}

    def validate_packet(self, packet):
        controls = self.spec['recipe']['controls']
        if packet.arm not in controls['arms']:
            raise ValueError('该任务不支持所选手臂；一次输入只能控制一条手臂')
        if not controls['angular_velocity_supported'] and any(packet.angular_velocity_rad_s):
            raise ValueError('该原生控制模式不支持旋转；角速度必须为零')

    def step(self, raw):
        packet = worker_packet(raw, "local-capture-input.v2")
        packet.bounded_velocity()
        self.validate_packet(packet)
        value = packet.model_dump(mode='json')
        if packet.sequence == self.last_sequence and value == self.last_input:
            return self.view()
        if packet.sequence != self.last_sequence + 1:
            raise ValueError('控制序列必须连续递增；重复包必须与原包一致')
        self._budget()
        if packet.deadman:
            if self.done:
                raise ValueError('原生环境已终止，请结束并校验保存或取消')
            if self.buffer.steps >= self.buffer.max_steps:
                raise CaptureLimit('step_budget')
            # Conservative reservation before physics; individual backend commands
            # are bounded to 15 * 38 full actuator values plus request metadata.
            self._budget(sum(v.nbytes for v in self.buffer.frames[-1].values()) + 32768)
            previous_physics = self.physics_steps
            self.native_execution_started = False
            try:
                self.advance(packet)
            except (ValueError, KeyError) as exc:
                if self.native_execution_started or self.physics_steps != previous_physics:
                    raise RuntimeError('Native capture failed after advancing physics: ' + str(exc)) from exc
                raise
        self.last_sequence, self.last_input = packet.sequence, value
        return self.view()

    @staticmethod
    def device_commands(packet):
        return {'command__device_velocity_world_m_s': np.asarray(packet.velocity_m_s, np.float32),
                'command__device_angular_velocity_world_rad_s': np.asarray(packet.angular_velocity_rad_s, np.float32),
                'command__device_gripper_normalized': np.asarray(packet.gripper, np.float32),
                'command__device_arm': np.asarray({'single': 0, 'left': 1, 'right': 2}[packet.arm], np.int8),
                'command__device_sequence': np.asarray(packet.sequence, np.int64)}

    def append(self, packet, commands, frame, reward=0., terminated=False, truncated=False):
        # Keep the simulator's actual terminal flags; success is checked afresh at
        # finish and may disappear if the operator moves the object again.
        self.buffer.append({**commands, **self.device_commands(packet)}, frame, reward, terminated, truncated,
                           round(self.physics_steps * self.physics_dt * 1e9))
        self.done = bool(terminated or truncated)

    def finish(self, directory):
        self._budget()
        if not self.buffer.steps:
            raise ValueError('至少采集一个控制步后才能保存')
        self.success = bool(self.native_success())
        images = [np.stack([frame[k] for frame in self.buffer.frames]) for k in self.buffer.frames[0] if k.startswith('obs__rgb_')]
        rgb_valid = bool(images and all(img.dtype == np.uint8 and img.shape[0] == self.buffer.steps + 1 and img.std() > 1 for img in images))
        quality = {'accepted': self.success and rgb_valid, 'native_success': self.success,
                   'rgb_valid': rgb_valid, 'complete_episode': self.success, 'finite': True,
                   'steps': self.buffer.steps, 'physics_steps': self.physics_steps,
                   'rgb_frames_per_camera': self.buffer.steps + 1, 'reset_count': 1,
                   'initial_state_success': False, 'native_success_definition': self.success_definition}
        if not quality['accepted']:
            return {'quality': quality, 'episode_path': None}
        arrays = self.buffer.finish()
        recipe, request = self.spec['recipe'], self.spec['request']
        profile = {**self.profile, 'capture_schema': 'native-capture.v2', 'input_protocol': 'local-capture-input.v2',
                   'device_frame': 'native world xyz metres, right-handed Z-up; angular velocity world rad/s',
                   'device_arm_codes': {'single': 0, 'left': 1, 'right': 2},
                   'end_condition': 'operator finish AND current native task success AND valid T+1 RGB/state'}
        provenance = {**self.provenance, 'provider': recipe['capture_backend'] + '_native_capture',
                      'method': 'EXTERNAL_DEVICE_INPUT' if request['device'] == 'external' else 'HUMAN_TELEOPERATION',
                      'task_expert_executed': False, 'source_kind': 'native_teleoperation', 'device': request['device'],
                      'input_protocol': 'local-capture-input.v2', 'capture_id': self.spec['id'],
                      'capture_code_sha256': self.spec['capture_code_sha256'],
                      'recipe_identity_sha256': recipe['identity_sha256'], 'reset_count': 1,
                      'initialization': 'one native reset/setup with frozen seed; no source restore or expert invocation',
                      'seed': request['seed'], 'hardware_validation_claimed': False}
        path = write_episode(directory, 'capture-episode', arrays,
                             {'task_id': recipe['task_id'], 'profile': profile, 'quality': quality,
                              'provenance': provenance, 'split': request['split']}, max_bytes=request['max_bytes'])
        return {'quality': quality, 'episode_path': path}
