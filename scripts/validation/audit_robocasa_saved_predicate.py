#!/usr/bin/env python3
"""Recompute native RoboCasa predicates from saved initial and final states.

This restores states for inspection. It does not replay actions or verify that
the recorded final state was reached by those actions.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.metadata
import json
import os
import platform
from pathlib import Path
import sys
import time

TASKS = {'PickPlaceCabinetToCounter', 'PickPlaceStoveToCounter', 'PickPlaceCounterToStove'}


def independent_predicate(env, task):
    """Use geometry IDs and explicit distances, without native success helpers."""
    import numpy as np
    if task not in TASKS:
        raise ValueError('Unsupported saved-state predicate')
    obj = env.objects['obj']
    target = env.counter if task == 'PickPlaceCabinetToCounter' else env.objects['container']
    object_geoms = {env.sim.model.geom_name2id(name) for name in obj.contact_geoms}
    target_geoms = {env.sim.model.geom_name2id(name) for name in target.contact_geoms}
    pairs = []
    for index in range(env.sim.data.ncon):
        contact = env.sim.data.contact[index]
        first, second = int(contact.geom1), int(contact.geom2)
        if ((first in object_geoms and second in target_geoms)
                or (second in object_geoms and first in target_geoms)):
            pairs.append([first, second])
    position = env.sim.data.body_xpos[env.obj_body_id['obj']]
    gripper = env.sim.data.site_xpos[env.robots[0].eef_site_id['right']]
    distance = float(np.linalg.norm(gripper-position))
    xy_distance = None
    if task != 'PickPlaceCabinetToCounter':
        container = env.sim.data.body_xpos[env.obj_body_id['container']]
        xy_distance = float(np.linalg.norm(position[:2]-container[:2]))
    success = bool(pairs) and distance > .25 and (xy_distance is None or xy_distance < .07)
    return dict(success=success, object_target_contact_pairs=pairs,
                gripper_object_distance_m=distance, object_container_xy_distance_m=xy_distance)


def audit(directory, *, max_episodes=32, max_wall_seconds=900):
    import numpy as np
    from local_platform.generation.dataset import read_manifest, iter_episodes
    from local_platform.generation.provider_registry import code_identity
    from local_platform.generation.robocasa_sources import read_model
    from local_platform.generation.robocasa_registry_sources import source_identity
    from local_platform.generation.source_replay_robocasa import runtime_identity

    if not 0 < max_episodes <= 32 or not 0 < max_wall_seconds <= 1800:
        raise ValueError('Saved-state audit exceeds its bounded scope')
    started = time.monotonic()
    manifest = read_manifest(directory)
    execution = manifest['execution']
    if (manifest['status'] != 'READY' or not manifest.get('native_success_verified')
            or execution['code_sha256'] != code_identity('robocasa_registry_source_replay')):
        raise ValueError('Audit requires the current provider and a READY native-success dataset')
    if (Path(sys.executable).absolute() != Path(execution['python']).absolute()
            or platform.python_version() != execution['python_version']
            or any(importlib.metadata.version(name) != version
                   for name, version in execution['versions'].items())):
        raise ValueError('Audit interpreter or installed packages differ from frozen execution')
    identity = runtime_identity(execution['runtime_root'])
    if identity != execution['robocasa_source_identity']:
        raise ValueError('Native sources differ from the frozen execution')
    fixed = execution['official_source']
    source = source_identity(fixed['source']['id'], execution['runtime_root'], fresh=True)
    if source != fixed:
        raise ValueError('Official source differs from the frozen execution')
    sys.path[:0] = [identity['robocasa']['source_path'], identity['robosuite']['source_path']]
    import robosuite
    import robocasa
    from robocasa.scripts.dataset_scripts.playback_dataset import reset_to
    for name, module in [('robocasa', robocasa), ('robosuite', robosuite)]:
        if Path(module.__file__).resolve() != (Path(identity[name]['source_path'])/name/'__init__.py').resolve():
            raise ValueError('Native imported module differs from frozen source')
    data = Path(source['directory'])/'data'
    kwargs = json.loads((data/'extras/dataset_meta.json').read_text())['env_args']['env_kwargs']
    task = kwargs['env_name']
    if task not in TASKS or task != source['source']['task_id']:
        raise ValueError('Unsupported saved-state task binding')
    selected_episodes = {item['key']: item for item in source['episodes']}
    rows = []
    for index, (metadata, arrays) in enumerate(iter_episodes(directory, manifest)):
        if index >= max_episodes:
            break
        if time.monotonic()-started >= max_wall_seconds:
            raise TimeoutError('Saved-state audit exhausted its wall-time budget')
        provenance = metadata['provenance']
        key = provenance['source_episode']
        if key not in selected_episodes:
            raise ValueError('Saved episode is absent from the fixed source index')
        selected = selected_episodes[key]
        episode = data/'extras'/key
        ep_raw = (episode/'ep_meta.json').read_bytes()
        ep_metadata = json.loads(ep_raw)
        model, _ = read_model(episode/'model.xml.gz')
        if (provenance['source_model_xml_sha256'] != hashlib.sha256(model.encode()).hexdigest()
                or provenance['source_sha256'] != source['source']['sha256']
                or provenance['source_id'] != source['source']['id']
                or provenance['provider'] != 'robocasa_registry_source_replay'
                or provenance['recipe_id'] != manifest['recipe_id']
                or provenance['generation_spec_sha256'] != manifest['plan_sha256']
                or provenance['bootstrap_assets_sha256'] != source['bootstrap_assets_sha256']
                or provenance['source_episode_metadata_sha256'] != hashlib.sha256(ep_raw).hexdigest()
                or selected['metadata_sha256'] != hashlib.sha256(ep_raw).hexdigest()
                or selected['fixture_refs'] != ep_metadata['fixture_refs']
                or metadata['T'] != selected['steps'] or metadata['task_id'] != task):
            raise ValueError('Saved episode source binding differs')
        with np.load(episode/'states.npz', allow_pickle=False) as original:
            if not np.array_equal(original['states'][0], arrays['state__mujoco_flattened'][0]):
                raise ValueError('Saved initial state differs from original source')
        settings = copy.deepcopy(kwargs)
        settings.update(has_renderer=False, has_offscreen_renderer=False, use_camera_obs=False,
                        initialization_noise=None, control_freq=20, horizon=metadata['T']+1,
                        ignore_done=True, seed=int(provenance['seed']))
        env = None
        try:
            env = robosuite.make(**settings)
            if env.sim is not None or env.load_model_on_init:
                raise ValueError('Unexpected bootstrap simulation')
            reset_to(env, dict(model=model, ep_meta=json.dumps(ep_metadata),
                              states=arrays['state__mujoco_flattened'][0]))
            references = {key: value.name for key, value in env.fixture_refs.items()}
            if references != ep_metadata['fixture_refs'] or references != provenance['fixture_refs']:
                raise ValueError('Saved native fixture binding differs')
            states = []
            for frame in [0, metadata['T']]:
                saved = arrays['state__mujoco_flattened'][frame]
                env.sim.set_state_from_flattened(saved)
                env.sim.forward()
                if not np.array_equal(env.sim.get_state().flatten(), saved):
                    raise ValueError('Forward changed saved physical state')
                measured = independent_predicate(env, task)
                native = bool(env._check_success())
                recorded = bool(arrays['state__native_success'][frame])
                if measured['success'] != native or native != recorded or native != (frame == metadata['T']):
                    raise ValueError('Independent/native/recorded predicate mismatch: '+key)
                states.append(dict(frame=frame, native_success=native, recorded_success=recorded,
                                   saved_state_forward_unchanged=True, **measured))
            rows.append(dict(candidate_id=metadata['candidate_id'], source_episode=key,
                             episode_sha256=metadata['sha256'], states=states))
        finally:
            if env is not None:
                env.close()
    if not rows:
        raise ValueError('Saved-state audit found no published episodes')
    complete = len(rows) == manifest['accepted_episodes']
    return dict(schema_version='robocasa-saved-predicate-audit.v2', status='passed' if complete else 'partial',
                dataset_sha256=manifest['sha256'], source_manifest_sha256=source['manifest_sha256'],
                provider_sha256=execution['code_sha256'], native_source_identity=identity,
                task_id=task, episodes=rows,
                interpreter=execution['python'], python_version=execution['python_version'],
                installed_versions=execution['versions'], all_published_episodes_checked=complete,
                seconds=time.monotonic()-started,
                scope='Saved initial/final states only; fresh MuJoCo forward, independent geometry contact/distance checks and original native predicate; no action replay or rendering')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset_directory', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--max-episodes', type=int, default=32)
    parser.add_argument('--max-wall-seconds', type=int, default=900)
    args = parser.parse_args()
    if args.report.exists():
        parser.error('Use a new report path; existing audit evidence is retained')
    os.environ['CUDA_VISIBLE_DEVICES'] = ''
    os.environ['MUJOCO_GL'] = 'egl'
    os.environ['LIBGL_ALWAYS_SOFTWARE'] = '1'
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from local_platform.generation.dataset import atomic_json
    result = audit(args.dataset_directory, max_episodes=args.max_episodes,
                   max_wall_seconds=args.max_wall_seconds)
    result['auditor_sha256'] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    atomic_json(args.report, result)
    print(json.dumps(dict(status=result['status'], episodes=len(result['episodes']),
                          all_published_episodes_checked=result['all_published_episodes_checked'])))


if __name__ == '__main__':
    main()
