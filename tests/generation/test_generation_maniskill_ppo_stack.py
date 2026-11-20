"""StackCube keeps the official state/action contract and its distinct 50-step horizon."""
import builtins
from contextlib import nullcontext
import hashlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from tests.generation.ppo_native_types import CONTROLLERS, native_controller_types as native_controller_types

from local_platform.generation import catalog, native_ppo_stack, provider_registry
from local_platform.generation.native_ppo_stack import assets, policy
from local_platform.generation.maniskill_shared.common import ManiSkillTrajectory
from local_platform.generation.native import CandidateStop
from local_platform.generation.acceptance import admission_evidence_fields
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity

MODES = ('pd_ee_delta_pos', 'pd_ee_delta_pose', 'pd_joint_delta_pos')


def test_capture_preserves_native_state48_and_rgb_without_reordering(monkeypatch):
    state = np.arange(48, dtype=np.float32)[None, :]
    sensor = {name: {'rgb': np.zeros((1, 128, 128, 3), dtype=np.uint8)} for name in native_ppo_stack.CAMERAS}
    env = NS(unwrapped=NS(_get_obs_sensor_data=lambda: sensor))

    def frame(actual_env, obs):
        assert actual_env is env and obs['sensor_data'] is sensor
        return {'obs__rgb_' + name: sensor[name]['rgb'][0] for name in native_ppo_stack.CAMERAS}

    monkeypatch.setattr(native_ppo_stack, 'observation_frame', frame)
    recorded = native_ppo_stack.capture(env, state)
    np.testing.assert_array_equal(recorded['obs__policy_state'], state[0])
    assert not np.shares_memory(recorded['obs__policy_state'], state)
    assert recorded['obs__rgb_base_camera'].shape == (128, 128, 3)
    state[:] = -1
    assert recorded['obs__policy_state'][47] == 47
    for invalid in (np.zeros((1, 54), dtype=np.float32), np.zeros((1, 35), dtype=np.float32),
                    np.zeros(48, dtype=np.float32), np.zeros((2, 48), dtype=np.float32),
                    np.zeros((1, 48), dtype=np.float64), np.full((1, 48), np.nan, dtype=np.float32)):
        with pytest.raises(ValueError):
            native_ppo_stack.policy_state(invalid)


def test_all_modes_record_and_submit_exact_actor_values_with_native_success():
    for mode, dimension in zip(MODES, (4, 7, 8)):
        raw = np.linspace(-3, 4, dimension, dtype=np.float32)[None, :]

        class Env:
            single_action_space = NS(shape=(dimension,))
            control_timestep = .05
            received = []

            @property
            def unwrapped(self):
                return self

            def reset(self, *, seed):
                return np.zeros((1, 48), dtype=np.float32), {'success': False}

            def step(self, command):
                self.received.append(command.copy())
                # Only native success ends the recording; no alternate success predicate.
                return np.ones((1, 48), dtype=np.float32), 1., False, True, {
                    'success': True, 'is_robot_static': False, 'is_grasped': False}

        env = Env()
        buffer = ManiSkillTrajectory(max_steps=50, max_bytes=4096, deadline=float('inf'))
        recorder = native_ppo_stack.RawPolicyRecordingEnv(env, buffer, seed=42,
            capture=lambda env, obs: {'obs__policy_state': native_ppo_stack.policy_state(obs)})
        recorder.reset(seed=42)
        recorder.step(native_ppo_stack.raw_command(raw, mode))
        assert recorder.success
        np.testing.assert_array_equal(env.received[0], raw[0])
        result = buffer.finish()
        np.testing.assert_array_equal(result['command__environment_action'], raw)
        assert result['obs__policy_state'].shape == (2, 48)
        assert not buffer.frames[-1]['state__native_terminated'] and buffer.frames[-1]['state__native_truncated']
        with pytest.raises(CandidateStop, match='episode_already_completed'):
            recorder.step(native_ppo_stack.raw_command(raw, mode))
        assert len(env.received) == 1
        for invalid in (raw.astype(np.float64), raw[0], np.full_like(raw, np.inf)):
            with pytest.raises(ValueError):
                native_ppo_stack.raw_command(invalid, mode)
        description = native_ppo_stack.profile(NS(control_freq=20, sim_freq=100), {'ik_dependencies': {}}, mode)
        fields = description['observation_fields']['policy_state']
        assert [(x['field'], x['offset_start'], x['offset_stop_exclusive']) for x in fields['fields_in_order']] == [
            ('agent.qpos', 0, 9), ('agent.qvel', 9, 18), ('extra.tcp_pose', 18, 25),
            ('extra.cubeA_pose', 25, 32), ('extra.cubeB_pose', 32, 39),
            ('extra.tcp_to_cubeA_pos', 39, 42), ('extra.tcp_to_cubeB_pos', 42, 45),
            ('extra.cubeA_to_cubeB_pos', 45, 48)]
        assert fields['dimension'] == 48
        assert description['end_condition'] == 'run the full evaluation horizon and retain transitions through the last native success'
        assert 'not grasped' in description['native_success_definition']
        assert 'static' in description['native_success_definition']
        assert 'UniformPlacementSampler' in description['native_initialization']
        assert description['robot_id'] == 'panda_wristcam'
        assert description['camera_names'] == ['base_camera', 'hand_camera']
        assert not description['command_fields']['environment_action']['recording_clipping']


