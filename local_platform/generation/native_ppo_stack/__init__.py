"""Three fixed official StackCube PPO policies using native 48D state."""
from __future__ import annotations

import importlib.metadata
import os
from pathlib import Path

import numpy as np

from ..native import CandidateStop, EpisodeBuffer, array, generation_loop
from ..native_maniskill import _runtime_paths, observation_frame
from ..native_ppo import ARM_JOINTS, FINGER_JOINTS, profile as joint_profile
from ..native_ppo_ee import RawPolicyRecordingEnv, profile as ee_profile
from .assets import MODES, REVISION, verify_assets
from .policy import load_policy

PROVIDER = 'maniskill_official_ppo_stack'
HORIZON = 50
NATIVE_SUCCESS = ('ManiSkill StackCube evaluate/info.success: cubeA-cubeB XY distance '
    '<= norm(cube_half_size[:2])+0.005, height offset within 0.005 of two half-sizes, '
    'cubeA static (linear<=0.01, angular<=0.5) and not grasped; unmodified native predicate')
STATE_FIELDS = [('agent.qpos', 9), ('agent.qvel', 9), ('extra.tcp_pose', 7),
    ('extra.cubeA_pose', 7), ('extra.cubeB_pose', 7), ('extra.tcp_to_cubeA_pos', 3),
    ('extra.tcp_to_cubeB_pos', 3), ('extra.cubeA_to_cubeB_pos', 3)]
STATE_FIELD_NOTES = {
    'extra.tcp_to_cubeA_pos': 'self.cubeA.pose.p - self.agent.tcp.pose.p',
    'extra.tcp_to_cubeB_pos': 'self.cubeB.pose.p - self.agent.tcp.pose.p',
    'extra.cubeA_to_cubeB_pos': 'self.cubeB.pose.p - self.cubeA.pose.p',
}
CAMERAS = ('base_camera', 'hand_camera')


def policy_state(obs):
    state = array(obs)
    if state.shape != (1, 48) or state.dtype != np.float32:
        raise ValueError('StackCube PPO requires native float32 state with shape (1, 48)')
    return state[0].copy()


def raw_command(action, mode):
    if mode not in MODES:
        raise ValueError('Unsupported StackCube PPO control mode')
    command = array(action)
    if command.dtype != np.float32 or command.shape != (1, MODES[mode]['action_dimension']):
        raise ValueError('StackCube PPO requires finite float32 actor_mean of the bound dimension')
    return command[0].copy()


def capture(env, obs):
    state = policy_state(obs)
    frame = observation_frame(env, {'sensor_data': env.unwrapped._get_obs_sensor_data()})
    for camera in CAMERAS:
        image = frame.get('obs__rgb_' + camera)
        if image is None or image.dtype != np.uint8 or image.shape != (128, 128, 3):
            raise ValueError('StackCube requires complete native 128x128 RGB from both cameras')
    frame['obs__policy_state'] = state
    return frame


