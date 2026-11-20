"""Run the installed official replay and read its accepted RecordEpisode output."""
from contextlib import contextmanager
import importlib.metadata
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import time

import numpy as np

from .maniskill_public_sources import recipes, runtime_assets, source_identity
from .maniskill_shared.common import ManiSkillTrajectory
from .native import CandidateStop, generation_loop, numeric_tree
from .source_replay import selected_episode
from local_platform.native.cpu_resources import assigned_cpu_threads


def leaves(group):
    """Read an official recorded tree as time-major arrays."""
    if hasattr(group, 'keys'):
        return {key: leaves(value) for key, value in group.items()}
    return np.asarray(group)


def prepare_episode_input(original, destination, episode, aliases):
    """Expose the selected episode with the singleton actor names expected by 3.0.1."""
    if not aliases:
        destination.symlink_to(original)
        return
    import h5py
    key = episode['key']
    with h5py.File(original, 'r') as source, h5py.File(destination, 'x') as replay:
        source.copy(key, replay)
        actors = replay[key+'/env_states/actors']
        for legacy, current in aliases.items():
            if current in actors or actors[legacy].shape != (episode['steps']+1, 13):
                raise ValueError(f'Invalid singleton actor mapping {legacy} to {current} in {key}')
            actors.move(legacy, current)


def frame_fields(group, steps):
    observations = leaves(group['obs'])
    states = leaves(group['env_states'])
    fields = {}
    if isinstance(observations, dict):
        sensors = observations.pop('sensor_data', {})
        for sensor, values in sensors.items():
            for channel, data in values.items():
                fields[f'obs__{channel}_{sensor}'] = data
        fields.update({'obs__'+k: v for k, v in numeric_tree(observations).items()})
    else:
        fields['obs__policy_state'] = observations
    actor_order = []
    if len(states.get('actors', {})) > 128:
        actors = states.pop('actors')
        actor_order = sorted(actors)
        fields['state__actors_packed'] = np.stack([actors[name] for name in actor_order], axis=1)
    fields.update({'state__'+k: v for k, v in numeric_tree(states).items()})
    if any(len(value) != steps + 1 for value in fields.values()):
        raise ValueError('Official recorder trajectory violates the T+1 observation/state contract')
    return fields, actor_order


@contextmanager
def bounded_recorder(replay, recipe, buffer, facts):
    """Limit official conversion steps, including extra native IK substeps."""
    original = replay.wrappers.RecordEpisode
    open_recorders = []

    class Recorder(original):
        def __init__(self, env, *args, **kwargs):
            native = env.unwrapped
            if native.agent.uid != recipe['robot_id'] or native.control_mode != recipe['control_mode']:
                raise ValueError('Official replay selected a different robot or controller')
            facts.update(control_frequency_hz=float(native.control_freq), physics_frequency_hz=float(native.sim_freq))
            self.used_steps = 0
            super().__init__(env, *args, **kwargs)
            open_recorders.append(self)

        def close(self):
            try:
                super().close()
            finally:
                if self in open_recorders:
                    open_recorders.remove(self)

        def step(self, action):
            if self.used_steps >= buffer.max_steps:
                raise CandidateStop('step_budget')
            if time.monotonic() >= buffer.deadline:
                raise CandidateStop('wall_time_budget')
            result = super().step(action)
            self.used_steps += 1
            if self.used_steps == 1:
                obs = numeric_tree(result[0])
                state = numeric_tree(self.base_env.get_state_dict())
                self.frame_bytes = sum(x.nbytes for x in (*obs.values(), *state.values()))
            if self.frame_bytes * (self.used_steps + 1) > buffer.max_bytes:
                raise CandidateStop('byte_budget')
            return result

    replay.wrappers.RecordEpisode = Recorder
    try:
        yield
    finally:
        replay.wrappers.RecordEpisode = original
        for recorder in open_recorders.copy():
            recorder.close()


