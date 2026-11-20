"""Lossless native PickCube observations and operator-finished episode evidence."""
import hashlib

import numpy as np

from local_platform.data_assets.dataset import read_json, source_fingerprint, write_episode
from local_platform.native.content import safe_path
from .native import array, scalar


PREDICATES = ('is_grasped', 'is_obj_placed', 'is_robot_static', 'success')


def _leaves(value, path=()):
    if isinstance(value, dict):
        for name, child in value.items():
            yield from _leaves(child, (*path, name))
    else:
        yield path, value


def _observation_name(path):
    if path[0] == 'agent':
        return 'obs__' + '_'.join(path[1:])
    if len(path) == 3 and path[0] == 'sensor_data' and path[-1] == 'rgb':
        return 'obs__rgb_' + path[1]
    return 'obs__' + '_'.join(path)


def _fields(tree, key):
    frame, mapping = {}, {}
    for path, native_value in _leaves(tree):
        name = key(path)
        value = array(native_value)
        if not value.size or name in frame:
            raise ValueError('Empty or ambiguous native PickCube field: ' + '/'.join(path))
        # The recipe binds one environment. The raw tree paths preserve names
        # containing underscores when reconstructing the observation or state.
        frame[name] = value[0] if value.ndim and value.shape[0] == 1 else value
        mapping['/'.join(path)] = name
    return frame, mapping


def capture_frame(native, obs, info):
    if set(obs) != {'agent', 'extra', 'sensor_data', 'sensor_param'}:
        raise ValueError('Unexpected native RGB observation groups')
    frame, observations = _fields(obs, _observation_name)
    state, states = _fields(native.get_state_dict(), lambda path: 'state__' + '_'.join(path))
    if not any(name.startswith('obs__rgb_') for name in frame):
        raise ValueError('Missing native PickCube RGB camera')
    frame.update(state)
    frame.update({'state__' + k: np.bool_(scalar(info[k])) for k in PREDICATES})
    frame['state__elapsed_steps'] = np.int64(scalar(info['elapsed_steps']))
    frame['state__drive_position_target'] = array(native.agent.robot.get_drive_targets())[0]
    frame['state__drive_velocity_target'] = array(native.agent.robot.get_drive_velocities())[0]
    return frame, {'raw_observation_fields': observations, 'native_state_fields': states}


def finish(capture, directory):
    capture._budget()
    buffer = capture.buffer
    measured = capture.native.evaluate()
    predicate = {key: bool(scalar(measured[key])) for key in PREDICATES}
    if any(predicate[k] != bool(buffer.frames[-1]['state__' + k]) for k in PREDICATES):
        raise RuntimeError('Final native PickCube predicate differs from the last recorded observation')
    capture.success = predicate['success']
    cameras = [k for k in buffer.frames[0] if k.startswith('obs__rgb_')]
    rgb_valid = bool(cameras) and all(
        image.dtype == np.uint8 and image.ndim == 3 and image.shape[-1] == 3 and np.ptp(image) > 1
        for frame in buffer.frames for image in (frame[key] for key in cameras))
    first, last = buffer.frames[0], buffer.frames[-1]
    first_height = first['state__object_pose_world_wxyz'][2]
    grasped_lifts = [float(frame['state__object_pose_world_wxyz'][2] - first_height) for frame in buffer.frames
                     if frame['state__is_grasped']]
    accepted = bool(buffer.steps and capture.success and rgb_valid)
    quality = {'accepted': accepted, 'native_success': capture.success, 'complete_episode': accepted, 'finite': True,
               'rgb_valid': rgb_valid, 'steps': buffer.steps, 'physics_steps': capture.physics_steps,
               'rgb_frames_per_camera': buffer.steps + 1, 'reset_count': 1, 'initial_state_success': False,
               'native_success_definition': 'current native PickCube evaluate()[success]: is_obj_placed and is_robot_static',
               'predicate': predicate, 'grasped_frames': len(grasped_lifts),
               'peak_grasped_lift_m': max([0., *grasped_lifts]),
               'goal_distance_m': float(np.linalg.norm(last['state__object_pose_world_wxyz'][:3] -
                                                       last['state__goal_pose_world_wxyz'][:3]))}
    if not accepted:
        quality['reason'] = 'empty_trajectory' if not buffer.steps else 'invalid_rgb' if capture.success else 'native_task_failure'
        return {'quality': quality, 'episode_path': None}
    quality['reason'] = 'success'
    # PickCube may succeed on the inclusive Gym time limit. Keep both native
    # final flags when that happens, including the simultaneous truncation.
    terminated, truncated = buffer.terminated[-1], buffer.truncated[-1]
    arrays = buffer.finish()
    arrays['terminated'][-1], arrays['truncated'][-1] = terminated, truncated
    buffer.terminated[-1], buffer.truncated[-1] = terminated, truncated
    recipe, request = capture.spec['recipe'], capture.spec['request']
    metadata = {
        'task_id': recipe['task_id'], 'split': request['split'], 'profile': capture.profile, 'quality': quality,
        'provenance': {**capture.provenance, 'provider': 'maniskill_native_capture',
                       'method': 'EXTERNAL_DEVICE_INPUT' if request['device'] == 'external' else 'HUMAN_TELEOPERATION',
                       'task_expert_executed': False, 'source_kind': 'native_teleoperation', 'device': request['device'],
                       'input_protocol': 'local-capture-input.v2', 'capture_id': capture.spec['id'],
                       'capture_code_sha256': capture.spec['capture_code_sha256'], 'recipe_identity_sha256': recipe['identity_sha256'],
                       'reset_count': 1, 'seed': request['seed'], 'hardware_validation_claimed': False,
                       'initialization': 'one native reset with frozen seed; full raw observation and get_state_dict at index 0',
                       'initial_rgb_sha256': {k: hashlib.sha256(first[k].tobytes()).hexdigest() for k in cameras}}}
    recording = source_fingerprint(metadata, arrays)
    path = write_episode(directory, 'capture-episode', arrays, metadata, max_bytes=request['max_bytes'])
    index = read_json(safe_path(directory, path))
    return {'quality': quality, 'episode_path': path, 'recording_sha256': recording, 'episode_sha256': index['sha256']}
