#!/usr/bin/env python3
"""Read an unpacked keyboard or external-input PickCube capture without starting the simulator."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from local_platform.data_assets.dataset import iter_episodes, read_manifest, source_fingerprint
from scripts.validation.audit_native_capture import matrix


def readback(directory):
    manifest = read_manifest(directory)
    if manifest['recipe_id'] != 'maniskill.PickCube-v1.capture.v1' or manifest['accepted_episodes'] != 1:
        raise ValueError('Expected a single published PickCube demonstration')
    if 'recording_sha256' not in manifest:
        raise ValueError('This archive does not contain the live recording digest required for this audit')
    metadata, arrays = next(iter_episodes(directory, manifest))
    profile, provenance, quality = metadata['profile'], metadata['provenance'], metadata['quality']
    if (source_fingerprint(metadata, arrays) != manifest['recording_sha256']
            or manifest['seed'] != provenance['seed'] or manifest['capture_id'] != provenance['capture_id']):
        raise ValueError('Downloaded episode differs from the live worker recording or reset')
    raw = profile['raw_observation_fields']
    states = profile['native_state_fields']
    if set(raw.values()) != {k for k in arrays if k.startswith('obs__')} or not set(states.values()) <= arrays.keys():
        raise ValueError('Raw observation or native state field mapping is incomplete')
    if (manifest['quality_origin'] != 'native_teleoperation' or provenance['task_expert_executed']
            or provenance['reset_count'] != 1 or metadata['split'] != manifest['split']):
        raise ValueError('Unexpected capture provenance')
    steps = metadata['T']
    dt = 1 / profile['control_frequency_hz']
    np.testing.assert_allclose(np.diff(arrays['sim_time_ns']), dt * 1e9, atol=1, rtol=0)
    rotations = np.stack([matrix(q) for q in arrays['state__controller_root_pose_world_wxyz'][:-1, 3:]])
    velocities = arrays['command__device_velocity_world_m_s']
    deltas = np.einsum('tji,tj->ti', rotations, velocities) * (dt / .1)
    env_actions = np.column_stack((deltas, arrays['command__device_gripper_normalized']))
    np.testing.assert_allclose(arrays['command__environment_action'], env_actions, rtol=0, atol=2e-6)
    np.testing.assert_array_equal(arrays['state__elapsed_steps'], np.arange(steps + 1))
    for key, expected in provenance['initial_rgb_sha256'].items():
        if hashlib.sha256(arrays[key][0].tobytes()).hexdigest() != expected:
            raise ValueError('Initial camera differs from the seeded reset')
    for field in ('position', 'velocity'):
        target = 'drive_' + field + '_target'
        np.testing.assert_array_equal(arrays['command__' + target], arrays['state__' + target][1:])
    grasped = arrays['state__is_grasped']
    np.testing.assert_array_equal(arrays[raw['extra/is_grasped']], grasped)
    position = arrays['state__object_pose_world_wxyz'][:, :3]
    goal = arrays['state__goal_pose_world_wxyz'][:, :3]
    distance = np.linalg.norm(position - goal, axis=1)
    arm_speed = np.max(np.abs(arrays[raw['agent/qvel']][:, :-2]), axis=1)
    placed = distance <= profile['goal_threshold_m']
    static = arm_speed <= profile['robot_static_threshold_rad_s']
    for name, measured in [('is_obj_placed', placed), ('is_robot_static', static), ('success', placed & static)]:
        np.testing.assert_array_equal(arrays['state__' + name], measured)
    if (placed & static)[0] or not (placed & static)[-1] or not quality['native_success']:
        raise ValueError('PickCube initial or final native success disagrees with measurements')
    lifts = position[grasped, 2] - position[0, 2]
    return {'dataset_id': manifest['id'], 'seed': provenance['seed'], 'recording_sha256': manifest['recording_sha256'],
            'steps': steps, 'observations': steps + 1, 'raw_observation_fields': len(raw), 'native_state_fields': len(states),
            'grasped_frames': int(np.count_nonzero(grasped)), 'peak_grasped_lift_m': float(lifts.max(initial=0.)),
            'final_distance_m': float(distance[-1]), 'final_arm_speed_rad_s': float(arm_speed[-1])}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path, help='unpacked directory containing manifest.json')
    print(json.dumps(readback(parser.parse_args().dataset), indent=2))