def test_generate_can_reach_native_success_at_step50_without_task_mutation(monkeypatch, tmp_path):
    """Exercise the generation loop with an inert fake native module, without simulation."""
    from local_platform.runners import maniskill
    runtime = tmp_path / 'runtime'
    package = tmp_path / 'mani_skill'
    asset_root = runtime / '.runtimes/assets/maniskill'
    monkeypatch.setenv('MS_ASSET_DIR', str(asset_root))
    monkeypatch.setenv('MPLCONFIGDIR', str(tmp_path / 'matplotlib'))
    binding = dict(package_root=str(package), runtime_root=str(runtime), source={'sha256': 'source-fixture'},
                   checkpoint={'sha256': 'checkpoint-fixture'}, metadata={'sha256': 'metadata-fixture'})
    raw = np.linspace(-3, 4, 8, dtype=np.float32)[None, :]
    observed = {}

    class Env:
        single_action_space = NS(shape=(8,))
        control_timestep = .05
        control_freq = 20
        sim_freq = 100
        device = 'fixture-device'
        steps = 0
        closed = False

        @property
        def unwrapped(self):
            return self

        def reset(self, *, seed):
            assert seed == 42
            return np.zeros((1, 48), dtype=np.float32), {'success': False}

        def step(self, command):
            np.testing.assert_array_equal(command, raw[0])
            self.steps += 1
            return np.full((1, 48), self.steps, dtype=np.float32), .25, False, self.steps == 50, {
                'success': self.steps == 50}

        def close(self):
            self.closed = True

    env = Env()

    def make(task, **kwargs):
        observed.update(task=task, **kwargs)
        return env

    download = NS(prompt_yes_no=object())
    original_prompt = download.prompt_yes_no
    torch = NS(cuda=NS(is_available=lambda: True), set_num_threads=lambda _: None, no_grad=nullcontext)
    modules = {'gymnasium': NS(make=make), 'torch': torch, 'mani_skill.envs': NS(),
               'mani_skill.utils': NS(download_asset=download),
               'mani_skill.utils.registration': NS(REGISTERED_ENVS={'StackCube-v1': object()})}
    original_import = builtins.__import__

    def fake_native(name, *args, **kwargs):
        return modules[name] if name in modules else original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', fake_native)
    monkeypatch.setattr(native_ppo_stack.importlib.metadata, 'version', lambda _: '3.0.1')
    monkeypatch.setattr(native_ppo_stack.importlib.metadata, 'distribution', lambda _: NS(locate_file=lambda _: package))
    monkeypatch.setattr(native_ppo_stack, '_runtime_paths', lambda _: (asset_root, tmp_path))
    monkeypatch.setattr(native_ppo_stack, 'verify_assets', lambda expected, mode: binding)
    monkeypatch.setattr(native_ppo_stack, 'validate_native', lambda *args: None)
    monkeypatch.setattr(native_ppo_stack, 'load_policy', lambda *args: NS(to=lambda _: None, actor_mean=lambda obs: raw))
    monkeypatch.setattr(native_ppo_stack, 'capture', lambda env, obs: {
        'obs__policy_state': native_ppo_stack.policy_state(obs),
        **{'obs__rgb_' + name: np.full((128, 128, 3), env.steps, dtype=np.uint8) for name in native_ppo_stack.CAMERAS}})
    monkeypatch.setattr(maniskill, '_verify_native_task', lambda *args: None)
    monkeypatch.setattr(maniskill, '_enable_gpu_physics', lambda *args: None)
    monkeypatch.setattr(native_ppo_stack, 'generation_loop',
                        lambda spec, output, emit, candidate, **kwargs: candidate(0, 42, float('inf'), 20000000))
    mode = 'pd_joint_delta_pos'
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='StackCube-v1', robot_id='panda_wristcam',
                  method='POLICY_ROLLOUT', backend_id='sapien', provider=native_ppo_stack.PROVIDER, control_mode=mode)
    data, profile, quality, provenance = native_ppo_stack.generate(dict(recipe=recipe,
        request={'max_steps': 100}, execution={'ppo_stack_native_assets': binding}), tmp_path, None)
    assert env.steps == 50 and env.closed
    assert observed['task'] == 'StackCube-v1' and observed['max_episode_steps'] == 50
    assert observed['reward_mode'] == 'normalized_dense' and observed['num_envs'] == 1
    assert observed['sim_backend'] == 'physx_cuda' and observed['robot_uids'] == 'panda_wristcam'
    assert data['obs__policy_state'].shape == (51, 48)
    np.testing.assert_array_equal(data['command__environment_action'], np.repeat(raw, 50, axis=0))
    assert quality['native_success'] and provenance['horizon'] == 50 and provenance['policy_state_dimension'] == 48
    assert all(row['frames'] == 51 and row['changed_from_initial'] for row in quality['cameras'].values())
    assert download.prompt_yes_no is original_prompt


