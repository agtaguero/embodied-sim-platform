"""Read back a MuJoCo candidate in its allocated worker before sealing a dataset."""
import hashlib
from pathlib import Path

import numpy as np

from local_platform.data_assets.dataset import publish_dataset, read_episode, source_fingerprint
from local_platform.native.serde import now
from .recording import MAX_SETTLE_WINDOWS, STABLE_WINDOWS, push_predicate


EPISODE_PATH = 'episodes/capture-episode.json'


def seal_candidate(output_dir, episode_path, payload, source, quality, recording_sha256):
    if episode_path != EPISODE_PATH:
        raise ValueError('Unexpected composed capture episode path')
    metadata, arrays = read_episode(output_dir, episode_path, max_bytes=payload['max_bytes'])
    task, baseline = payload['task'], payload['snapshot']['baseline_observation']
    provenance = metadata['provenance']
    family = 'source-' + payload['instance']['content_sha256']
    expected = {'capture_id': payload['capture_id'], 'capture_code_sha256': payload['implementation_sha256'],
                'source': source, 'initial_snapshot': payload['snapshot'], 'method': 'HUMAN_TELEOPERATION',
                'source_kind': 'native_teleoperation', 'device': 'keyboard_mouse', 'input_protocol': 'local-capture-input.v1'}
    if (any(provenance.get(k) != v for k, v in expected.items()) or source['instance'] != payload['instance']
            or metadata['task_id'] != task['resource_id'] or metadata['split'] != 'TRAIN'
            or metadata.get('source_family_id') != family or metadata['quality'] != quality
            or metadata['profile'].get('capture_schema') != 'composed-capture.v1'):
        raise ValueError('Episode does not belong to the frozen capture')
    if source_fingerprint(metadata, arrays) != recording_sha256:
        raise ValueError('Recorded arrays differ from the live trajectory')
    for key, initial in baseline.items():
        fields = ({'state__contacts_' + k: v for k, v in initial.items()} if key == 'contacts'
                  else {'state__' + key: initial})
        for field, value in fields.items():
            if not np.array_equal(arrays[field][0], value):
                raise ValueError('Recorded initial state differs from saved snapshot: ' + field)
    rgb = arrays['obs__rgb_overview']
    if (rgb.dtype != np.uint8 or rgb.shape[1:] != (source['rgb_height'], source['rgb_width'], 3)
            or hashlib.sha256(rgb[0].tobytes()).hexdigest() != source['rgb_sha256']):
        raise ValueError('Recorded RGB differs from the native camera')
    verify_success(metadata, arrays, task, baseline)

    dataset_id = 'dataset-' + payload['capture_id']
    manifest = {'id': dataset_id, 'created_at': now(), 'capture_id': payload['capture_id'], 'generation_id': None,
                'status': 'READY', 'task_id': task['resource_id'], 'recipe_id': 'composed_panda_push_v1',
                'target_episodes': 1, 'split': 'TRAIN', 'quality_origin': 'native_teleoperation',
                'format_verified': True, 'native_success_verified': True, 'device': 'keyboard_mouse',
                'capture_code_sha256': payload['implementation_sha256'], 'source': source,
                'recording_sha256': recording_sha256}
    del arrays
    sealed = publish_dataset(output_dir, Path(output_dir) / 'sealed', manifest, [episode_path],
                             max_bytes=payload['max_bytes'])
    return {'manifest_sha256': sealed['sha256']}


def verify_success(metadata, arrays, task, baseline):
    """Recompute the six native checks and consecutive settle count from stored measurements."""
    steps, quality = metadata['T'], metadata['quality']
    phase = arrays['command__phase']
    settle = int(np.count_nonzero(phase == 1))
    keys = steps - settle
    if (not 0 < keys or not STABLE_WINDOWS <= settle <= MAX_SETTLE_WINDOWS or steps > task['data']['max_steps']
            or not np.all(phase[:keys] == 0) or not np.all(phase[keys:] == 1)
            or not np.array_equal(arrays['command__device_deadman'], phase == 0)):
        raise ValueError('Episode requires keyboard motion followed by bounded native settling')
    seq, velocity = arrays['command__device_sequence'], arrays['command__device_velocity_world_m_s']
    if (seq[0] <= 0 or np.any(np.diff(seq[:keys]) <= 0) or np.any(seq[keys:]) or np.any(velocity[keys:])
            or velocity.shape != (steps, 3) or not np.all(np.any(velocity[:keys] != 0, axis=1))
            or np.any(np.abs(velocity) > .1) or np.any(np.linalg.norm(velocity, axis=1) > .15)):
        raise ValueError('Episode input sequence or applied velocity is invalid')
    times = arrays['state__simulation_seconds']
    relative = np.rint((times - times[0]) * 1e9).astype(np.int64)
    profile = metadata['profile']
    params = task['data']['initialization']['parameters']
    substeps = params['control_substeps']
    targets = arrays['command__joint_position_targets']
    controls = arrays['command__actuator_controls']
    arm_ids = profile.get('arm_actuator_ids')
    actuators = 7 + len(params['auxiliary_controls'])
    if (targets.shape != (steps, 7) or controls.shape != (steps, actuators)
            or arrays['command__tcp_target_m'].shape != (steps, 3)
            or profile.get('joint_names') != params['joint_names'] or profile.get('actuator_names') != params['actuator_names']
            or not isinstance(arm_ids, list) or len(arm_ids) != 7
            or any(type(i) is not int or not 0 <= i < actuators for i in arm_ids) or len(set(arm_ids)) != 7
            or not np.array_equal(controls[:, arm_ids], targets)):
        raise ValueError('Episode arm servo targets differ from the native actuator controls')
    if np.any(controls[keys:] != controls[keys - 1]):
        raise ValueError('Native settle must hold the final keyboard actuator controls')
    if (not np.array_equal(relative, arrays['sim_time_ns']) or profile['control_substeps'] != substeps
            or not np.allclose(np.diff(times), profile['control_dt_seconds'], atol=1e-10, rtol=0)
            or not arrays['terminated'][-1] or arrays['truncated'].any()
            or not np.array_equal(arrays['rewards'], arrays['terminated'])):
        raise ValueError('Episode timing or success flags are inconsistent')
    contacts = np.cumsum(arrays['command__robot_object_contact'])
    consecutive = 0
    for i in range(keys, steps):
        obs = {field: arrays['state__' + field][i+1] for field in ('object_position_m', 'object_linear_velocity_m_s')}
        obs['contacts'] = {'object_supported': bool(arrays['state__contacts_object_supported'][i+1])}
        predicate = push_predicate(baseline, obs, task['data']['success']['parameters'], int(contacts[i]),
                                   consecutive, settling=True)
        consecutive = predicate['consecutive_success_steps']
        if (consecutive >= STABLE_WINDOWS) != (i == steps-1):
            raise ValueError('Episode lacks a native success at its final transition')
    checked = {'accepted': True, 'native_success': True, 'complete_episode': True, 'rgb_valid': True,
               'finite': True, 'reason': 'success', 'rgb_frames_per_camera': steps + 1, 'predicate': predicate, 'steps': steps,
               'settle_steps': settle, 'keyboard_steps': keys, 'physics_steps': steps * substeps,
               'robot_object_contact_steps': int(contacts[-1]), 'goal_distance_m': predicate['final_distance_m']}
    if any(quality.get(k) != v for k, v in checked.items()):
        raise ValueError('Recorded success evidence differs from measured trajectory')