def validate_native(native, assets, mode):
    """Validate the real wrist-camera robot, never alias it to the Panda binding."""
    fixed, agent = MODES[mode], native.agent
    if (agent.uid != 'panda_wristcam' or assets['robot_uid'] != 'panda_wristcam'
            or native.control_mode != mode or native.obs_mode != 'state'
            or not native.gpu_sim_enabled or native.num_envs != 1
            or list(agent.arm_joint_names) != ARM_JOINTS
            or [joint.name for joint in agent.robot.get_active_joints()] != ARM_JOINTS + FINGER_JOINTS
            or Path(agent.urdf_path).name != 'panda_v3.urdf'
            or Path(agent.urdf_path).resolve() != Path(assets['urdf_path'])):
        raise ValueError('StackCube PPO native PandaWristCam, state or GPU binding differs')
    dimension = fixed['action_dimension']
    space = native.single_action_space
    if (tuple(space.shape) != (dimension,) or not np.all(np.asarray(space.low) == -1)
            or not np.all(np.asarray(space.high) == 1)):
        raise ValueError('StackCube PPO native declared action bounds differ')
    controller = agent.controller
    if (list(controller.controllers) != ['arm', 'gripper'] or dict(controller.action_mapping)
            != {'arm': (0, dimension - 1), 'gripper': (dimension - 1, dimension)}):
        raise ValueError('StackCube PPO native controller action order differs')
    arm, gripper = controller.controllers['arm'], controller.controllers['gripper']
    config = arm.config
    if (list(config.joint_names) != ARM_JOINTS or not config.use_delta or config.use_target
            or config.interpolate or not config.normalize_action or config.drive_mode != 'force'):
        raise ValueError('StackCube PPO native arm delta mapping differs')
    if mode == 'pd_joint_delta_pos':
        if (type(arm).__name__ != 'PDJointPosController' or config.lower != -.1 or config.upper != .1):
            raise ValueError('StackCube PPO native joint delta mapping differs')
    elif (type(arm).__name__ != fixed['controller_class'] or config.frame != fixed['frame']
            or config.root_link_name is not None or config.ee_link != 'panda_hand_tcp'
            or config.pos_lower != -.1 or config.pos_upper != .1
            or config.delta_solver_config != {'type': 'levenberg_marquardt', 'alpha': 1.0}
            or Path(config.urdf_path).resolve() != Path(assets['urdf_path'])
            or not arm.kinematics.use_gpu_ik):
        raise ValueError('StackCube PPO native EE frame, v3 URDF or GPU IK differs')
    if mode == 'pd_ee_delta_pose' and (config.rot_lower != -.1 or config.rot_upper != .1):
        raise ValueError('StackCube PPO native rotation scale differs')
    config = gripper.config
    if (list(config.joint_names) != FINGER_JOINTS or not config.normalize_action
            or config.use_delta or config.use_target or config.interpolate or config.drive_mode != 'force'
            or config.lower != -.01 or config.upper != .04
            or config.mimic != {'panda_finger_joint2': {'joint': 'panda_finger_joint1'}}
            or array(gripper.control_joint_indices).tolist() != [0]):
        raise ValueError('StackCube PPO native absolute mimic gripper mapping differs')
    if set(native._sensor_configs) != set(CAMERAS) or set(native._sensors) != set(CAMERAS):
        raise ValueError('StackCube PPO requires both native cameras')
    defaults = {value.uid: value for value in native._default_sensor_configs}
    for name in CAMERAS:
        config = native._sensor_configs[name]
        if (config.uid != name or config.width != 128 or config.height != 128
                or not np.isclose(config.fov, np.pi / 2) or config.near != .01 or config.far != 100
                or config.intrinsic is not None or config.shader_pack != 'minimal'
                or native._sensors[name].config is not config):
            raise ValueError('StackCube PPO native camera geometry or rendering differs')
        if name == 'hand_camera':
            if (config.mount is not agent.robot.links_map['camera_link']
                    or not np.array_equal(array(config.pose.raw_pose).reshape(7), [0, 0, 0, 1, 0, 0, 0])):
                raise ValueError('StackCube PPO wrist camera mounting differs')
        elif (config.mount is not None or config.entity_uid is not None
                or not np.array_equal(array(config.pose.raw_pose), array(defaults[name].pose.raw_pose))):
            raise ValueError('StackCube PPO native base camera pose differs')


def recording_quality(arrays, steps):
    """Per-camera evidence computed before publication, without rereading trajectories."""
    result = {}
    for name in CAMERAS:
        image = arrays['obs__rgb_' + name]
        if image.dtype != np.uint8 or image.shape != (steps + 1, 128, 128, 3):
            raise ValueError('StackCube PPO camera sequence is not complete T+1 RGB')
        result[name] = {'frames': steps + 1, 'shape': list(image.shape), 'dtype': str(image.dtype),
            'changed_from_initial': bool(np.any(image[1:] != image[0])),
            'initial_nonuniform': bool(np.any(image[0] != image[0, 0, 0])),
            'terminal_nonuniform': bool(np.any(image[-1] != image[-1, 0, 0]))}
    return result