def test_wrong_task_robot_recipe_rejected_before_native_import(monkeypatch):
    mode = MODES[0]
    recipe = dict(id=assets.MODES[mode]['recipe_id'], task_id='StackCube-v1', robot_id='panda_wristcam',
                  provider=native_ppo_stack.PROVIDER, method='POLICY_ROLLOUT', backend_id='sapien', control_mode=mode)
    original_import = builtins.__import__

    def without_native(name, *args, **kwargs):
        if name.split('.')[0] in {'torch', 'mani_skill', 'sapien', 'gymnasium'}:
            pytest.fail('Invalid binding attempted native import: ' + name)
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', without_native)
    for key, value in [('task_id', 'PokeCube-v1'), ('robot_id', 'panda'), ('control_mode', 'pd_joint_pos'),
                       ('id', 'maniskill.PickCube-v1.panda.ppo.pd_ee_delta_pos.v1')]:
        with pytest.raises(ValueError, match='binding'):
            native_ppo_stack.generate(dict(recipe=dict(recipe, **{key: value}), request={}, execution={}), None, None)


@pytest.mark.parametrize('damage', [None, 'observation54', 'extra_tensor', 'float64', 'nonfinite'])
def test_policy_load_is_tensor_only_strict_original_agent48(tmp_path, monkeypatch, damage):
    mode = 'pd_ee_delta_pose'
    body = b'StackCube synthetic checkpoint'
    checkpoint = tmp_path / 'model.pt'
    checkpoint.write_bytes(body)
    fixed = dict(assets.MODES[mode], checkpoint_bytes=len(body), checkpoint_sha256=hashlib.sha256(body).hexdigest())
    monkeypatch.setitem(assets.MODES, mode, fixed)
    calls = []

    class Tensor:
        def __init__(self, data):
            self.data, self.shape, self.dtype = data, data.shape, data.dtype

    weights = {'actor.weight': Tensor(np.zeros((7, 48), dtype=np.float32))}
    if damage == 'observation54':
        weights['actor.weight'] = Tensor(np.zeros((7, 54), dtype=np.float32))
    elif damage == 'extra_tensor':
        weights['unknown'] = Tensor(np.zeros(1, dtype=np.float32))
    elif damage == 'float64':
        weights['actor.weight'] = Tensor(np.zeros((7, 48), dtype=np.float64))
    elif damage == 'nonfinite':
        weights['actor.weight'].data[0, 0] = np.inf

    class Agent:
        def __init__(self, n_obs, n_act, device):
            calls.append((n_obs, n_act, device))
            self.expected = {'actor.weight': Tensor(np.zeros((n_act, n_obs), dtype=np.float32))}

        def state_dict(self):
            return self.expected

        def load_state_dict(self, actual, *, strict):
            assert actual is weights and strict is True
            self.loaded = True

        def eval(self):
            self.evaluation = True

        def requires_grad_(self, enabled):
            self.grad_enabled = enabled

    def load(stream, *, map_location, weights_only):
        assert stream.read() == body and map_location == 'cpu' and weights_only is True
        return weights

    torch = NS(Tensor=Tensor, isfinite=lambda value: np.isfinite(value.data), load=load)
    monkeypatch.setattr(policy, 'load_agent_class', lambda source, actual_torch: Agent)
    binding = {'control_mode': mode, 'checkpoint': {'path': str(checkpoint)}, 'source': {'path': '/official/ppo_fast.py'}}
    if damage:
        with pytest.raises(ValueError, match='tensor schema or finite values'):
            policy.load_policy(binding, torch)
    else:
        loaded = policy.load_policy(binding, torch)
        assert loaded.loaded and loaded.evaluation and loaded.grad_enabled is False
    assert calls == [(48, 7, 'cpu')]
    checkpoint.write_bytes(b'x' * len(body))
    with pytest.raises(ValueError, match='checkpoint SHA256'):
        policy.load_policy(binding, object())


