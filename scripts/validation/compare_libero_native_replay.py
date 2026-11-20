"""Compare one published LIBERO episode with direct upstream env.step playback."""
import argparse
import hashlib
from pathlib import Path
import os
import sys
import tempfile

import h5py
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_manifest
from local_platform.generation.libero_model_names import bind_recorded_model_names
from local_platform.generation.libero_shared.replay import relocate_model_assets
from local_platform.generation.libero_software_renderer import configure, inspect_current
from local_platform.generation.native import isolated_seed
from local_platform.runners.libero import _configure_source, native_task, resolve_task, source_identity, task_files
from scripts.validation.resource_pool import diagnostic_lease


from scripts.validation.frame_comparison import compare


def audit(dataset, temporary):
    manifest = read_manifest(dataset)
    execution = manifest['execution']
    source = execution['official_source']
    records = iter(iter_episodes(dataset, manifest))
    metadata, arrays = next(records)
    if next(records, None) is not None:
        raise ValueError('Expected one accepted episode')
    provenance = metadata['provenance']
    device = configure(execution['software_rendering'])
    identity = source_identity(execution['source_path'])
    if identity != execution['libero_source_identity']:
        raise ValueError('Changed LIBERO installation')
    _configure_source(temporary, identity['source_path'])
    import robosuite
    from libero.libero import benchmark
    from libero.libero.envs.env_wrapper import OffScreenRenderEnv

    task = resolve_task(metadata['task_id'])
    suite, index, _ = native_task(benchmark, task)
    bddl, _ = task_files(identity, suite, index, task)
    with h5py.File(Path(source['directory']) / 'trajectory.h5') as data:
        episode = data['data'][provenance['source_episode']]
        initial, actions, model = episode['states'][0], episode['actions'][:], episode.attrs['model_file']
    if isinstance(model, bytes):
        model = model.decode()
    if hashlib.sha256(model.encode()).hexdigest() != provenance['source_model_xml_sha256']:
        raise ValueError('Selected official episode model differs')
    model = relocate_model_assets(model, Path(identity['source_path']) / 'libero/libero/assets',
                                  Path(robosuite.__file__).parent / 'models/assets')
    if provenance['provider'] == 'libero_registry_source_replay':
        model, _ = bind_recorded_model_names(model, metadata['task_id'])
    if hashlib.sha256(model.encode()).hexdigest() != provenance['model_xml_sha256']:
        raise ValueError('Native model binding differs')
    env = OffScreenRenderEnv(bddl_file_name=str(bddl), control_freq=20, robots=['Panda'],
                             controller='OSC_POSE', initialization_noise=None, ignore_done=True,
                             horizon=len(actions)+1, camera_names=['agentview', 'robot0_eye_in_hand'],
                             camera_heights=128, camera_widths=128)
    fields = {}
    try:
        env.seed(int(provenance['seed']))
        env.reset()
        env.reset_from_xml_string(model)
        env.sim.reset()
        obs = env.regenerate_obs_from_state(initial)
        renderer = inspect_current(env, device)
        first_success = None
        final_success = False
        success_at_platform_end = None
        steps = metadata['T']
        if not np.array_equal(actions[:steps], arrays['command__environment_action']):
            raise ValueError('Source prefix differs from platform action sequence')
        for frame in range(len(actions) + 1):
            if frame <= steps:
                compare(fields, 'state', frame, env.get_sim_state(), arrays['state__mujoco_flattened'][frame])
                for name in ('joint_pos', 'joint_vel', 'eef_pos', 'eef_quat', 'gripper_qpos', 'gripper_qvel'):
                    if 'obs__'+name in arrays:
                        compare(fields, name, frame, obs['robot0_'+name], arrays['obs__'+name][frame])
                for camera in ('agentview', 'robot0_eye_in_hand'):
                    compare(fields, camera, frame, obs[camera+'_image'][::-1], arrays['obs__rgb_'+camera][frame])
            if frame == len(actions):
                break
            obs, reward, done, _ = env.step(actions[frame])
            final_success = bool(done)
            if frame + 1 == steps:
                success_at_platform_end = final_success
            if done and first_success is None:
                first_success = frame + 1
            if frame < steps:
                compare(fields, 'reward', frame, reward, arrays['rewards'][frame])
                compare(fields, 'success', frame, done, arrays['terminated'][frame])
        return dict(scope='Direct upstream env.step on released actions from the selected source state; '
                          'images converted to platform top-left convention. Frame 0 is the reset observation.',
                    dataset_sha256=manifest['sha256'], source_sha256=source['source']['sha256'],
                    seed=provenance['seed'], source_episode=provenance['source_episode'], renderer=renderer,
                    platform_steps=steps, source_steps=len(actions), official_first_success_step=first_success,
                    official_success_at_platform_end=success_at_platform_end,
                    official_final_success=final_success, fields=fields)
    finally:
        env.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=args.report.parent) as name:
        temporary = Path(name)
        with diagnostic_lease(temporary/'capacity', 'libero-official-replay', mode='cpu_shared', cpu_threads=1) as lease:
            os.environ.update(lease.child_environment())
            import torch
            from local_platform.native.cpu_resources import assigned_cpu_threads
            torch.set_num_threads(assigned_cpu_threads())
            manifest = read_manifest(args.dataset)
            metadata, _ = next(iter_episodes(args.dataset, manifest))
            with isolated_seed(metadata['provenance']['seed'], torch):
                result = audit(args.dataset, temporary)
            result['candidate_rng_restored'] = True
    atomic_json(args.report, result)


if __name__ == '__main__':
    main()
