"""Compare published replay fields to a separate invocation of ManiSkill 3.0.1."""
import argparse
import json
import os
from pathlib import Path
import sys
import tempfile

import h5py
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_manifest
from local_platform.generation.native import isolated_seed
from local_platform.generation.maniskill_public_sources import recipes, source_identity
from local_platform.native.cpu_resources import assigned_cpu_threads, available_slots
from local_platform.runners.maniskill import _enable_gpu_physics
from scripts.validation.frame_comparison import compare
from scripts.validation.resource_pool import diagnostic_lease


def audit(dataset, directory, *, published_batch=False):
    manifest = read_manifest(dataset)
    metadata, arrays = next(iter_episodes(dataset, manifest))
    execution = manifest['execution']
    source = execution['official_source']
    if source_identity(source['source']['id'], execution['runtime_root'], fresh=True) != source:
        raise ValueError('Public source differs from the admitted job')
    provenance = metadata['provenance']
    preset = provenance['replay_preset']
    os.environ['MS_ASSET_DIR'] = execution['asset_root']
    os.environ.setdefault('MPLCONFIGDIR', str(Path(execution['cache_root'])/'matplotlib'))
    import torch
    from mani_skill.trajectory.replay_trajectory import Args, main
    torch.set_num_threads(assigned_cpu_threads())
    if preset['sim_backend'] == 'physx_cuda':
        _enable_gpu_physics(Path(execution['asset_root']))
    root = Path(source['directory'])
    original = json.loads((root/'trajectory.json').read_text())
    episodes = original['episodes']
    selected_index = next(i for i, e in enumerate(episodes) if 'traj_'+str(e['episode_id']) == provenance['source_episode'])
    selected = episodes[selected_index]
    width = preset['reference_num_envs'] if published_batch else 1
    first = selected_index // width * width
    selected_batch = episodes[first:first+width]
    traj = directory/'reference.h5'
    aliases = source['source'].get('state_actor_aliases', {})
    if provenance.get('source_state_actor_aliases', {}) != aliases:
        raise ValueError('Recorded source actor mapping differs from the release binding')
    if aliases:
        with h5py.File(root/'trajectory.h5', 'r') as raw, h5py.File(traj, 'x') as adapted:
            for ep in selected_batch:
                key = 'traj_'+str(ep['episode_id'])
                raw.copy(key, adapted)
                actors = adapted[key+'/env_states/actors']
                for old, new in aliases.items():
                    actors.move(old, new)
                    np.testing.assert_array_equal(actors[new][:], raw[key+'/env_states/actors/'+old][:])
    else:
        traj.symlink_to(root/'trajectory.h5')
    traj.with_suffix('.json').write_text(json.dumps(dict(original, episodes=selected_batch)))
    args = Args(str(traj), sim_backend=preset['sim_backend'], obs_mode=preset['obs_mode'], num_envs=width,
                save_traj=True, record_rewards=True, use_env_states=preset['use_env_states'],
                use_first_env_state=not preset['use_env_states'],
                target_control_mode=preset['control_mode'] if preset['kind']=='il' else None)
    with isolated_seed(provenance['seed'], torch):
        main(args)
    output, = directory.glob('reference.*.h5')
    output_meta = json.loads(output.with_suffix('.json').read_text())
    accepted = [e for e in output_meta['episodes'] if e['episode_seed'] == selected['episode_seed']]
    if len(accepted) != 1:
        raise ValueError(f'Independent upstream run saved {len(accepted)} episodes for source seed {selected["episode_seed"]}')
    fields = {}
    visited = set()

    def check(name, reference, platform, *, first_index=0):
        visited.add(name)
        for i, (r, p) in enumerate(zip(reference, platform)):
            compare(fields, name, i+first_index, r, p)
        if len(reference) != len(platform):
            common = min(len(reference), len(platform))
            unmatched = abs(len(reference)-len(platform))
            summary = fields.setdefault(name, {'frames': 0, 'different_frames': 0})
            summary.update(reference_frames=len(reference), platform_frames=len(platform),
                           unmatched_frames=unmatched, first_unmatched_frame=first_index+common,
                           extra_frames_in='reference' if len(reference)>len(platform) else 'platform')
            summary['different_frames'] += unmatched
            summary.setdefault('first_frame', first_index+common)

    with h5py.File(output, 'r') as h:
        g = h['traj_'+str(accepted[0]['episode_id'])]
        for key in ('success','terminated','truncated'):
            name = 'state__native_'+key
            check(name, g[key][:], arrays[name][1:], first_index=1)
        check('command__environment_action', g['actions'][:], arrays['command__environment_action'])
        check('rewards', g['rewards'][:], arrays['rewards'])
        actor_names = metadata['profile']['state_actor_order']
        if actor_names:
            if actor_names != sorted(g['env_states/actors']):
                raise ValueError('Recorded actor order differs')
            packed = np.stack([g['env_states/actors/'+name][:] for name in actor_names], axis=1)
            check('state__actors_packed', packed, arrays['state__actors_packed'])

        def visit(path, obj):
            if not isinstance(obj, h5py.Dataset):
                return
            parts = path.split('/')
            if parts[0] == 'env_states':
                if actor_names and parts[1] == 'actors':
                    return
                name = 'state__'+'_'.join(parts[1:])
            elif parts[0] == 'obs':
                if len(parts) == 1:
                    name = 'obs__policy_state'
                elif parts[1] == 'sensor_data':
                    name = 'obs__'+parts[3]+'_'+parts[2]
                else:
                    name = 'obs__'+'_'.join(parts[1:])
            else:
                return
            check(name, obj[:], arrays[name])
        g.visititems(visit)
        reference_steps = len(g['actions'])
        final_success = bool(g['success'][-1])
    unchecked = set(arrays) - visited - {'sim_time_ns','terminated','truncated'}
    if unchecked:
        raise ValueError('Fields missing in independent official replay: '+', '.join(sorted(unchecked)))
    return dict(scope='Separate official replay_trajectory.main and RecordEpisode; fields of the selected source episode.',
                official_final_success=final_success, dataset_sha256=manifest['sha256'], source_episode=provenance['source_episode'],
                seed=provenance['seed'], reference_num_envs=width, published_script_num_envs=preset['reference_num_envs'],
                source_batch_start=first, source_batch_size=len(selected_batch),
                source_seed=selected['episode_seed'], source_state_actor_aliases=aliases,
                steps=metadata['T'], official_steps=reference_steps, fields=fields)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('report', type=Path)
    parser.add_argument('--gpu', required=True)
    parser.add_argument('--published-batch', action='store_true',
                        help='Use the source episode’s contiguous batch and the official IL script width')
    args = parser.parse_args()
    recipe_id = read_manifest(args.dataset)['recipe_id']
    preset = next(r['replay_preset'] for r, _ in recipes() if r['id'] == recipe_id)
    processes = preset['reference_num_envs'] if args.published_batch and preset['sim_backend'] == 'physx_cpu' else 1
    if processes > available_slots():
        raise RuntimeError(f'The official CPU batch needs {processes} workers in this invocation')
    with tempfile.TemporaryDirectory(dir=args.report.parent) as name:
        temp = Path(name)
        with diagnostic_lease(temp/'capacity', 'maniskill-official-replay', mode='gpu', gpu=args.gpu, cpu_threads=processes) as lease:
            os.environ.update(lease.child_environment())
            from local_platform.native.allocated_resources import configure_worker
            configure_worker('sapien')
            if processes > 1:
                for variable in ('SIM_PLATFORM_CPU_SLOTS', 'SIM_PLATFORM_CPU_THREADS', 'OMP_NUM_THREADS',
                                 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'NUMEXPR_NUM_THREADS', 'LP_NUM_THREADS'):
                    os.environ[variable] = '1'
            if args.published_batch:
                import multiprocessing
                multiprocessing.set_start_method('spawn')
            atomic_json(args.report, audit(args.dataset, temp, published_batch=args.published_batch))