def profile(native, assets, mode):
    # Reuse physical recording/controller descriptions, replacing task-specific
    # state and publication fields in this fresh dictionary only.
    result = (joint_profile(native) if mode == 'pd_joint_delta_pos'
              else ee_profile(native, assets, mode))
    offset, fields = 0, []
    for name, width in STATE_FIELDS:
        fields.append({'field': name, 'offset_start': offset, 'offset_stop_exclusive': offset + width})
        offset += width
    result['observation_fields']['policy_state'].update(
        dimension=48, fields_in_order=fields,
        poses='world xyz metres plus quaternion wxyz; position differences in world frame',
        field_notes=dict(STATE_FIELD_NOTES))
    result['state_fields_scope'] = 'privileged native get_state_dict; policy uses only native 48D state'
    result['task_id'] = 'StackCube-v1'
    result['native_success_definition'] = NATIVE_SUCCESS
    result['end_condition'] = ('first native success with complete terminal frame; '
                               'otherwise native horizon 50 or request budget')
    result['official_evaluation_difference'] = ('platform stops at first native success; '
        'official script evaluates 50 steps with ignore_terminations')
    result['robot_id'] = 'panda_wristcam'
    result['camera_names'] = list(CAMERAS)
    result['camera_binding'] = {'base_camera': 'native fixed task look_at camera',
        'hand_camera': 'native camera_link-mounted identity pose, fov pi/2, near0.01/far100'}
    result['native_initialization'] = ('unchanged native reset(seed), PandaWristCam table initialization '
        'and UniformPlacementSampler with both cube z rotations randomized')
    result['native_reward'] = 'unchanged native normalized_dense reward'
    result['official_demonstration_commit'] = MODES[mode]['official_demonstration_commit']
    if mode == 'pd_joint_delta_pos':
        result['command_fields']['environment_action'].update(
            units=['raw_normalized_policy_input'] * 8,
            policy_output='deterministic official actor_mean submitted unchanged to native env.step',
            declared_native_box=[-1, 1], raw_actor_output_may_exceed_declared_box=True,
            recording_clipping=False,
            arm_mapping='measured qpos + 0.1 * native clip(command,-1,1) radians; use_target=False',
            gripper_mapping='absolute finger target = 0.015 + 0.025 * native clip(command,-1,1) metres; finger2 mimics finger1')
    return result


