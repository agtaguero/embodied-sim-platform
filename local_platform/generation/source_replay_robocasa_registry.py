"""Finite official RoboCasa actions, restored once and executed in native CPU MuJoCo."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys

import numpy as np

from .native import CandidateStop, EpisodeBuffer, generation_loop
from .robocasa_shared.replay import replay_object_scratch
from .robocasa_sources import read_model
from .robocasa_registry_sources import verify_source
from .robocasa_shared.replay import (CAMERAS, PERMUTATION, runtime_identity, native_actions,
                                      observation_frame, execute_commands, refresh_controller_origin)
from .source_replay import selected_episode


def validate_initial_state(env, selected, ep_meta, initial):
    refs = {key: value.name for key, value in env.fixture_refs.items()}
    if refs != selected['fixture_refs'] or refs != ep_meta['fixture_refs']:
        raise ValueError('Native fixture references differ from original episode metadata')
    if not np.array_equal(env.sim.get_state().flatten(), initial):
        raise CandidateStop('initial_physical_state_restoration_differs')
    if env.control_freq != 20 or env.sim.model.opt.timestep != .002 or env.sim.model.na != 0:
        raise ValueError('Native RoboCasa timestep or state layout differs')
    if bool(env._check_success()):
        raise CandidateStop('initial_state_success')
    low, high = env.action_spec
    if np.shape(low) != (12,) or np.shape(high) != (12,):
        raise ValueError('Native PandaOmron action dimension differs')
    return refs


def generate(spec, output_dir, emit):
    from .robocasa_software_renderer import configure, inspect_current
    source = verify_source(spec)
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    identity = runtime_identity(execution['runtime_root'])
    if identity != execution['robocasa_source_identity']:
        raise ValueError('Native RoboCasa source differs from the frozen plan')
    device = configure(execution['software_renderer'])
    sys.path.insert(0, identity['robosuite']['source_path'])
    sys.path.insert(0, identity['robocasa']['source_path'])
    import robosuite
    import robocasa
    import pyarrow.parquet as pq
    from robocasa.scripts.dataset_scripts.playback_dataset import reset_to
    for package, module in (('robocasa',robocasa),('robosuite',robosuite)):
        expected = Path(identity[package]['source_path'])/package/'__init__.py'
        if Path(module.__file__).resolve() != expected.resolve():
            raise ValueError('Imported native source differs: '+package)
    directory = Path(source['directory'])/'data'
    meta_path = directory/'extras/dataset_meta.json'
    if hashlib.sha256(meta_path.read_bytes()).hexdigest() != source['source']['dataset_meta_sha256']:
        raise ValueError('Reviewed RoboCasa environment metadata changed')
    metadata = json.loads(meta_path.read_text())
    fixed_kwargs = metadata['env_args']['env_kwargs']
    if (fixed_kwargs['env_name'] != recipe['task_id'] or fixed_kwargs['robots'] != 'PandaOmron'
            or fixed_kwargs['controller_configs']['type'] != 'HYBRID_MOBILE_BASE'
            or set(fixed_kwargs) != {'env_name','robots','layout_ids','style_ids','obj_instance_split','clutter_mode',
                                     'translucent_robot','layout_and_style_ids','controller_configs'}):
        raise ValueError('Reviewed RoboCasa task/controller constructor differs')

    def candidate(index, seed, deadline, remaining_bytes):
        selected = selected_episode(spec, index)
        number = int(selected['key'].removeprefix('episode_'))
        episode = directory/'extras'/selected['key']
        column = pq.read_table(directory/'data/chunk-000'/f'episode_{number:06d}.parquet', columns=['action'])['action'].combine_chunks()
        raw = np.asarray(column.values.to_numpy(zero_copy_only=False)).reshape(len(column), -1)
        commands = native_actions(raw)
        with np.load(episode/'states.npz', allow_pickle=False) as state:
            initial = state['states'][0].copy()
            first_dt = float(state['states'][1,0]-initial[0]) if len(state['states'])>1 else None
        if len(commands) != selected['steps'] or len(commands) > request['max_steps']:
            raise CandidateStop('source_episode_exceeds_fixed_step_budget')
        model, _ = read_model(episode/'model.xml.gz')
        ep_meta = json.loads((episode/'ep_meta.json').read_text())
        buffer = EpisodeBuffer(request['max_steps'], remaining_bytes, deadline)
        env = None
        try:
            kwargs = copy.deepcopy(fixed_kwargs)
            kwargs.update(has_renderer=False, has_offscreen_renderer=True, use_camera_obs=False,
                          camera_names=list(CAMERAS), camera_heights=128, camera_widths=128,
                          initialization_noise=None, control_freq=20, horizon=len(commands)+1, ignore_done=True, seed=seed)
            env = robosuite.make(**kwargs)
            # Pinned Kitchen explicitly uses load_model_on_init=False. The
            # official reset_to sets episode metadata before the first model
            # load, so no random bootstrap scene may read unfrozen assets.
            if env.load_model_on_init or env.sim is not None or env._env_is_initialized:
                raise ValueError('Native RoboCasa constructed an unexpected bootstrap scene')
            reset_to(env, dict(model=model, ep_meta=json.dumps(ep_meta), states=initial))
            origin_refresh = refresh_controller_origin(env)
            refs = validate_initial_state(env, selected, ep_meta, initial)
            buffer.reset(observation_frame(env, env._get_observations(force_update=True)))
            renderer = inspect_current(env, device)
            first_success = execute_commands(env, raw, buffer)
            profile = dict(benchmark_id='robocasa',backend_id='mujoco',robot_id='PandaOmron',
                control_mode=recipe['control_mode'],control_frequency_hz=20,physics_frequency_hz=500,
                observation_mode='rgb+proprioception',camera_resolution=[128,128],renderer=renderer,
                observation_fields={'rgb_*':{'layout':'HWC','origin':'top-left','channels':'RGB'},
                                    'robot0_eef_quat':{'order':'xyzw'}},
                command_fields={'source_lerobot_action':{'order':['base_x','base_y','base_yaw','torso','mode','dx','dy','dz','dax','day','daz','gripper'],
                                  'dtype':'float64','meaning':'Original official command values; never cast or rescale'},
                                'environment_action':{'source_column_permutation':list(PERMUTATION),
                                  'order':['dx','dy','dz','dax','day','daz','gripper','base_x','base_y','base_yaw','torso','mode'],
                                  'dtype':'float64','controller_config':fixed_kwargs['controller_configs'],
                                  'meaning':'Exact permutation submitted once; native controller scales/clips requested input'}},
                state_fields_scope='Privileged flattened time/qpos/qvel, excluded from policy observations',
                controller_initialization='After exact source reset_to/forward: one pinned native composite update synchronizes the arm origin to the current base; no goal/gripper/nullspace reset or extra physics',
                state_synchronization='After each native step and its fixture updates: forward, selected CounterToDrawer interior metadata refresh only, forced current proprioception, current RGB and recomputed native reward/success; no extra physics step',
                end_condition='All original commands executed once; final current native task predicate must pass',
                terminal_flag_semantics='Dataset terminated marks completed finite source replay; state__native_done and state__native_success retain actual per-state native values')
            quality = dict(native_success=True,native_success_definition=source['source']['native_success_definition'],
                           steps=buffer.steps,complete_episode=True,finite=True,reward_available=True,initial_state_success=False,
                           first_success_step=first_success,final_native_success=True,all_source_commands_executed=True)
            provenance = dict(provider='robocasa_registry_source_replay',source_id=source['source']['id'],
                source_sha256=source['source']['sha256'],source_episode=selected['key'],source_steps=len(raw),
                source_model_xml_sha256=hashlib.sha256(model.encode()).hexdigest(),
                fixture_refs=refs,source_episode_metadata_sha256=selected['metadata_sha256'],
                bootstrap_assets_sha256=source['bootstrap_assets_sha256'],
                initialization=source['source']['reset_policy'],state_restorations=1,state_forcing_after_initialization=False,
                initial_controller_origin_refresh=origin_refresh,
                generation_method='SOURCE_REPLAY',scene_augmentation=False,renderer=renderer,
                source_first_state_time_delta_seconds=first_dt,source_later_nominal_time_delta_seconds=.05,
                replay_action_period_seconds=.05,source_time_trajectory_reproduced=False,
                current_state_sampling='native forward and forced proprio sampling after each control call; original fixture update once; CounterToDrawer metadata only',
                source_collection_versions=source['source']['source_collection_versions'],
                current_native_versions={'robocasa':robocasa.__version__,'robosuite':robosuite.__version__},
                initial_state_exact=True,physics_steps=buffer.steps*25,official_benchmark_score=False)
            return buffer.finish(), profile, quality, provenance
        finally:
            if env is not None:
                env.close()
    with replay_object_scratch(execution["runtime_root"]):
        return generation_loop(spec, output_dir, emit, candidate)
