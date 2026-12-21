"""Instrument the pinned upstream RoboCasa open-loop playback of a selected public episode."""
import argparse
import gzip
import json
import os
from pathlib import Path
import sys
import tempfile

import numpy as np
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from local_platform.data_assets.dataset import atomic_json, iter_episodes, read_manifest
from local_platform.generation.robocasa_software_renderer import configure
from local_platform.generation.robocasa_shared.replay import replay_object_scratch, runtime_identity
from local_platform.generation.native import isolated_seed
from scripts.validation.frame_comparison import compare
from scripts.validation.resource_pool import diagnostic_lease


def comparison_summary(arrays, fields, steps):
    expected = {"state", "done", "success", "reward"}
    expected.update(key.removeprefix("obs__").removeprefix("rgb_")
                    for key in arrays if key.startswith("obs__"))
    if set(fields) != expected or any(row["frames"] != steps + (name != "reward")
                                      for name, row in fields.items()):
        raise ValueError("Incomplete native comparison field or frame coverage")
    differing = sorted(name for name, row in fields.items() if row["different_frames"])
    return {"compared_fields_exact": not differing, "differing_fields": differing}


def audit(dataset):
    manifest = read_manifest(dataset)
    metadata, arrays = next(iter_episodes(dataset, manifest))
    execution = manifest['execution']
    identity = runtime_identity(execution['runtime_root'])
    if identity != execution['robocasa_source_identity']:
        raise ValueError('Native sources differ from frozen replay')
    configure(execution['software_renderer'])
    for name in ('robosuite', 'robocasa'):
        sys.path.insert(0, identity[name]['source_path'])
    import robosuite
    import robocasa
    for module in (robosuite, robocasa):
        name = module.__name__
        if Path(module.__file__).resolve() != (Path(identity[name]['source_path'])/name/'__init__.py').resolve():
            raise ValueError('Native import differs from frozen source')
    with replay_object_scratch(execution['runtime_root']):
        return _compare_episode(manifest, metadata, arrays)


def _compare_episode(manifest, metadata, arrays):
    import robosuite
    import robocasa
    from robocasa.scripts.dataset_scripts.playback_dataset import playback_trajectory_with_env

    fixed = manifest['execution']['official_source']
    provenance = metadata['provenance']
    root = Path(fixed['directory'])/'data'
    key = provenance['source_episode']
    episode = root/'extras'/key
    with np.load(episode/'states.npz', allow_pickle=False) as saved:
        states = saved['states']
    raw = pq.read_table(root/'data/chunk-000'/f'{key}.parquet', columns=['action'])['action'].combine_chunks()
    raw = raw.values.to_numpy(zero_copy_only=False).reshape(len(raw), 12)
    commands = raw[:, [5, 6, 7, 8, 9, 10, 11, 0, 1, 2, 3, 4]]
    if not np.array_equal(commands, arrays['command__environment_action']):
        raise ValueError('Published native commands differ from the official source permutation')
    kwargs = json.loads((root/'extras/dataset_meta.json').read_text())['env_args']['env_kwargs']
    cameras = ['robot0_agentview_left','robot0_eye_in_hand']
    kwargs.update(has_renderer=False, has_offscreen_renderer=True, use_camera_obs=False,
                  camera_names=cameras, camera_heights=128, camera_widths=128, initialization_noise=None,
                  control_freq=20, horizon=len(commands)+1, ignore_done=True, seed=provenance['seed'])
    env = robosuite.make(**kwargs)
    step = env.step
    frame = 0
    fields = {}
    first_success = None

    def observe(obs, done):
        nonlocal first_success
        compare(fields, 'state', frame, env.sim.get_state().flatten(), arrays['state__mujoco_flattened'][frame])
        success = bool(env._check_success())
        compare(fields, 'success', frame, success, arrays['state__native_success'][frame])
        compare(fields, 'done', frame, done, arrays['state__native_done'][frame])
        if success and first_success is None:
            first_success = frame
        for key, value in obs.items():
            if 'obs__'+key in arrays:
                compare(fields, key, frame, value, arrays['obs__'+key][frame])
        for camera in cameras:
            rgb = env.sim.render(width=128, height=128, camera_name=camera)[::-1]
            compare(fields, camera, frame, rgb, arrays['obs__rgb_'+camera][frame])

    def observed_step(action):
        nonlocal frame
        if frame == 0:
            observe(env._get_observations(), False)
        obs, reward, done, info = step(action)
        compare(fields, 'reward', frame, reward, arrays['rewards'][frame])
        frame += 1
        observe(obs, done)
        return obs, reward, done, info

    env.step = observed_step
    try:
        with gzip.open(episode/'model.xml.gz', 'rt') as fp:
            model = fp.read()
        playback_trajectory_with_env(env, dict(states=states[0], model=model,
                                               ep_meta=(episode/'ep_meta.json').read_text()),
                                     states[:len(commands)], actions=commands)
        if frame != metadata['T']:
            raise ValueError('Official playback length differs from the published dataset')
        return dict(scope='Official playback_trajectory_with_env open-loop, recorded source initial state and seed; '
                          'native obs and reward returned at each step, two top-left RGB cameras.',
                    dataset_sha256=manifest['sha256'], source_sha256=fixed['source']['sha256'],
                    source_episode=key, seed=provenance['seed'], platform_steps=frame,
                    official_first_success_step=first_success, official_final_success=bool(env._check_success()),
                    robocasa_version=robocasa.__version__, fields=fields,
                    episode_sha256=metadata['sha256'], compared_episodes=1,
                    dataset_episodes=manifest['accepted_episodes'],
                    **comparison_summary(arrays, fields, frame))
    finally:
        env.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    if args.report.exists():
        parser.error('Use a new report path; existing comparison evidence is retained')
    with tempfile.TemporaryDirectory(dir=args.report.parent) as temp:
        with diagnostic_lease(Path(temp)/'capacity', 'robocasa-official-replay', mode='cpu_shared', cpu_threads=1) as lease:
            os.environ.update(lease.child_environment())
            manifest = read_manifest(args.dataset)
            metadata, _ = next(iter_episodes(args.dataset, manifest))
            with isolated_seed(metadata['provenance']['seed']):
                result = audit(args.dataset)
            result['candidate_rng_restored'] = True
            atomic_json(args.report, result)