def generate(spec, output_dir, emit):
    recipe, request, execution = spec['recipe'], spec['request'], spec['execution']
    mode = recipe.get('control_mode')
    fixed = dict(task_id='StackCube-v1', robot_id='panda_wristcam', method='POLICY_ROLLOUT',
                 backend_id='sapien', provider=PROVIDER)
    if (mode not in MODES or any(recipe.get(key) != value for key, value in fixed.items())
            or recipe.get('id') != MODES[mode]['recipe_id']):
        raise ValueError('Unregistered official StackCube PPO task/robot/controller binding')
    if importlib.metadata.version('mani-skill') != '3.0.1':
        raise ValueError('Official StackCube PPO requires ManiSkill 3.0.1')
    assets = verify_assets(execution['ppo_stack_native_assets'], mode)
    installed = importlib.metadata.distribution('mani-skill').locate_file('mani_skill').resolve()
    asset_root, cache_root = _runtime_paths(execution)
    if (installed != Path(assets['package_root']) or asset_root.resolve()
            != Path(assets['runtime_root']) / '.runtimes/assets/maniskill'):
        raise ValueError('StackCube PPO runtime paths differ from frozen execution')
    os.environ['MS_ASSET_DIR'] = str(asset_root)
    os.environ.setdefault('MPLCONFIGDIR', str(cache_root / 'matplotlib'))
    import gymnasium as gym
    import mani_skill.envs  # noqa: F401
    import torch
    from mani_skill.utils import download_asset
    from mani_skill.utils.registration import REGISTERED_ENVS
    from local_platform.runners.maniskill import task_metadata, _verify_native_task, _enable_gpu_physics
    if mode != 'pd_joint_delta_pos':
        import pytorch_kinematics as pk
        from lxml import etree
        deps = assets['ik_dependencies']
        if (Path(pk.__file__).resolve() != Path(deps['pytorch-kinematics']['module_root']) / '__init__.py'
                or Path(etree.__file__).resolve().parent != Path(deps['lxml']['module_root'])):
            raise ValueError('StackCube PPO imported IK dependencies from a different installed source')
    _verify_native_task(task_metadata('StackCube-v1'), REGISTERED_ENVS['StackCube-v1'])
    if not torch.cuda.is_available():
        raise ValueError('StackCube PPO requires GPU policy and simulation')
    torch.set_num_threads(1)
    _enable_gpu_physics(asset_root)
    policy = load_policy(assets, torch)
    previous_prompt = download_asset.prompt_yes_no
    def reject_download(message):
        raise RuntimeError('Missing installed StackCube PPO asset: ' + str(message))
    download_asset.prompt_yes_no = reject_download

    def candidate(index, seed, deadline, remaining_bytes):
        env = None
        buffer = EpisodeBuffer(min(int(request['max_steps']), HORIZON), remaining_bytes, deadline)
        try:
            env = gym.make('StackCube-v1', robot_uids='panda_wristcam', num_envs=1, obs_mode='state',
                control_mode=mode, reward_mode='normalized_dense', reconfiguration_freq=1,
                sim_backend='physx_cuda', render_backend='gpu', render_mode=None,
                sensor_configs={'width': 128, 'height': 128, 'shader_pack': 'minimal'}, max_episode_steps=HORIZON)
            native = env.unwrapped
            validate_native(native, assets, mode)
            policy.to(native.device)
            recording = RawPolicyRecordingEnv(env, buffer, seed, capture=capture)
            obs, _ = recording.reset(seed=seed)
            try:
                while True:
                    buffer.check()
                    policy_state(obs)
                    with torch.no_grad():
                        action = policy.actor_mean(obs)
                    obs, _, _, _, _ = recording.step(raw_command(action, mode))
            except CandidateStop as exc:
                if not exc.success:
                    raise
            arrays = buffer.finish()
            camera_quality = recording_quality(arrays, buffer.steps)
            quality = dict(native_success=True, native_success_definition=NATIVE_SUCCESS,
                steps=buffer.steps, complete_episode=True, finite=True, reward_available=True, initial_state_success=False, cameras=camera_quality)
            provenance = dict(backend='SAPIEN', runtime_version='3.0.1', provider=PROVIDER,
                policy_symbol='official ppo_fast.Agent.actor_mean', policy_source_sha256=assets['source']['sha256'],
                checkpoint_sha256=assets['checkpoint']['sha256'], metadata_sha256=assets['metadata']['sha256'],
                checkpoint_revision=REVISION, official_demonstration_commit=MODES[mode]['official_demonstration_commit'],
                policy_loading='unchanged official v3.0.1 layer_init+Agent AST; strict tensor-only checkpoint load',
                robot_id='panda_wristcam', camera_names=list(CAMERAS), control_mode=mode, sim_backend='physx_cuda', policy_observation_mode='state',
                policy_state_dimension=48, action_dimension=MODES[mode]['action_dimension'],
                deterministic_actor=True, raw_action_recording=True, recording_clipping=False,
                action_preprocessing='performed only by the unmodified official native controller',
                horizon=HORIZON, reward_mode='normalized_dense', native_environments=1,
                seed_scope={'environment': True, 'python': True, 'numpy': True, 'torch': True},
                initialization='native reset(seed), initial full state recorded in state__ fields',
                compatibility_scope='current v3.0.1 native compatibility; first-success episodes, not historical 1024-env evaluation')
            return arrays, profile(native, assets, mode), quality, provenance
        finally:
            if env is not None:
                env.close()
    try:
        return generation_loop(spec, output_dir, emit, candidate, torch=torch)
    finally:
        download_asset.prompt_yes_no = previous_prompt
