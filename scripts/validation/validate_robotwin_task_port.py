#!/usr/bin/env python3
"""Read-only audit of original Aloha source replay and measured engine results."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from local_platform.generation.dataset import iter_episodes, read_episode, read_manifest


def audit(directory, source_directory):
    dataset, source = read_manifest(directory), read_manifest(source_directory)
    if dataset['status'] != 'READY' or dataset.get('native_success_verified') is not True:
        raise ValueError('Audit requires a READY execution-verified dataset')
    source_entries = {entry['sha256']:entry for entry in source['episodes']}
    seen, records = set(), []
    for metadata, arrays in iter_episodes(directory):
        provenance, profile = metadata['provenance'], metadata['profile']
        sha = provenance['source_episode_sha256']
        if sha in seen:
            raise ValueError('Finite dataset replay repeated a source episode')
        seen.add(sha)
        entry = source_entries[sha]
        original, raw = read_episode(source_directory, entry['path'])
        if (provenance['source_dataset_sha256'] != source['sha256']
                or provenance['source_candidate_id'] != original['candidate_id']
                or metadata['source_family_id'] != original['source_family_id']
                or metadata['split'] != original['split']
                or metadata['T'] != original['T']):
            raise ValueError('Port changed its frozen source identity/family/split/length')
        backend = profile['backend_id']
        if backend not in {'mujoco', 'isaacsim'} or provenance['state_overwrites_after_initialization'] != 0:
            raise ValueError('Wrong engine or state overwrite during source replay')
        substeps = 8 if backend == 'mujoco' else 1
        if (profile['physics_substeps_per_source_drive'] != substeps
                or profile['physics_frequency_hz'] != 250*substeps):
            raise ValueError('Engine physics profile differs from its reviewed binding')
        if backend == 'isaacsim':
            if (provenance['active_physics_engine'] != 'physx' or provenance['render_physics_steps'] != 0
                    or provenance['initial_settle_physics_steps'] != 0
                    or provenance['max_measured_link_vs_original_fk_position_error_m'] > .0005
                    or provenance['max_measured_link_vs_original_fk_quaternion_error'] > .0005):
                raise ValueError('Isaac physics owner, initialization or original geometry checks failed')
            gains = provenance['measured_physx_pd_gains']
            for key, value in [('kp', 1000.), ('kd', 200.), ('force_limit', np.finfo(np.float32).max)]:
                if np.asarray(gains[key]).shape != (1, 38) or not np.allclose(gains[key], value, rtol=1e-5):
                    raise ValueError('Isaac actual native drive units/gains differ')
        for key in ('joint_drive_position','joint_drive_velocity','valid_substeps','gripper_normalized'):
            actual, expected = arrays['command__'+key],raw['command__'+key]
            if actual.dtype != expected.dtype or not np.array_equal(actual,expected):
                raise ValueError('Original source drive values/dtype changed: '+key)
        np.testing.assert_array_equal(arrays['command__source_feedforward_force'],raw['command__feedforward_force'])
        mask=arrays['command__valid_substeps']
        forces=arrays['command__target_passive_force']
        if forces.shape != (*mask.shape,substeps,38) or np.any(forces[~mask]) or not np.isfinite(forces).all():
            raise ValueError('Target passive-force evidence/padding invalid')
        steps=int(mask.sum())*substeps
        expected=np.r_[0,np.cumsum(mask.sum(axis=1))]*4_000_000
        np.testing.assert_array_equal(arrays['sim_time_ns'],expected)
        if metadata['quality']['physics_steps'] != steps:
            raise ValueError('Reported physical steps differ from source commands and solver frequency')
        errors={}
        for key in ('obs__joint_position','obs__joint_velocity','state__object_pose_world_wxyz','state__object_velocity_world'):
            actual, expected = arrays[key][0], raw[key][0]
            if key.endswith('_wxyz'):
                quat_error = np.minimum(abs(actual[..., 3:]-expected[..., 3:]).max(axis=-1),
                                        abs(actual[..., 3:]+expected[..., 3:]).max(axis=-1))
                errors[key] = max(float(abs(actual[..., :3]-expected[..., :3]).max()), float(quat_error.max()))
            else:
                errors[key]=float(abs(actual-expected).max())
            if errors[key]>2e-6:raise ValueError('Initial native source state changed: '+key)
        poses=arrays['state__object_pose_world_wxyz'][-1]
        grip=arrays['command__gripper_normalized'][mask][-1]
        if not (np.all(abs(poses[1,:3]-poses[0,:3]-[0,0,.05])<[.025,.025,.012]) and np.all(grip>.8)):
            raise ValueError('Final measured state fails original native task predicate')
        rgb=arrays['obs__rgb_head_camera']
        if rgb.shape != (metadata['T']+1,240,320,3) or rgb.dtype != np.uint8 or np.array_equal(rgb[0],rgb[-1]):
            raise ValueError('Real changing T+1 RGB missing')
        records.append({'episode_sha256':metadata['sha256'],'source_episode_sha256':sha,
                        'source_family_id':metadata['source_family_id'],'windows':metadata['T'],
                        'source_drives':int(mask.sum()),'physics_steps':steps,'rgb_frames':len(rgb),
                        'initial_state_max_abs_errors':errors,'backend_id':backend,
                        'renderer':provenance.get('actual_gl_renderer', provenance.get('camera'))})
    return {'status':'passed','dataset_sha256':dataset['sha256'],'source_dataset_sha256':source['sha256'],
            'accepted_episodes':len(records),'episodes':records,'gate_modified':False}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dataset',required=True,type=Path)
    parser.add_argument('--source',required=True,type=Path)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    if args.output.exists():parser.error('Audit output already exists')
    report=audit(args.dataset,args.source)
    args.output.write_text(json.dumps(report,sort_keys=True,indent=2)+'\n')
    print(json.dumps({'status':report['status'],'accepted_episodes':report['accepted_episodes']}))
