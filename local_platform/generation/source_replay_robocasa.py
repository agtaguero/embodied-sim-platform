"""Finite official RoboCasa actions, restored once and executed in native CPU MuJoCo."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys

import numpy as np

from .native import CandidateStop, EpisodeBuffer, generation_loop
from .robocasa_sources import read_model, verify_source
from .source_replay import selected_episode

PERMUTATION = (5, 6, 7, 8, 9, 10, 11, 0, 1, 2, 3, 4)
CAMERAS = ('robot0_agentview_left', 'robot0_eye_in_hand')
SUITE_REVISION = '5ce6643f3092639d08f7b0f90ed1c6a84f50552c'


def runtime_identity(runtime_root):
    from local_platform.runners.robocasa import verified_source
    root = Path(runtime_root)
    casa = verified_source('robocasa', root/'.runtimes/sources/robocasa-source')
    suite = root/'.runtimes/sources/robocasa-robosuite-source'
    def git(*args):
        return subprocess.check_output(['git','-C',str(suite),*args], text=True, stderr=subprocess.PIPE, timeout=30).strip()
    if git('rev-parse','HEAD') != SUITE_REVISION or git('status','--porcelain','--untracked-files=no'):
        raise ValueError('RoboCasa replay requires the fixed clean Robosuite source')
    return dict(robocasa=casa, robosuite=dict(source_path=str(suite), revision=SUITE_REVISION, tracked_source_clean=True))


def native_actions(raw):
    if raw.dtype != np.float64 or raw.ndim != 2 or raw.shape[1] != 12 or not np.isfinite(raw).all():
        raise ValueError('RoboCasa requires original finite float64 12-column commands')
    return np.ascontiguousarray(raw[:, PERMUTATION])


def observation_frame(env, obs, *, native_done=False):
    before = np.asarray(env.sim.get_state().flatten()).copy()
    frame = {'state__mujoco_flattened': before,
             'state__native_success':np.asarray(bool(env._check_success())),
             'state__native_done':np.asarray(bool(native_done))}
    for camera in CAMERAS:
        image = env.sim.render(width=128, height=128, camera_name=camera)
        if image.dtype != np.uint8 or image.shape != (128,128,3):
            raise ValueError('Native RoboCasa RGB layout differs')
        frame['obs__rgb_'+camera] = np.ascontiguousarray(image[::-1])
    for key in ('robot0_joint_pos','robot0_joint_vel','robot0_eef_pos','robot0_eef_quat',
                'robot0_gripper_qpos','robot0_gripper_qvel','robot0_base_pos','robot0_base_quat'):
        if key in obs:
            frame['obs__'+key] = np.asarray(obs[key]).copy()
    if not np.array_equal(before, env.sim.get_state().flatten()):
        raise ValueError('Native rendering changed physical time or state')
    return frame


def refresh_controller_origin(env):
    """Refresh only the pinned arm reference frame after source reset_to/forward.

    The wheeled robot deliberately skips this composite update in control().
    A source qpos restore can therefore leave the arm origin at the bootstrap
    base pose. Do not reset goals, grippers, nullspace joints or the controller.
    """
    from robosuite.controllers.composite.composite_controller import (
        CompositeController, HybridMobileBase)
    from robosuite.controllers.parts.arm.osc import OperationalSpaceController

    robots = getattr(env, 'robots', ())
    if len(robots) != 1:
        raise ValueError('RoboCasa controller origin requires one PandaOmron robot')
    composite = getattr(robots[0], 'composite_controller', None)
    if (type(composite) is not HybridMobileBase or list(composite.arms) != ['right'] or
            composite.sim is not env.sim or
            getattr(composite.update_state, '__self__', None) is not composite or
            getattr(composite.update_state, '__func__', None) is not CompositeController.update_state or
            getattr(composite.get_controller_base_pose, '__self__', None) is not composite or
            getattr(composite.get_controller_base_pose, '__func__', None) is not
            CompositeController.get_controller_base_pose):
        raise ValueError('RoboCasa controller origin implementation differs')
    arm = composite.part_controllers.get('right')
    if (type(arm) is not OperationalSpaceController or arm.sim is not env.sim or
            getattr(arm.update_origin, '__self__', None) is not arm or
            getattr(arm.update_origin, '__func__', None) is not OperationalSpaceController.update_origin):
        raise ValueError('RoboCasa arm origin implementation differs')

    def signature(value):
        array = np.asarray(value)
        return array.dtype.str, array.shape, array.tobytes()

    before_state = signature(env.sim.get_state().flatten())
    fields = ('act', 'ctrl', 'mocap_pos', 'mocap_quat', 'qfrc_applied',
              'xfrc_applied', 'userdata')
    before_controls = {key: signature(getattr(env.sim.data, key)) for key in fields}
    old_pos, old_ori = np.array(arm.origin_pos, copy=True), np.array(arm.origin_ori, copy=True)
    expected_pos, expected_ori = composite.get_controller_base_pose('right')
    if (np.shape(expected_pos) != (3,) or np.shape(expected_ori) != (3, 3) or
            not np.isfinite(expected_pos).all() or not np.isfinite(expected_ori).all()):
        raise ValueError('RoboCasa current controller base pose is invalid')
    composite.update_state()
    if (signature(env.sim.get_state().flatten()) != before_state or
            any(signature(getattr(env.sim.data, key)) != value
                for key, value in before_controls.items())):
        raise ValueError('RoboCasa controller origin refresh changed physical state or controls')
    if (signature(arm.origin_pos) != signature(expected_pos) or
            signature(arm.origin_ori) != signature(expected_ori)):
        raise ValueError('RoboCasa controller origin differs from current native base pose')
    return dict(method='CompositeController.update_state -> OperationalSpaceController.update_origin',
                calls=1, phase='after official source reset_to and forward; before first command',
                before={'position': old_pos.tolist(), 'orientation': old_ori.tolist()},
                after={'position': np.asarray(arm.origin_pos).tolist(),
                       'orientation': np.asarray(arm.origin_ori).tolist()},
                state_controls_bitwise_unchanged=True, extra_physics_steps=0,
                goals_grippers_and_nullspace_reset=False)


def step_current_frame(env, command):
    """Submit once, then refresh observations and predicates at the final state.

    Native Kitchen.step already calls every fixture's update_state. Calling that
    again can move joints or change latched appliance state. Only the selected
    Drawer interior needed by CounterToDrawer is refreshed here; its pinned
    implementation updates Python region metadata, not physics or controls.
    """
    env.step(command)
    state = np.asarray(env.sim.get_state().flatten()).copy()
    fields = ('act', 'ctrl', 'mocap_pos', 'mocap_quat', 'qfrc_applied',
              'xfrc_applied', 'userdata')
    controls = {key: np.array(getattr(env.sim.data, key), copy=True)
                for key in fields if hasattr(env.sim.data, key)}

    def unchanged():
        if (not np.array_equal(state, env.sim.get_state().flatten()) or
                any(not np.array_equal(value, getattr(env.sim.data, key))
                    for key, value in controls.items())):
            raise ValueError('RoboCasa current-frame refresh changed physical state or controls')

    # Run after native _post_action / fixture updates, which may themselves edit
    # qpos. Forward refreshes derived poses, contacts and solver caches without
    # another integration step or controller command.
    env.sim.forward()
    unchanged()
    if type(env).__name__ == 'PickPlaceCounterToDrawer':
        from robocasa.models.fixtures.cabinets import Drawer
        drawer = env.drawer
        if (not isinstance(drawer, Drawer) or
                getattr(drawer.update_state, '__func__', None) is not Drawer.update_state):
            raise ValueError('RoboCasa selected drawer refresh implementation differs')
        drawer.update_state(env)
        unchanged()
    obs = env._get_observations(force_update=True)
    success = bool(env._check_success())
    reward = float(env.reward(command))
    done = bool(env.done)
    unchanged()
    return obs, reward, done, success


def execute_commands(env, raw, buffer):
    """A transient success must not discard the remaining original commands."""
    commands = native_actions(raw)
    initial_time, first_success, success = float(env.sim.data.time), None, False
    for step, (original, command) in enumerate(zip(raw, commands), 1):
        buffer.check()
        obs, reward, done, success = step_current_frame(env, command)
        if success and first_success is None:
            first_success = step
        elapsed = float(env.sim.data.time)-initial_time
        if abs(elapsed-step/20) > 1e-8:
            raise ValueError('Native RoboCasa clock differs from one 20 Hz call per source action')
        buffer.append({'command__source_lerobot_action':original.copy(),
                       'command__environment_action':command.copy()}, observation_frame(env,obs,native_done=done),
                      float(reward),bool(done),False,round(elapsed*1e9))
        if done and step < len(commands):
            raise CandidateStop('native_termination_before_source_exhausted')
    if not success:
        raise CandidateStop('all_source_actions_executed_without_final_native_success')
    return first_success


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
        ep_raw = (episode/'ep_meta.json').read_bytes()
        ep_meta = json.loads(ep_raw)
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
            refs = {key: value.name for key, value in env.fixture_refs.items()}
            if refs != ep_meta['fixture_refs']:
                raise ValueError('Native RoboCasa selected fixture references differ from source')
            if not np.array_equal(env.sim.get_state().flatten(), initial):
                raise CandidateStop('initial_physical_state_restoration_differs')
            if env.control_freq != 20 or env.sim.model.opt.timestep != .002 or env.sim.model.na != 0:
                raise ValueError('Native RoboCasa timestep or state layout differs')
            if bool(env._check_success()):
                raise CandidateStop('initial_state_success')
            low, high = env.action_spec
            if np.shape(low) != (12,) or np.shape(high) != (12,):
                raise ValueError('Native PandaOmron action dimension differs')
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
            quality = dict(native_success=True,native_success_definition='Current PickPlaceCounterToSink._check_success: object in sink and gripper far',
                           steps=buffer.steps,complete_episode=True,finite=True,reward_available=True,initial_state_success=False,
                           first_success_step=first_success,final_native_success=True,all_source_commands_executed=True)
            provenance = dict(provider='robocasa_source_replay',source_id=source['source']['id'],
                source_sha256=source['source']['sha256'],source_episode=selected['key'],source_steps=len(raw),
                source_model_xml_sha256=hashlib.sha256(model.encode()).hexdigest(),
                source_episode_metadata_sha256=hashlib.sha256(ep_raw).hexdigest(),
                fixture_refs=refs,semantic_assets_sha256=source['semantic_assets_sha256'],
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
    return generation_loop(spec,output_dir,emit,candidate)