@pytest.mark.parametrize('damage', ['metadata', 'native_source'])
def test_wrong_metadata_or_task_source_cannot_reach_scene_loading(tmp_path, monkeypatch, damage):
    mode = 'pd_joint_delta_pos'
    fixed = assets.MODES[mode]
    package = tmp_path / 'mani_skill'

    def bound_file(path, root, fresh):
        if path.name == fixed['checkpoint_name']:
            digest, size = fixed['checkpoint_sha256'], fixed['checkpoint_bytes']
        elif path.name == fixed['metadata_name']:
            digest, size = fixed['metadata_sha256'], fixed['metadata_bytes']
            if damage == 'metadata':
                digest = '0' * 64
        elif path.name == 'ppo_fast.py':
            digest, size = assets.SOURCE_SHA256, 1
        else:
            digest, size = assets.NATIVE_SHA256[path.relative_to(package).as_posix()], 1
            if path.name == 'stack_cube.py' and damage == 'native_source':
                digest = '0' * 64
        return {'path': str(path), 'sha256': digest, 'size_bytes': size}

    monkeypatch.setattr(assets, '_file', bound_file)
    with pytest.raises(ValueError, match='official metadata' if damage == 'metadata' else 'native source'):
        assets.asset_identity(tmp_path, package / 'assets', mode, fresh=True)


def test_three_recipes_require_matching_current_identity_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(tmp_path / 'mani_skill/assets')))
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    identities = {mode: {'model_metadata_native': 'stack48', 'mode': mode} for mode in MODES}
    monkeypatch.setattr(assets, 'asset_identity', lambda runtime, package, mode, **kwargs: identities[mode])
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'missing_assets', lambda *args: [])
    ids = [assets.MODES[mode]['recipe_id'] for mode in MODES]
    get_items = lambda: catalog.get_catalog(recipe_ids=ids)['items']
    items = get_items()
    assert len(items) == 3 and all(not item['available'] for item in items)
    assert all(item['task_id'] == 'StackCube-v1' and item['provider'] == native_ppo_stack.PROVIDER for item in items)
    first = items[0]
    evidence[first['id']] = dict(identity_sha256=first['identity_sha256'], accepted_episodes=1,
        **admission_evidence_fields(1, 10, shortfall_reason='candidate_budget'))
    admitted = get_items()
    assert [item['id'] for item in admitted if item['available']] == [first['id']]
    assert next(item for item in admitted if item['id'] == first['id'])['validation_status'] == 'validated_partial'
    identities[first['control_mode']]['model_metadata_native'] = 'changed'
    assert all(not item['available'] for item in get_items())
    assert provider_registry.load_provider(native_ppo_stack.PROVIDER) is native_ppo_stack


