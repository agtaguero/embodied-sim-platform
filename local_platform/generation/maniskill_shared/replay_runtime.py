"""Shared replay failure, state and command recording contracts.

PushT goal/reward-history and RollBall initial-state semantics remain in their
task adapters. Raw commands are recorded before the native controller acts.
"""

from local_platform.native.cpu_resources import assigned_cpu_threads
from copy import deepcopy
import importlib
import importlib.metadata
import os
from pathlib import Path

import numpy as np
from ..native import CandidateStop, EpisodeBuffer, array, scalar, generation_loop
from ..source_replay import selected_episode

class StructuralReplayError(RuntimeError):
    """A recorded execution error stops this provider's entire native batch."""

def fail_fast_loop(spec, output_dir, emit, candidate, *, torch=None, label="ManiSkill", loop=generation_loop):
    def checked_emit(kind, **fields):
        emit(kind, **fields)
        # generation_loop emits after its exception handler. Raising here keeps
        # the real rejected ledger entry and fails the worker before candidate2.
        if kind == 'candidate' and fields.get('reason') == 'native_execution_error':
            raise StructuralReplayError(f'{label} replay stopped after native_execution_error: '
                                        + fields.get('detail', ''))
    return loop(spec, output_dir, checked_emit, candidate, torch=torch)

def checked_state(state, layout, label="ManiSkill"):
    if set(state) != {'actors', 'articulations'}:
        raise ValueError(f'{label} replay native full state categories differ')
    leaves = {category + '/' + key: array(value)
              for category, values in state.items() for key, value in values.items()}
    if set(leaves) != set(layout):
        raise ValueError(f'{label} replay native full state fields differ')
    if any(value.shape != (1, layout[key]) or value.dtype != np.float32 for key, value in leaves.items()):
        raise ValueError(f'{label} replay native full state requires singleton float32 batch')
    return leaves

def run_episode(env, actions, initial, episode, buffer, *, capture, layout, horizon, action_dimension, mode, label, state_checks=None):
    native = env.unwrapped
    source_state = checked_state(initial, layout)
    env.reset(seed=episode['seed'])
    reset_state = checked_state(native.get_state_dict(), layout)
    before = state_checks.before_restore(native, reset_state, source_state) if state_checks else None
    # Restore the recorded randomized goal along with cube, table and Panda.
    # Native reset may generate a different goal; never recompute or snap it.
    native.set_state_dict(initial)  # The only state restoration in this candidate.
    task_metrics = state_checks.after_restore(native, before) if state_checks else {}
    restored = checked_state(native.get_state_dict(), layout)
    max_error = max(float(np.max(np.abs(restored[key] - source_state[key]))) for key in layout)
    if max_error > 1e-6:
        raise ValueError(f'{label} native initial state differs after restoration: ' + str(max_error))
    obs = native.get_obs()
    if bool(scalar(native.evaluate()['success'])):
        raise CandidateStop('initial_state_success')
    buffer.reset(capture(env, obs))
    out_of_range, rotation_projected = 0, 0
    for raw in actions:
        buffer.check()
        if buffer.steps >= horizon:
            raise CandidateStop('native_horizon')
        command = array(raw)
        if command.dtype != np.float32 or command.shape != (action_dimension,):
            raise ValueError(f'{label} replay command requires exact float32 {action_dimension}D source values')
        recorded = command.copy()
        # Metric only. Native controllers alone clip/scale seven joint deltas and the absolute gripper.
        if mode == 'pd_ee_delta_pose':
            radial = bool(np.linalg.norm(command[3:6]) > 1)
            rotation_projected += int(radial)
            out_of_range += int(np.any(np.abs(command[[0, 1, 2, *([6] if action_dimension == 7 else [])]]) > 1) or radial)
        else:
            out_of_range += int(np.any(np.abs(command) > 1))
        obs, reward, terminated, truncated, info = env.step(command)
        success = bool(scalar(info['success']))
        terminated, truncated = bool(scalar(terminated)), bool(scalar(truncated))
        buffer.append({'command__environment_action': recorded}, capture(env, obs), float(scalar(reward)),
                      terminated or success, truncated and not success,
                      round((buffer.steps + 1) * float(native.control_timestep) * 1e9))
        if success:
            return buffer.finish(), {**({'rotation_radial_projection_transitions': rotation_projected}
                                        if mode == 'pd_ee_delta_pose' else {}),
                                     'out_of_range_transitions': out_of_range,
                                     'initial_state_max_abs_error': max_error, **task_metrics}
        if terminated or truncated:
            raise CandidateStop('native_terminated' if terminated else 'native_horizon')
    raise CandidateStop('source_actions_exhausted_without_native_success')


