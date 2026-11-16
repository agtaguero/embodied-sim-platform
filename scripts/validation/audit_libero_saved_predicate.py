#!/usr/bin/env python3
"""Recompute native LIBERO BDDL predicates on saved initial/final states.

No action replay, independently reimplemented geometry, camera, or renderer.
Original source/model/BDDL and current native execution bindings are rechecked.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import sys
import time
import traceback

ROOT = Path(__file__).resolve().parents[2]
PROVIDER = 'libero_registry_source_replay'
PHYSICS_FIELDS = ('qpos', 'qvel', 'act', 'ctrl', 'qacc_warmstart', 'mocap_pos', 'mocap_quat',
                  'qfrc_applied', 'xfrc_applied', 'userdata')


def forward_state_check(model, saved, forwarded):
    """Allow only native FREE/BALL quaternion normalisation within 8 float64 eps."""
    import numpy as np
    if (saved.shape != forwarded.shape or saved.dtype != np.float64 or forwarded.dtype != np.float64
            or not np.all(np.isfinite(saved)) or not np.all(np.isfinite(forwarded))):
        raise ValueError('Invalid saved/forwarded physical state arrays')
    epsilon = 8*np.finfo(np.float64).eps
    allowed = np.zeros(saved.shape, dtype=bool)
    changes = []; checked = 0
    for joint in range(model.njnt):
        kind = int(model.jnt_type[joint])
        if kind not in (0, 1):  # mjJNT_FREE / mjJNT_BALL only.
            continue
        start = 1+int(model.jnt_qposadr[joint])+(3 if kind == 0 else 0)
        end = start+4
        if start < 1 or end > 1+model.nq or end > len(saved):
            raise ValueError('Quaternion joint address escapes qpos')
        original, current = saved[start:end], forwarded[start:end]
        norm = float(np.linalg.norm(original)); checked += 1
        difference = float(np.max(np.abs(current-original)))
        if not abs(norm-1.) <= epsilon:
            raise ValueError('Saved quaternion norm is outside forward-rounding bound')
        expected = original/norm
        if difference > epsilon or not np.all(np.abs(current-expected) <= epsilon):
            raise ValueError('Forward quaternion change is not bounded native normalisation')
        allowed[start:end] = True
        if not np.array_equal(original, current):
            changes.append(dict(joint_index=joint, joint_type='free' if kind == 0 else 'ball',
                                flattened_slots=list(range(start,end)), original_norm=norm,
                                original=original.tolist(), forwarded=current.tolist(), max_abs_change=difference))
    if not np.array_equal(saved[~allowed], forwarded[~allowed]):
        raise ValueError('Forward changed non-quaternion saved physical state')
    return dict(saved_state_sha256=hashlib.sha256(np.ascontiguousarray(saved).tobytes()).hexdigest(),
                forwarded_state_sha256=hashlib.sha256(np.ascontiguousarray(forwarded).tobytes()).hexdigest(),
                forward_state_bytes_unchanged=bool(np.array_equal(saved,forwarded)),
                non_quaternion_state_unchanged=True, quaternion_rounding_bound=epsilon,
                checked_quaternion_groups=checked, quaternion_normalization_changes=changes,
                forward_max_abs_change=float(np.max(np.abs(forwarded-saved))))


def verify_original_initial_state(env, original, recorded):
    """Prove saved initialization is the exact native forward of the raw source.

    Source bytes are never normalised by this auditor. The only permitted
    original-to-recorded difference is the same bounded FREE/BALL normalisation.
    """
    import numpy as np
    comparison = forward_state_check(env.sim.model, original, recorded)
    env.set_state(original)
    if not np.array_equal(env.sim.get_state().flatten(), original):
        raise ValueError('Original source initial state did not restore exactly')
    controls = {name: np.array(getattr(env.sim.data,name),copy=True) for name in PHYSICS_FIELDS
                if name not in ('qpos','qacc_warmstart') and hasattr(env.sim.data,name)}
    env.sim.forward()
    if not np.array_equal(env.sim.get_state().flatten(), recorded):
        raise ValueError('Native source initialization does not exactly reproduce recorded initial state')
    if any(not np.array_equal(getattr(env.sim.data,name),value) for name,value in controls.items()):
        raise ValueError('Source initial forward changed physical state or controls outside quaternion slots')
    return dict(native_forward_matches_recorded_initial=True, **comparison)


def inspect_state(env, saved):
    import numpy as np
    env.set_state(saved)
    if not np.array_equal(env.sim.get_state().flatten(), saved):
        raise ValueError('State restore differs from exact saved physical state')
    before_forward = {name: np.array(getattr(env.sim.data, name), copy=True)
                      for name in PHYSICS_FIELDS if name not in ('qpos', 'qacc_warmstart') and hasattr(env.sim.data, name)}
    solver_before = np.array(getattr(env.sim.data, 'qacc_warmstart', []), dtype=np.float64, copy=True)
    env.sim.forward()
    solver_after = np.array(getattr(env.sim.data, 'qacc_warmstart', []), dtype=np.float64, copy=True)
    forwarded = env.sim.get_state().flatten().copy()
    forward_report = forward_state_check(env.sim.model, saved, forwarded)
    forward_field_changes = {name:dict(max_abs_change=float(np.max(np.abs(getattr(env.sim.data,name)-value))),
                                     before=value.reshape(-1)[:16].tolist(),
                                     after=np.asarray(getattr(env.sim.data,name)).reshape(-1)[:16].tolist())
                             for name,value in before_forward.items()
                             if not np.array_equal(getattr(env.sim.data,name),value)}
    if forward_field_changes:
        raise ValueError('Forward changed physical state or controls outside quaternion slots: '+json.dumps(forward_field_changes))
    before = {name: np.array(getattr(env.sim.data, name), copy=True)
              for name in PHYSICS_FIELDS if hasattr(env.sim.data, name)}
    # Fixed native metadata refresh (e.g. visual switches), with exact invariance
    # relative to forwarded state. No integration/observation-regeneration call.
    env._post_process()
    goals = list(env.env.parsed_problem['goal_state'])
    values = [bool(env.env._eval_predicate(goal)) for goal in goals]
    success = bool(env.check_success())
    if not goals or success != all(values):
        raise ValueError('Native BDDL conjunction differs from per-goal predicates')
    if (not np.array_equal(env.sim.get_state().flatten(), forwarded)
            or any(not np.array_equal(getattr(env.sim.data, name), value) for name, value in before.items())):
        raise ValueError('Native post-process/predicate changed saved physical state or controls')
    assert_no_renderer(env)
    return dict(native_success=success, goals=[dict(predicate=goal, satisfied=value)
                                               for goal, value in zip(goals, values)],
                metadata_refresh_state_unchanged=True, controls_unchanged=True, renderer_created=False,
                forward_recomputed_solver_cache=dict(field='qacc_warmstart',
                    before_sha256=hashlib.sha256(solver_before.tobytes()).hexdigest(),
                    after_sha256=hashlib.sha256(solver_after.tobytes()).hexdigest(),
                    max_abs_change=float(np.max(np.abs(solver_after-solver_before))) if solver_before.size else 0.),
                **forward_report)


def assert_no_renderer(env):
    if (env.env.has_renderer or env.env.has_offscreen_renderer or env.env.use_camera_obs
            or env.sim._render_context_offscreen is not None or getattr(env.env, 'viewer', None) is not None):
        raise ValueError('Saved predicate audit must not create any renderer or camera observation')


def verify_current_proprio(env, arrays, frame):
    """Compare saved Panda sensors with their fixed native sampling expressions."""
    import numpy as np
    if len(env.env.robots) != 1:
        raise ValueError('LIBERO saved proprio audit requires exactly one Panda')
    robot, data = env.env.robots[0], env.sim.data
    expected = {
        'joint_pos': np.asarray([data.qpos[x] for x in robot._ref_joint_pos_indexes]),
        'joint_vel': np.asarray([data.qvel[x] for x in robot._ref_joint_vel_indexes]),
        'eef_pos': np.asarray(data.site_xpos[robot.eef_site_id]),
        'eef_quat': np.asarray(data.get_body_xquat(robot.robot_model.eef_name))[[1, 2, 3, 0]],
        'gripper_qpos': np.asarray([data.qpos[x] for x in robot._ref_gripper_joint_pos_indexes]),
        'gripper_qvel': np.asarray([data.qvel[x] for x in robot._ref_gripper_joint_vel_indexes]),
    }
    for name, current in expected.items():
        key = 'obs__'+name
        if key not in arrays:
            raise ValueError('Saved current-state proprio field is missing: '+key)
        recorded = arrays[key][frame]
        if recorded.dtype != current.dtype or not np.array_equal(recorded, current):
            raise ValueError('Saved proprio differs from fresh native state: '+key)
    return dict(fields=sorted(expected), dtype_and_values_exact=True)


def check_execution(execution, provider=PROVIDER):
    from local_platform.generation.provider_registry import code_identity
    if provider not in ('libero_source_replay', 'libero_suite_source_replay', PROVIDER):
        raise ValueError('Saved predicate audit only supports fixed LIBERO replay providers')
    if execution['code_sha256'] != code_identity(provider):
        raise ValueError('Current provider differs from saved execution')
    if (Path(sys.executable).absolute() != Path(execution['python']).absolute()
            or platform.python_version() != execution['python_version']
            or any(importlib.metadata.version(name) != version for name, version in execution['versions'].items())):
        raise ValueError('Audit interpreter or packages differ from frozen execution')


def source_binding(source_id, runtime_root):
    """Select only the provider that owns this fixed official LIBERO source."""
    from local_platform.generation import source_replay, libero_registry_sources
    from local_platform.generation.source_replay_libero_suites import source as libero_suite_sources
    readers = [('libero_source_replay', source_replay),
               ('libero_suite_source_replay', libero_suite_sources),
               (PROVIDER, libero_registry_sources)]
    matches = [(provider, module) for provider, module in readers
               if any(source['id'] == source_id and source['benchmark_id'] == 'libero'
                      for source in module.definitions())]
    if len(matches) != 1:
        raise ValueError('Official LIBERO source must have exactly one provider owner')
    provider, module = matches[0]
    return provider, module.source_identity(source_id, runtime_root, fresh=True)


def audit(directory, runtime_directory, *, max_episodes=32, max_wall_seconds=900):
    import numpy as np
    from local_platform.data_assets.dataset import iter_episodes, read_manifest
    from local_platform.runners.libero import source_identity as native_identity, _configure_source, resolve_task, native_task, task_files
    from local_platform.generation.libero_shared.replay import relocate_model_assets
    if type(max_episodes) is not int or not 0 < max_episodes <= 32 or not 0 < max_wall_seconds <= 900:
        raise ValueError('Saved predicate audit exceeds bounded scope')
    started = time.monotonic()
    manifest = read_manifest(directory)
    if manifest['status'] != 'READY' or manifest.get('native_success_verified') is not True:
        raise ValueError('Audit requires a READY current-native-success dataset')
    execution = manifest['execution']
    fixed = execution['official_source']
    provider, source = source_binding(fixed['source']['id'], execution['runtime_root'])
    check_execution(execution, provider)
    if source != fixed:
        raise ValueError('Official source differs from frozen execution')
    native = native_identity(execution['source_path'])
    if native != execution['libero_source_identity']:
        raise ValueError('Native LIBERO source/assets differ from frozen execution')
    task = resolve_task(source['source']['task_id'])
    config = _configure_source(Path(runtime_directory), native['source_path'])
    import h5py
    import torch
    import robosuite
    import libero.libero as native_libero
    from libero.libero import benchmark
    from libero.libero.envs.env_wrapper import ControlEnv
    if (Path(native_libero.config_file).resolve() != config.resolve()
            or Path(native_libero.__file__).resolve() != (Path(native['source_path'])/'libero/libero/__init__.py').resolve()
            or Path(robosuite.__file__).resolve() != Path(importlib.metadata.distribution('robosuite').locate_file('robosuite/__init__.py')).resolve()):
        raise ValueError('Imported native modules/config differ from fixed runtime')
    from local_platform.native.cpu_resources import assigned_cpu_threads
    torch.set_num_threads(assigned_cpu_threads())
    if torch.cuda.device_count() != 0:
        raise ValueError('Saved predicate audit must not expose CUDA devices')
    suite, index, _ = native_task(benchmark, task)
    bddl, _ = task_files(native, suite, index, task)
    selected = {row['key']: row for row in source['episodes']}
    rows, seen = [], set()
    with h5py.File(Path(source['directory'])/'trajectory.h5', 'r') as original:
        for index, (metadata, arrays) in enumerate(iter_episodes(directory, manifest)):
            if index >= max_episodes:
                break
            if time.monotonic()-started >= max_wall_seconds:
                raise TimeoutError('Saved predicate audit exhausted wall-time budget')
            provenance = metadata['provenance']; key = provenance['source_episode']
            if (key not in selected or key in seen or metadata['task_id'] != task['id']
                    or provenance['provider'] != provider or provenance['source_id'] != source['source']['id']
                    or provenance['source_sha256'] != source['source']['sha256']
                    or provenance['bddl_sha256'] != task['bddl_sha256']
                    or provenance['recipe_id'] != manifest['recipe_id']
                    or provenance['generation_spec_sha256'] != manifest['plan_sha256']
                    or metadata['quality'].get('native_success') is not True
                    or metadata['quality'].get('initial_state_success') is not False):
                raise ValueError('Saved episode task/source/native-success binding differs')
            seen.add(key)
            group = original['data'][key]
            original_initial = np.asarray(group['states'][0])
            steps = metadata['T']
            if (len(arrays['state__mujoco_flattened']) != steps+1 or len(arrays['terminated']) != steps
                    or not arrays['terminated'][-1] or np.any(arrays['terminated'][:-1]) or np.any(arrays['truncated'])):
                raise ValueError('Saved terminal success does not match complete first-success trajectory')
            model = group.attrs['model_file']
            if isinstance(model, bytes):
                model = model.decode()
            if hashlib.sha256(model.encode()).hexdigest() != provenance['source_model_xml_sha256']:
                raise ValueError('Original model XML differs from saved provenance')
            model = relocate_model_assets(model, Path(native['source_path'])/'libero/libero/assets',
                                          Path(robosuite.__file__).parent/'models/assets')
            if hashlib.sha256(model.encode()).hexdigest() != provenance['model_xml_sha256']:
                raise ValueError('Relocated model XML differs from execution provenance')
            env = None
            try:
                env = ControlEnv(bddl_file_name=str(bddl), robots=['Panda'], controller='OSC_POSE',
                                 control_freq=20, initialization_noise=None, ignore_done=True, horizon=steps+1,
                                 use_camera_obs=False, has_offscreen_renderer=False, has_renderer=False)
                assert_no_renderer(env)
                env.seed(int(provenance['seed']))
                env.reset_from_xml_string(model)
                env.sim.reset()
                assert_no_renderer(env)
                initialization = verify_original_initial_state(env, original_initial, arrays['state__mujoco_flattened'][0])
                states = []
                for frame in (0, steps):
                    try:
                        measured = inspect_state(env, arrays['state__mujoco_flattened'][frame])
                    except ValueError as exc:
                        raise ValueError(f'{key} frame {frame}: {exc}') from exc
                    if measured['native_success'] != (frame == steps):
                        raise ValueError(f'Saved initial/final native predicate mismatch: {key} frame {frame}')
                    proprio = verify_current_proprio(env, arrays, frame)
                    states.append(dict(frame=frame, current_proprio=proprio, **measured))
                rows.append(dict(candidate_id=metadata['candidate_id'], source_episode=key,
                                 episode_sha256=metadata['sha256'], source_initialization=initialization, states=states))
            finally:
                if env is not None:
                    env.close()
    if not rows:
        raise ValueError('Saved predicate audit found no published episodes')
    complete = len(rows) == manifest['accepted_episodes']
    return dict(schema_version='libero-saved-predicate-audit.v1', status='passed' if complete else 'partial',
                task_id=task['id'], dataset_sha256=manifest['sha256'], source_manifest_sha256=source['manifest_sha256'],
                source_sha256=source['source']['sha256'], bddl_sha256=task['bddl_sha256'],
                provider=provider, provider_sha256=execution['code_sha256'], native_source_identity=native,
                interpreter=execution['python'], python_version=execution['python_version'], installed_versions=execution['versions'],
                episodes=rows, all_published_episodes_checked=complete, cuda_device_count=0, renderer_created=False,
                seconds=time.monotonic()-started,
                scope='Native BDDL predicates recomputed on saved initial/final states after fresh forward (only <=8eps FREE/BALL quaternion normalisation allowed) and bitwise-state-preserving metadata refresh; no independently implemented geometry, no action replay, no rendering.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('dataset_directory', type=Path)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--max-episodes', type=int, default=32)
    parser.add_argument('--max-wall-seconds', type=int, default=900)
    parser.add_argument('--cpu-threads',type=int,help='Optional per-task CPU budget; default follows the pool')
    args = parser.parse_args()
    runtime_directory = args.report.with_suffix('').with_name(args.report.stem+'-runtime')
    if args.report.exists() or runtime_directory.exists():
        parser.error('Use a new report/runtime path; existing evidence is retained')
    sys.path.insert(0, str(ROOT))
    from local_platform.data_assets.dataset import atomic_json
    from scripts.validation.resource_pool import diagnostic_lease
    try:
        with diagnostic_lease(runtime_directory/'capacity', 'libero_saved_predicate', mode='cpu_shared',
                              cpu_threads=args.cpu_threads) as lease:
            os.environ.update(lease.child_environment())
            os.environ.update(MUJOCO_GL='disable', LIBGL_ALWAYS_SOFTWARE='1', PYOPENGL_PLATFORM='egl')
            result = audit(args.dataset_directory, runtime_directory, max_episodes=args.max_episodes,
                           max_wall_seconds=args.max_wall_seconds)
    except Exception as exc:
        result = dict(schema_version='libero-saved-predicate-audit.v1', status='failed',
                      error=str(exc), exception_type=type(exc).__name__, traceback=traceback.format_exc(),
                      dataset_directory=str(args.dataset_directory))
        atomic_json(args.report, dict(result, auditor_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))
        print(json.dumps(result), flush=True)
        raise SystemExit(1)
    atomic_json(args.report, dict(result, auditor_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest()))
    print(json.dumps(dict(status=result['status'], episodes=len(result['episodes']),
                          all_published_episodes_checked=result['all_published_episodes_checked'])), flush=True)


if __name__ == '__main__':
    main()