def test_previous_official_provider_identities_are_retired_after_layout_migration():
    expected = {
        'maniskill_motionplanning': '138ce2fc214ddbc299fc06a9f9b518c6b9dd03749e563c475d3e1a2fc4596ab0',
        'maniskill_so100_motionplanning': 'ec268b253d4d504a6af0b6c1ab6606bf835ee95511cad2739dc39208e59e0b24',
        'maniskill_xarm6_motionplanning': 'f40d4caf30cd5264f6364bb18395c2480d1de7158c257cd05fff92d386140097',
        'maniskill_official_ppo_pull': 'd2bba8876db53aa59cfed3a853fe0f0267baaa2252c8696767448e0119414ed7',
        'maniskill_official_ppo': '60921b5c46198ce162dc5bb1090d5fad52691a683772d299bf96e6a3d031bdad',
        'maniskill_official_ppo_ee': 'f8b7a0b369b8895f88d2adcbc6a9ea7477f586836fc6d299c12c41217826b5db',
        'maniskill_official_ppo_push': '3df50ac4e361e11e5f4bdecaccf91a69133a67374576d121d794f52c81c5b6ac',
        'maniskill_official_ppo_poke': '3ef683d20d17fef6a3c0d049b4b6adbcaef24484a4280dd4c5caf6e3fb085734',
    }
    expected['maniskill_official_ppo_roll'] = '274bcf4491803b869245fb64c30f5e60a806032fcac51ec9ea5406ea4a82aef0'
    assert {name: retired_provider_identity(name) for name in expected} == expected


def native_fixture(mode):
    """Only structures are simulated; no robotics package or GPU is imported."""
    n = assets.MODES[mode]['action_dimension']
    joints = native_ppo_stack.ARM_JOINTS
    fingers = native_ppo_stack.FINGER_JOINTS
    robot = NS(get_active_joints=lambda: [NS(name=x) for x in joints + fingers],
               links_map={'camera_link': object()})
    common = dict(joint_names=joints, use_delta=True, use_target=False, interpolate=False,
                  normalize_action=True, drive_mode='force')
    if mode == 'pd_joint_delta_pos':
        arm = CONTROLLERS['PDJointPosController']()
        arm.config = NS(**common, lower=-.1, upper=.1)
    else:
        arm = CONTROLLERS[assets.MODES[mode]['controller_class']]()
        arm.config = NS(**common, frame=assets.MODES[mode]['frame'], root_link_name=None,
            ee_link='panda_hand_tcp', pos_lower=-.1, pos_upper=.1, rot_lower=-.1, rot_upper=.1,
            delta_solver_config={'type':'levenberg_marquardt','alpha':1.0}, urdf_path='/native/panda_v3.urdf')
        arm.kinematics = NS(use_gpu_ik=True)
    gripper = CONTROLLERS['PDJointPosMimicController'](config=NS(joint_names=fingers, normalize_action=True, use_delta=False,
        use_target=False, interpolate=False, drive_mode='force', lower=-.01, upper=.04,
        mimic={'panda_finger_joint2': {'joint':'panda_finger_joint1'}}), control_joint_indices=np.array([0]))
    identity = NS(raw_pose=np.array([[0, 0, 0, 1, 0, 0, 0]], dtype=np.float32))
    base_pose = NS(raw_pose=np.array([[.3, 0, .6, 1, 0, 0, 0]], dtype=np.float32))
    cameras = {name: NS(uid=name, width=128, height=128, fov=np.pi/2, near=.01, far=100,
        intrinsic=None, shader_pack='minimal', entity_uid=None,
        mount=robot.links_map['camera_link'] if name=='hand_camera' else None,
        pose=identity if name=='hand_camera' else base_pose) for name in native_ppo_stack.CAMERAS}
    native = NS(agent=NS(uid='panda_wristcam', urdf_path='/native/panda_v3.urdf', robot=robot,
        arm_joint_names=joints, controller=NS(controllers={'arm':arm, 'gripper':gripper},
        action_mapping={'arm':(0,n-1),'gripper':(n-1,n)})), control_mode=mode, obs_mode='state',
        gpu_sim_enabled=True, num_envs=1, single_action_space=NS(shape=(n,), low=np.full(n,-1),high=np.ones(n)),
        _sensor_configs=cameras, _sensors={k:NS(config=v) for k,v in cameras.items()},
        _default_sensor_configs=[NS(uid='base_camera', pose=NS(raw_pose=base_pose.raw_pose.copy()))])
    return native, {'robot_uid':'panda_wristcam','urdf_path':'/native/panda_v3.urdf'}