def profile(native, assets, binding, layout):
    result = deepcopy(binding['runtime']['profile'])
    result.update(control_frequency_hz=float(native.control_freq), physics_frequency_hz=float(native.sim_freq),
                  state_fields_layout=layout)
    dependency_field = binding['runtime']['dependency_field']
    if dependency_field is not None:
        name = 'runtime_dependency_versions' if dependency_field == 'runtime_dependencies' else 'ik_dependency_versions'
        result[name] = {key: value['version'] for key, value in assets[dependency_field].items()}
    return result


def provenance(source, episode, actions, replay, binding):
    result = deepcopy(binding['runtime']['provenance'])
    result.update(source_id=source['source']['id'], source_sha256=source['source']['sha256'],
        source_episode=episode['key'], source_h5_sha256=source['files']['trajectory.h5']['sha256'],
        source_family_policy=source['source']['source_family_policy'], source_seed=episode['seed'],
        source_steps=len(actions), source_success_label=episode['source_success'],
        source_metadata_sha256=source['files']['trajectory.json']['sha256'],
        source_revision=source['source']['source_revision'],
        official_demonstration_commit=source['source_metadata']['commit_info']['commit_id'],
        source_archive_sha256=source['source']['archive']['sha256'], initialization=source['source']['reset_policy'])
    result.update({name: replay[field] for name, field in binding['runtime']['replay_metrics'].items()})
    return result


def generate(spec, output_dir, emit, *, binding, verify_source, verify_assets, load_episode,
             validate_native, run_episode, profile, loop):
    """One frozen replay admission/setup/candidate/publication path for all task adapters."""
    source = verify_source(spec)
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    parameters = binding['runtime']
    label = parameters['label']
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError(f'Official {label} replay requires ManiSkill 3.0.1')
    assets = verify_assets(execution[parameters['asset_key']])
    package = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    if (package != Path(assets['package_root']) or Path(execution['asset_root']).resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError(f'{label} replay imported a different frozen runtime')
    os.environ['MS_ASSET_DIR'] = execution['asset_root']
    os.environ.setdefault('MPLCONFIGDIR', str(Path(execution['cache_root']) / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401  # register pinned native tasks
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    modules = dict(binding['assets']['dependencies'])
    if parameters['verify_numpy_overlay']:
        modules.update(binding['assets']['dependency_metadata'])
    for distribution, module_name in modules.items():
        module = importlib.import_module(module_name)
        expected = Path(assets[parameters['dependency_field']][distribution]['module_root'])
        if Path(module.__file__).resolve().parent != expected:
            raise ValueError(f'{label} replay imported native dependency from a different installed source: {distribution}')
    if parameters['verify_numpy_overlay']:
        if np.__version__ != '1.26.4':
            raise ValueError(f'{label} replay imported a different generation NumPy version')
        if Path(importlib.import_module('mani_skill').__file__).resolve().parent != package:
            raise ValueError(f'{label} replay imported a different ManiSkill package')
    for distribution, module_name in parameters['dependency_submodules'].items():
        module = importlib.import_module(module_name)
        if Path(module.__file__).resolve().parent != Path(assets[parameters['dependency_field']][distribution]['module_root']):
            raise ValueError(f'{label} replay imported a different native dependency: {module_name}')
    task = task_metadata(recipe['task_id'])
    _verify_native_task(task, REGISTERED_ENVS[recipe['task_id']])
    if not torch.cuda.is_available():
        raise ValueError(f'{label} source replay requires native GPU simulation')
    torch.set_num_threads(assigned_cpu_threads())
    _enable_gpu_physics(Path(execution['asset_root']))
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError(f'{label} source replay cannot download assets: {message}')
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        episode = selected_episode(spec, index)
        actions, initial = load_episode(source, episode)
        buffer = EpisodeBuffer(min(int(request['max_steps']), binding['horizon']), remaining_bytes, deadline)
        env = None
        try:
            env = gym.make(binding['task_id'], num_envs=1, robot_uids=binding['robot_id'], obs_mode='rgb',
                control_mode=binding['control_mode'], reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None, max_episode_steps=binding['horizon'],
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'})
            native = env.unwrapped
            validate_native(native, assets)
            arrays, replay = run_episode(env, actions, initial, episode, buffer)
            quality = {'native_success': True, 'native_success_definition': parameters['profile']['native_success_definition'],
                       'steps': buffer.steps, 'complete_episode': True, 'finite': True,
                       'reward_available': True, 'initial_state_success': False}
            return arrays, profile(native, assets), quality, provenance(source, episode, actions, replay, binding)
        finally:
            if env is not None:
                env.close()
    try:
        return loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
