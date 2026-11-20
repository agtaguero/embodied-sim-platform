"""Compare native action replay with the selected published source at the same action index."""
import argparse
import json
from pathlib import Path
import sys

import h5py
import numpy as np
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_manifest
from scripts.validation.audit_libero_source_replay import audit as audit_libero
from scripts.validation.frame_comparison import compare
from scripts.validation.validate_robocasa_registry_replay import audit as audit_registry
from scripts.validation.validate_robocasa_source_replay import audit as audit_robocasa


def audit(dataset):
    manifest = read_manifest(dataset)
    metadata, arrays = next(iter_episodes(dataset, manifest))
    provenance = metadata['provenance']
    fixed = manifest['execution']['official_source']
    source = fixed['source']
    key = provenance['source_episode']
    directory = Path(fixed['directory'])
    steps = metadata['T']
    fields = {}

    def aligned(name, platform, released):
        if len(released) < len(platform):
            raise ValueError(f'{name}: released sequence shorter than replay')
        for i, (p, r) in enumerate(zip(platform, released)):
            compare(fields, name, i, r, p)

    if source['benchmark_id'] == 'libero':
        readback = audit_libero(dataset)
        with h5py.File(directory/'trajectory.h5') as h:
            g = h['data'][key]
            total = len(g['actions'])
            aligned('action', arrays['command__environment_action'], g['actions'][:steps])
            aligned('pre_action_state', arrays['state__mujoco_flattened'][:-1], g['states'][:steps])
            for name, original in [('joint_pos','joint_states'),('gripper_qpos','gripper_states'),('eef_pos','ee_pos')]:
                if original in g['obs']:
                    aligned(name, arrays['obs__'+name][1:], g['obs'][original][:steps])
            for camera, original in [('agentview','agentview_rgb'),('robot0_eye_in_hand','eye_in_hand_rgb')]:
                aligned(camera, arrays['obs__rgb_'+camera][1:], g['obs'][original][:steps][:, ::-1])
            aligned('reward', arrays['rewards'], g['rewards'][:steps])
            aligned('episode_end', arrays['terminated'], g['dones'][:steps])
    elif source['benchmark_id'] == 'robocasa':
        is_registry = provenance['provider'] == 'robocasa_registry_source_replay'
        readback = (audit_registry if is_registry else audit_robocasa)(dataset)
        source_dir = directory/'data'
        raw = pq.read_table(source_dir/'data/chunk-000'/f'{key}.parquet', columns=['action'])['action'].combine_chunks()
        total = len(raw)
        if total != steps:
            raise ValueError('RoboCasa replay did not consume the full source sequence')
        aligned('action', arrays['command__source_lerobot_action'], raw.values.to_numpy(zero_copy_only=False).reshape(total,12))
        with np.load(source_dir/'extras'/key/'states.npz', allow_pickle=False) as saved:
            aligned('pre_action_state', arrays['state__mujoco_flattened'][:-1], saved['states'][:steps])
    else:
        raise ValueError('Expected an admitted LIBERO or RoboCasa source replay')
    if fields['action']['different_frames']:
        raise ValueError('Released commands differ from the admitted replay')
    return dict(scope='Published source action indices. State is pre-action; LIBERO observations are post-action, '
                      'camera rows oriented to top-left. Episode end and reward retain release labels.',
                source_episode=key, source_sha256=source['sha256'], dataset_sha256=manifest['sha256'],
                source_steps=total, platform_steps=steps, fields=fields, readback=readback)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    result = audit(args.dataset)
    atomic_json(args.report, result)
    print(json.dumps(dict(source_episode=result['source_episode'], frames=result['platform_steps'])))