@pytest.mark.parametrize('mode', MODES)
def test_native_wristcam_controller_and_camera_binding_rejects_mutations(mode):
    native, binding = native_fixture(mode)
    native_ppo_stack.validate_native(native, binding, mode)
    mutations = [
        lambda n,b: setattr(n.agent,'uid','panda'),
        lambda n,b: b.update(robot_uid='panda'),
        lambda n,b: setattr(n.agent,'urdf_path','/native/panda_v2.urdf'),
        lambda n,b: setattr(n,'gpu_sim_enabled',False),
        lambda n,b: setattr(n.agent.controller.controllers['arm'].config,'use_target',True),
        lambda n,b: setattr(n.agent.controller.controllers['gripper'].config,'use_delta',True),
        lambda n,b: n._sensors.pop('hand_camera'),
        lambda n,b: setattr(n._sensor_configs['hand_camera'],'mount',object()),
        lambda n,b: setattr(n._sensor_configs['hand_camera'],'width',64),
        lambda n,b: setattr(n._sensor_configs['base_camera'],'pose',NS(raw_pose=np.ones((1,7)))),
    ]
    if mode != 'pd_joint_delta_pos':
        mutations += [lambda n,b: setattr(n.agent.controller.controllers['arm'].kinematics,'use_gpu_ik',False),
                      lambda n,b: setattr(n.agent.controller.controllers['arm'].config,'frame','body_translation')]
    for mutate in mutations:
        native, binding = native_fixture(mode)
        mutate(native, binding)
        with pytest.raises(ValueError):
            native_ppo_stack.validate_native(native, binding, mode)


def test_each_camera_requires_full_frames_and_independent_quality(monkeypatch):
    data={name: np.zeros((3,128,128,3), dtype=np.uint8) for name in native_ppo_stack.CAMERAS}
    data['base_camera'][1,2,3,1]=25
    data['hand_camera'][0,1,2,2]=40
    data['hand_camera'][2,4,5,0]=90
    arrays={'obs__rgb_'+name: images for name,images in data.items()}
    quality=native_ppo_stack.recording_quality(arrays,2)
    assert all(q['frames']==3 and q['changed_from_initial'] for q in quality.values())
    data['hand_camera'][:]=data['hand_camera'][0]
    quality=native_ppo_stack.recording_quality(arrays,2)
    assert quality['base_camera']['changed_from_initial'] and not quality['hand_camera']['changed_from_initial']
    arrays['obs__rgb_hand_camera']=arrays['obs__rgb_hand_camera'][:-1]
    with pytest.raises(ValueError, match='T\\+1'):
        native_ppo_stack.recording_quality(arrays,2)
    env=NS(unwrapped=NS(_get_obs_sensor_data=lambda: {}))
    for damage in ['missing', 'float', 'resolution']:
        frame={'obs__rgb_'+name: np.zeros((128,128,3),dtype=np.uint8) for name in native_ppo_stack.CAMERAS}
        if damage=='missing':frame.pop('obs__rgb_hand_camera')
        elif damage=='float':frame['obs__rgb_hand_camera']=frame['obs__rgb_hand_camera'].astype(np.float32)
        else:frame['obs__rgb_hand_camera']=frame['obs__rgb_hand_camera'][:64]
        monkeypatch.setattr(native_ppo_stack,'observation_frame',lambda env,obs:frame)
        with pytest.raises(ValueError,match='both cameras'):
            native_ppo_stack.capture(env,np.zeros((1,48),dtype=np.float32))
