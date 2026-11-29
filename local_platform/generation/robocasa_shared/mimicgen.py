"""Passive official MimicGen observation, budgets and output conversion."""
from __future__ import annotations

import json
from pathlib import Path
import time
from types import SimpleNamespace

import numpy as np

from local_platform.data_assets.dataset import validate_arrays
from ..native import CandidateStop, record_native_step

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
        if not self.actions:
            record_native_step()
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