def generate(spec, output_dir, emit):
    execution, recipe, request = spec['execution'], spec['recipe'], spec['request']
    registered = next((r for r, _ in recipes() if r['id'] == recipe['id']), None)
    if registered is None or any(registered[k] != recipe.get(k) for k in registered):
        raise ValueError('Unregistered ManiSkill public replay preset')
    fixed = source_identity(recipe['official_source_id'], execution['runtime_root'], fresh=True)
    if fixed != execution['official_source']:
        raise ValueError('Changed public replay source')
    os.environ['MS_ASSET_DIR'] = execution['asset_root']
    os.environ.setdefault('MPLCONFIGDIR', str(Path(execution['cache_root'])/'matplotlib'))
    import h5py
    import torch
    from mani_skill import PACKAGE_ASSET_DIR
    from mani_skill.trajectory import replay_trajectory as replay
    from local_platform.runners.maniskill import _enable_gpu_physics
    if (importlib.metadata.version('mani-skill') != '3.0.1'
            or runtime_assets(PACKAGE_ASSET_DIR, fresh=True) != execution['public_replay_runtime']):
        raise ValueError('Installed ManiSkill replay or robot assets changed')
    preset = recipe['replay_preset']
    if preset['sim_backend'] == 'physx_cuda':
        _enable_gpu_physics(Path(execution['asset_root']))
    torch.set_num_threads(assigned_cpu_threads())
    directory = Path(fixed['directory'])
    metadata = json.loads((directory/'trajectory.json').read_text())
    by_key = {'traj_'+str(e['episode_id']): e for e in metadata['episodes']}

    def candidate(index, seed, deadline, budget):
        episode = selected_episode(spec, index)
        if episode['steps'] > request['max_steps'] and preset['kind'] == 'raw':
            raise CandidateStop('source_episode_exceeds_fixed_step_budget')
        buffer = ManiSkillTrajectory(request['max_steps'], budget, deadline)
        facts = {}
        with TemporaryDirectory(dir=output_dir, prefix='official-replay-') as temp:
            source_path = Path(temp)/'selected.h5'
            aliases = fixed['source'].get('state_actor_aliases', {})
            prepare_episode_input(directory/'trajectory.h5', source_path, episode, aliases)
            source_path.with_suffix('.json').write_text(json.dumps(dict(metadata, episodes=[by_key[episode['key']]])))
            args = replay.Args(traj_path=str(source_path), save_traj=True, num_envs=1, record_rewards=True,
                               obs_mode=preset['obs_mode'], sim_backend=preset['sim_backend'],
                               use_first_env_state=not preset['use_env_states'], use_env_states=preset['use_env_states'],
                               target_control_mode=recipe['control_mode'] if preset['kind'] == 'il' else None)
            with bounded_recorder(replay, recipe, buffer, facts):
                replay.main(args)
            recorded, = Path(temp).glob('selected.*.h5')
            with h5py.File(recorded, 'r') as h:
                if len(h) == 0:
                    raise CandidateStop('official_replay_without_final_success')
                if len(h) != 1:
                    raise ValueError('Expected one recorded official episode')
                group = next(iter(h.values()))
                actions = group['actions'][:]
                count = len(actions)
                fields, actor_order = frame_fields(group, count)
                signals = {key: group[key][:].reshape(count) for key in ('rewards','terminated','truncated','success')}
                if not signals['success'][-1]:
                    raise CandidateStop('official_replay_without_final_success')
                buffer.reset({k: v[0] for k, v in fields.items()})
                for i, action in enumerate(actions):
                    buffer.check()
                    buffer.record(action, {k: v[i+1] for k, v in fields.items()}, signals['rewards'][i],
                                  bool(signals['terminated'][i]), bool(signals['truncated'][i]),
                                  bool(signals['success'][i]), round((i+1)*1e9/facts['control_frequency_hz']))
        profile = dict(benchmark_id='maniskill', backend_id='sapien', robot_id=recipe['robot_id'],
                       control_mode=recipe['control_mode'], observation_mode=preset['obs_mode'],
                       state_actor_order=actor_order, command_fields={'environment_action': {
                           'dtype': str(actions.dtype), 'dimension': actions.shape[-1],
                           'meaning': 'Official RecordEpisode environment action'}}, **facts)
        quality = dict(native_success=True, native_success_definition='RecordEpisode final info.success',
                       complete_episode=True, steps=count, finite=True, reward_available=True, **buffer.outcome())
        # In 3.0.1 the CPU replay slices off state 0 before copying the first
        # stored state into RecordEpisode. Physics and the initial observation
        # use state 0. Keep its recording convention explicit and reproducible.
        recorded_initial_index = 1 if preset['sim_backend'] == 'physx_cpu' else 0
        provenance = dict(provider=recipe['provider'], generation_method='SOURCE_REPLAY', source_episode=episode['key'],
                          source_id=fixed['source']['id'], source_sha256=fixed['source']['sha256'],
                          source_h5_sha256=fixed['files']['trajectory.h5']['sha256'], source_seed=episode['seed'],
                          source_steps=episode['steps'], source_revision=fixed['source']['source_revision'],
                          replay_preset=preset, execution_num_envs=1, restored_source_state_index=0,
                          official_recorded_initial_state_index=recorded_initial_index,
                          state_forcing_after_initialization=preset['use_env_states'])
        if aliases:
            provenance['source_state_actor_aliases'] = aliases
        return buffer.finish(), profile, quality, provenance
    return generation_loop(spec, output_dir, emit, candidate, torch=torch)
