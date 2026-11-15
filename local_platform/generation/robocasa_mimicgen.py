"""Bounded official MimicGen generation with the platform episode contract.

The official generator owns resets, source selection, interpolation and control.
This adapter observes its calls and appends the same live environment's terminal
frame. It never replays or permutes the generated native actions.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import time
from types import SimpleNamespace

import numpy as np

from local_platform.data_assets.dataset import canonical, validate_arrays
from .native import CandidateStop, generation_loop
from .robocasa_mimicgen_runtime import verify_execution

CAMERAS = ('robot0_agentview_left', 'robot0_eye_in_hand')
ACTION_ORDER = ['dx', 'dy', 'dz', 'dax', 'day', 'daz', 'gripper',
                'base_x', 'base_y', 'base_yaw', 'torso', 'mode']


def _official_api():
    # Keep platform discovery and CPU contract tests free of simulator imports.
    from mimicgen.configs import config_factory, MG_TaskSpec
    from mimicgen.datagen.data_generator import DataGenerator
    from mimicgen.env_interfaces.base import make_interface
    from mimicgen.utils.file_utils import get_all_demos_from_dataset
    from mimicgen.utils.robomimic_utils import create_env
    from robomimic.utils.file_utils import get_env_metadata_from_dataset
    return SimpleNamespace(config_factory=config_factory, task_spec=MG_TaskSpec,
        generator=DataGenerator, make_interface=make_interface, create_env=create_env,
        demo_keys=get_all_demos_from_dataset, env_metadata=get_env_metadata_from_dataset)


def _config(api, execution, seed):
    external = json.loads(Path(execution['mimicgen_runtime']['template']['path']).read_text())
    config = api.config_factory(external['name'], config_type=external['type'])
    with config.values_unlocked():
        config.update(external)
        if dict(config.experiment.task.kwargs) != dict(layout_ids=-2, style_ids=-2, obj_instance_split='train'):
            raise ValueError('Official MimicGen task defaults differ from the reviewed template')
        compatible = execution['mimicgen_runtime']['pretrain_compat']['kwargs']
        if compatible != dict(layout_ids=-2, style_ids=-2, obj_instance_split='pretrain'):
            raise ValueError('Official pretrain compatibility binding differs')
        config.experiment.task.kwargs['obj_instance_split'] = compatible['obj_instance_split']
        config.experiment.source.dataset_path = execution['mimicgen_prepared']['path']
        config.experiment.source.filter_key = None
        config.experiment.source.n = 10
        config.experiment.seed = seed
        config.experiment.generation.guarantee = False
        config.experiment.generation.num_trials = 1
        config.experiment.render_video = False
    return config


def _payload_bytes(value):
    if isinstance(value, dict):
        return sum(_payload_bytes(item) for item in value.values())
    if isinstance(value, (tuple, list)):
        return sum(_payload_bytes(item) for item in value)
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value.encode())
    return np.asarray(value).nbytes


class RecordingEnv:
    """Observe official calls; enforce budgets before another control is sent."""
    def __init__(self, env, *, max_steps, max_bytes, deadline):
        self.env, self.max_steps, self.max_bytes, self.deadline = env, max_steps, max_bytes, deadline
        self.actions, self.rewards, self.dones, self.successes, self.times = [], [], [], [], []
        self.pre_states, self.pre_successes, self.pre_dones = [], [], []
        self.resets, self.retained_bytes, self.frame_reserve = 0, 0, 0
        self.initial_state = None

    def __getattr__(self, name):
        return getattr(self.env, name)

    def check(self, *, step=False):
        if time.monotonic() >= self.deadline:
            raise CandidateStop('wall_time_budget')
        if step and len(self.actions) >= self.max_steps:
            raise CandidateStop('step_budget')
        # Account for official retained arrays, stacking into the platform arrays,
        # and one serialization copy, plus a real terminal frame. This bounds
        # trajectory payload memory, not the fixed simulator/runtime footprint.
        if 3 * self.retained_bytes + self.frame_reserve > self.max_bytes:
            raise CandidateStop('byte_budget')

    def account(self, value):
        self.retained_bytes += _payload_bytes(value)
        self.check()

    def reset(self, *args, **kwargs):
        self.check()
        if self.resets:
            raise ValueError('Official candidate attempted a second reset')
        result = self.env.reset(*args, **kwargs)
        self.resets += 1
        self.initial_state = np.array(self.env.base_env.sim.get_state().flatten(), copy=True)
        self.check()
        return result

    def get_state(self):
        self.check()
        value = self.env.get_state()
        self.account(value if not self.actions else value['states'])
        return value

    def get_observation(self):
        self.check()
        before = np.array(self.env.base_env.sim.get_state().flatten(), copy=True)
        value = self.env.get_observation()
        if not np.array_equal(before, self.env.base_env.sim.get_state().flatten()):
            raise ValueError('Official observation sampling changed physical state')
        self.frame_reserve = max(self.frame_reserve, 3 * _payload_bytes(value))
        self.account(value)
        return value

    def step(self, action):
        self.check(step=True)
        original = np.array(action, copy=True)
        if original.dtype != np.float64 or original.shape != (12,) or not np.isfinite(original).all():
            raise ValueError('Official native command must be finite float64 with twelve columns')
        sim = self.env.base_env.sim
        state = np.array(sim.get_state().flatten(), copy=True)
        success, done = bool(self.env.is_success()['task']), bool(self.env.base_env.done)
        self.account((original, state, np.zeros(32, dtype=np.uint8)))
        result = self.env.step(action)
        self.actions.append(original)
        self.pre_states.append(state)
        self.pre_successes.append(success)
        self.pre_dones.append(done)
        self.rewards.append(float(result[1]))
        self.dones.append(bool(self.env.base_env.done))
        self.successes.append(bool(self.env.is_success()['task']))
        self.times.append(float(sim.data.time))
        if not np.isfinite(self.rewards[-1]) or abs(self.times[-1] - float(state[0]) - .05) > 1e-8:
            raise ValueError('Official control call changed reward or 20 Hz time semantics')
        self.check()
        return result


class RecordingInterface:
    def __init__(self, interface, recorder):
        self.interface, self.recorder = interface, recorder

    def __getattr__(self, name):
        return getattr(self.interface, name)

    def get_datagen_info(self, *args, **kwargs):
        self.recorder.check()
        value = self.interface.get_datagen_info(*args, **kwargs)
        self.recorder.account(vars(value))
        return value


def _terminal(env):
    sim = env.base_env.sim
    before = np.array(sim.get_state().flatten(), copy=True)
    controls = {key: np.array(getattr(sim.data, key), copy=True)
                for key in ('act', 'ctrl', 'mocap_pos', 'mocap_quat', 'qfrc_applied', 'xfrc_applied', 'userdata')
                if hasattr(sim.data, key)}
    success_before = bool(env.is_success()['task'])
    sim.forward()  # Refresh derived poses without an integration or control call.
    state, observation = env.get_state(), env.get_observation()
    success = bool(env.is_success()['task'])
    if (not np.array_equal(before, sim.get_state().flatten())
            or any(not np.array_equal(value, getattr(sim.data, key)) for key, value in controls.items())
            or not np.array_equal(before, state['states'])):
        raise ValueError('Terminal observation refresh changed physical state or controls')
    return state, observation, success_before, success


def _arrays(result, recorder, terminal, final_obs, final_success):
    steps = len(recorder.actions)
    if not steps:
        raise CandidateStop('empty_trajectory')
    actions, states = np.asarray(result['actions']), np.asarray(result['states'])
    if (actions.dtype != np.float64 or not np.array_equal(actions, recorder.actions)
            or not np.array_equal(states, recorder.pre_states)
            or not np.array_equal(result['initial_state']['states'], recorder.initial_state)
            or not np.array_equal(states[0], recorder.initial_state)):
        raise ValueError('Official generated actions or states differ from actual control execution')
    observations = result['observations']
    if len(observations) != steps or any(set(obs) != set(final_obs) for obs in observations):
        raise ValueError('Official observation fields changed within a candidate')
    arrays = dict(command__environment_action=actions,
        state__mujoco_flattened=np.concatenate([states, np.asarray(terminal['states'])[None]], axis=0),
        state__native_success=np.asarray([*recorder.pre_successes, final_success], dtype=bool),
        state__native_done=np.asarray([*recorder.pre_dones, recorder.dones[-1]], dtype=bool),
        rewards=np.asarray(recorder.rewards, dtype=np.float64),
        terminated=np.zeros(steps, dtype=bool), truncated=np.zeros(steps, dtype=bool))
    arrays['terminated'][-1] = True
    actual_times = np.asarray([float(states[0, 0]), *recorder.times])
    if not np.allclose(actual_times, arrays['state__mujoco_flattened'][:, 0], atol=1e-10, rtol=0):
        raise ValueError('Official saved states do not align with actual control times')
    arrays['sim_time_ns'] = np.rint((actual_times - actual_times[0]) * 1e9).astype(np.int64)
    for key in sorted(final_obs):
        if not key.replace('_', '').isalnum():
            raise ValueError('Unsupported official observation field name')
        value = np.asarray(final_obs[key])
        if value.dtype.kind not in 'buif' or not value.size:
            raise ValueError('Official observation must contain nonempty numeric fields')
        prefix = 'obs__' if key.startswith('robot0_') else 'state__official_obs_'
        name = key
        if key.endswith('_image'):
            if key not in {camera + '_image' for camera in CAMERAS} or value.dtype != np.uint8 or value.shape != (128, 128, 3):
                raise ValueError('Official RGB shape, camera or dtype differs')
            name = 'rgb_' + key.removesuffix('_image')
        arrays[prefix + name] = np.stack([*(obs[key] for obs in observations), final_obs[key]])
    if any('obs__rgb_' + camera not in arrays for camera in CAMERAS):
        raise ValueError('Official output lacks both actual RGB cameras')
    arrays, _, _ = validate_arrays(arrays, recorder.max_bytes)
    return arrays


def _profile(recipe, controller):
    return dict(benchmark_id='robocasa', backend_id='mujoco', robot_id='PandaOmron',
        control_mode=recipe['control_mode'], control_frequency_hz=20, physics_frequency_hz=500,
        observation_mode='rgb+proprioception', camera_resolution=[128, 128],
        observation_fields={'rgb_*': dict(layout='HWC', origin='top-left', channels='RGB'),
                            'robot0_eef_quat': dict(order='xyzw')},
        command_fields={'environment_action': dict(order=ACTION_ORDER, dtype='float64',
            units='native controller input (normalized arm/base/torso deltas, gripper and mode selectors)',
            controller_config=controller,
            meaning='Exact native command submitted once by official MimicGen; no permutation, scaling or replay')},
        state_fields_scope='Privileged flattened MuJoCo state and official object observations; excluded from policy observations',
        state_synchronization='Official pre-action observations plus the same live environment terminal frame; terminal forward preserves physical state and controls',
        controller_initialization='Unmodified official generator and environment; no controller origin, goal or nullspace patch',
        end_condition='Official candidate exhausted; acceptance uses official any-step task success',
        terminal_flag_semantics='Dataset terminated marks finite candidate completion; state__native_done preserves native flags')


def generate(spec, output_dir, emit):
    verify_execution(spec)
    execution, request, recipe = spec['execution'], spec['request'], spec['recipe']
    prepared, runtime = execution['mimicgen_prepared'], execution['mimicgen_runtime']
    api = _official_api()
    selected = api.demo_keys(prepared['path'], filter_key=None, n=10)
    if list(selected) != prepared['demo_keys']:
        raise ValueError('Official prepared demo selection differs from the frozen plan')
    source_metadata = api.env_metadata(dataset_path=prepared['path'])
    diagnostics = {}

    def candidate(index, seed, deadline, remaining_bytes):
        env, recorder = None, None
        detail = diagnostics[index] = dict(environment_seed=seed, attempted_candidates=1)
        try:
            config = _config(api, execution, seed)
            metadata = copy.deepcopy(source_metadata)
            metadata['env_kwargs'].update(dict(config.experiment.task.kwargs))
            if time.monotonic() >= deadline:
                raise CandidateStop('wall_time_budget')
            env = api.create_env(env_meta=metadata, env_name=config.experiment.task.name,
                robot=config.experiment.task.robot, gripper=config.experiment.task.gripper,
                camera_names=list(CAMERAS), camera_height=128, camera_width=128, seed=seed)
            recorder = RecordingEnv(env, max_steps=request['max_steps'], max_bytes=remaining_bytes, deadline=deadline)
            interface = api.make_interface(prepared['interface_name'], prepared['interface_type'], env=env.base_env)
            generator = api.generator(task_spec=api.task_spec.from_json(config.task.task_spec.dump()),
                dataset_path=prepared['path'], demo_keys=list(selected))
            valid = list(generator.demo_keys)
            if not valid or len(set(valid)) != len(valid) or not set(valid) <= set(selected):
                raise ValueError('Official generator returned invalid filtered source keys')
            detail.update(valid_source_demo_keys=valid, excluded_source_demo_keys=sorted(set(selected) - set(valid)))
            result = generator.generate(env=recorder, env_interface=RecordingInterface(interface, recorder),
                select_src_per_subtask=config.experiment.generation.select_src_per_subtask,
                transform_first_robot_pose=config.experiment.generation.transform_first_robot_pose,
                interpolate_from_last_target_pose=config.experiment.generation.interpolate_from_last_target_pose,
                render=False, video_writer=None, pause_subtask=False)
            recorder.check()
            terminal, final_obs, before_success, final_success = _terminal(env)
            arrays = _arrays(result, recorder, terminal, final_obs, final_success)
            if bool(result['success']) != any(recorder.successes):
                raise ValueError('Official any-step success differs from observed native predicates')
            indices = [int(value) for value in result['src_demo_inds']]
            if not indices or any(index < 0 or index >= len(valid) for index in indices):
                raise ValueError('Official source indices are outside the filtered demo pool')
            labels = np.asarray(result['src_demo_labels'])
            if labels.shape != (len(recorder.actions), 1) or labels.dtype.kind not in 'iu' or not set(labels.ravel()) <= set(indices):
                raise ValueError('Official per-action source labels differ from selected sources')
            keys = [valid[index] for index in indices]
            initial = result['initial_state']
            ep_meta = json.loads(initial['ep_meta'])
            scene = dict(model_xml=initial['model'], episode_metadata=ep_meta,
                model_xml_sha256=hashlib.sha256(initial['model'].encode()).hexdigest(),
                episode_metadata_sha256=hashlib.sha256(initial['ep_meta'].encode()).hexdigest(),
                initial_state_sha256=hashlib.sha256(np.asarray(initial['states']).tobytes()).hexdigest())
            quality = dict(native_success=bool(result['success']), official_any_step_success=bool(result['success']),
                native_success_definition='Unmodified official MimicGen OR of native task predicates after control calls',
                final_native_success=final_success, final_native_success_before_forward=before_success,
                steps=len(recorder.actions), complete_episode=True, finite=True, reward_available=True,
                initial_state_success=recorder.pre_successes[0],
                first_success_step=next((i + 1 for i, value in enumerate(recorder.successes) if value), None))
            detail.update(steps=len(recorder.actions), reward_count=len(recorder.rewards), reward_sum=float(sum(recorder.rewards)),
                official_any_step_success=bool(result['success']), final_native_success=final_success,
                source_demo_keys=keys, source_demo_inds=indices, complete_episode=True,
                scene_model_xml_sha256=scene['model_xml_sha256'], initial_state_sha256=scene['initial_state_sha256'])
            source = execution['mimicgen_input']
            provenance = dict(provider='robocasa_mimicgen', generation_method='DEMO_AUGMENT',
                source_id=source['source_identity']['source']['id'], source_sha256=source['source_identity']['source']['sha256'],
                input_sha256=source['sha256'], prepared_sha256=prepared['sha256'], template_sha256=runtime['template']['sha256'],
                source_demo_keys=keys, source_demo_inds=indices, source_demo_labels=labels.ravel().tolist(),
                valid_source_demo_keys=valid, excluded_source_demo_keys=detail['excluded_source_demo_keys'],
                source_selection=dict(filter_key=None, n=10), new_scene=True, scene=scene,
                environment_seed=seed, official_calls_per_candidate=1, official_any_step_success=bool(result['success']),
                final_native_success=final_success, final_native_success_before_forward=before_success,
                native_success_after_calls=recorder.successes, native_done_after_calls=recorder.dones,
                official_pretrain_compat=runtime['pretrain_compat'], task_kwargs=dict(config.experiment.task.kwargs),
                resolved_config_sha256=hashlib.sha256(canonical(json.loads(config.dump()))).hexdigest(),
                official_source_revisions={name: item['revision'] for name, item in runtime['sources'].items()},
                reset_count=recorder.resets, state_forcing_after_initialization=False,
                generated_commands_bitwise_verified=True, generated_states_bitwise_verified=True,
                terminal_state_controls_bitwise_unchanged=True, terminal_extra_physics_steps=0,
                algorithm_modified=False, controller_modified=False, official_benchmark_score=False,
                trajectory_memory_guard='3x retained ndarray/string payload plus terminal frame reserve; excludes fixed runtime/engine memory')
            if env.base_env.control_freq != 20 or env.base_env.sim.model.opt.timestep != .002:
                raise ValueError('Official environment control/physics frequency differs')
            recorder.check()
            return arrays, _profile(recipe, metadata['env_kwargs']['controller_configs']), quality, provenance
        finally:
            if recorder is not None:
                detail.setdefault('steps', len(recorder.actions))
                detail.setdefault('reward_count', len(recorder.rewards))
                detail.setdefault('complete_episode', False)
            if env is not None:
                env.base_env.close()

    def report_event(kind, **fields):
        if kind == 'candidate':
            fields.update(diagnostics.get(fields['index'], {}))
        emit(kind, **fields)

    result = generation_loop(spec, output_dir, report_event, candidate)
    for report in result['candidates']:
        report.update(diagnostics.get(report['index'], {}))
    return result
