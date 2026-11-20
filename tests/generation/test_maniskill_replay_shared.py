"""Cross-provider checks for the shared replay controller and execution contracts."""
from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from local_platform.generation.maniskill_shared import replay_runtime, replay_validation

ROOT = Path(__file__).resolve().parents[2]
BINDINGS = {path.stem: json.loads(path.read_text())
            for path in sorted((ROOT / 'config/generation/maniskill-replay-profiles').glob('*.json'))}


@pytest.fixture
def controller_modules(monkeypatch):
    classes = {}
    for module, names in {
        'pd_joint_pos': ('PDJointPosController', 'PDJointPosControllerConfig',
                         'PDJointPosMimicController', 'PDJointPosMimicControllerConfig'),
        'pd_ee_pose': ('PDEEPosController', 'PDEEPosControllerConfig', 'PDEEPoseController', 'PDEEPoseControllerConfig'),
    }.items():
        path = 'mani_skill.agents.controllers.' + module
        source = ModuleType(path)
        for name in names:
            classes[name] = type(name, (SimpleNamespace,), {'__module__': path})
            setattr(source, name, classes[name])
        monkeypatch.setitem(sys.modules, path, source)
    return classes


def native_fixture(binding, classes):
    mode, robot = binding['control_mode'], binding['robot_id']
    arm_name = {'pd_joint_delta_pos': 'PDJointPosController', 'pd_ee_delta_pos': 'PDEEPosController',
                'pd_ee_delta_pose': 'PDEEPoseController'}[mode]
    urdf = '/fixed/' + ('panda_v2.urdf' if robot == 'panda' else 'panda_stick.urdf')
    drive = dict(normalize_action=True, use_target=False, interpolate=False, drive_mode='force',
                 stiffness=1000, damping=100, force_limit=100, friction=0)
    arm_config = dict(drive, joint_names=replay_validation.ARM, use_delta=True)
    arm_width = 7 if mode == 'pd_joint_delta_pos' else 3 if mode == 'pd_ee_delta_pos' else 6
    if mode == 'pd_joint_delta_pos':
        arm_config.update(lower=-.1, upper=.1)
    else:
        arm_config.update(frame='root_translation' if mode == 'pd_ee_delta_pos' else 'root_translation:root_aligned_body_rotation',
            root_link_name=None, ee_link='panda_hand_tcp', pos_lower=-.1, pos_upper=.1, rot_lower=-.1, rot_upper=.1,
            delta_solver_config={'type': 'levenberg_marquardt', 'alpha': 1.0}, urdf_path=urdf)
    arm = classes[arm_name](config=classes[arm_name + 'Config'](**arm_config), kinematics=SimpleNamespace(use_gpu_ik=True))
    controllers, mapping = {'arm': arm}, {'arm': (0, arm_width)}
    joints = list(replay_validation.ARM)
    if robot == 'panda':
        joints += replay_validation.FINGERS
        controllers['gripper'] = classes['PDJointPosMimicController'](
            config=classes['PDJointPosMimicControllerConfig'](**dict(drive,
                joint_names=replay_validation.FINGERS, use_delta=False, lower=-.01, upper=.04,
                mimic={'panda_finger_joint2': {'joint': 'panda_finger_joint1'}})), control_joint_indices=np.array([0]))
        mapping['gripper'] = (arm_width, arm_width + 1)
    agent = SimpleNamespace(uid=robot, control_mode=mode, arm_joint_names=replay_validation.ARM,
        ee_link_name='panda_hand_tcp', urdf_path=urdf, controller=SimpleNamespace(controllers=controllers, action_mapping=mapping),
        robot=SimpleNamespace(get_active_joints=lambda: [SimpleNamespace(name=name) for name in joints]))
    dimension = binding['action_dimension']
    native = SimpleNamespace(agent=agent, control_mode=mode, obs_mode='rgb', gpu_sim_enabled=True,
        num_envs=1, control_freq=20, sim_freq=100, single_action_space=SimpleNamespace(shape=(dimension,),
            dtype=np.float32, low=-np.ones(dimension), high=np.ones(dimension)), **binding['runtime']['native_task_constants'])
    asset_robot = {'urdf_paths': {robot: urdf}} if binding['assets']['robot_identity'] == 'source_registry' else {'urdf_path': urdf}
    return native, {'robot': asset_robot}


@pytest.mark.parametrize('key', BINDINGS)
def test_every_provider_accepts_its_actual_mode_controller_classes(key, controller_modules):
    binding = BINDINGS[key]
    runtime = importlib.import_module('local_platform.generation.' + key + '.runtime')
    native, assets = native_fixture(binding, controller_modules)
    # Resolve through the actual import path: do not stub the controller lookup itself.
    types = runtime.native_controller_types()
    assert types[0] is type(native.agent.controller.controllers['arm'])
    assert types[1] is type(native.agent.controller.controllers['arm'].config)
    runtime.validate_native(native, assets)


MUTATIONS = [(key, mutation) for key, binding in BINDINGS.items()
             for mutation in ('same_name_arm', 'same_name_config', 'subclass_arm', 'dtype', 'stiffness')
             + (('same_name_gripper', 'same_name_gripper_config') if binding['robot_id'] == 'panda' else ())]


@pytest.mark.parametrize('key,mutation', MUTATIONS)
def test_every_provider_rejects_spoofed_types_and_changed_controller_contracts(key, mutation, controller_modules):
    runtime = importlib.import_module('local_platform.generation.' + key + '.runtime')
    native, assets = native_fixture(BINDINGS[key], controller_modules)
    arm = native.agent.controller.controllers['arm']
    if mutation == 'dtype':
        native.single_action_space.dtype = np.float64
    elif mutation == 'stiffness':
        arm.config.stiffness = 500
    else:
        target = arm
        if mutation == 'same_name_config':
            target = arm.config
        elif mutation.startswith('same_name_gripper'):
            target = native.agent.controller.controllers['gripper']
            if mutation.endswith('_config'):
                target = target.config
        base = type(target) if mutation == 'subclass_arm' else SimpleNamespace
        target.__class__ = type(type(target).__name__, (base,), {})
    with pytest.raises(ValueError):
        runtime.validate_native(native, assets)


@pytest.mark.parametrize('key', BINDINGS)
@pytest.mark.parametrize('failure', [None, 'validate', 'episode'])
def test_shared_generation_preserves_binding_and_reclaims_environment(monkeypatch, tmp_path, key, failure):
    binding = deepcopy(BINDINGS[key])
    parameters = binding['runtime']
    package = tmp_path / 'mani_skill'
    runtime_root = tmp_path / 'installation'
    asset_root = runtime_root / '.runtimes/assets/maniskill'
    package.mkdir(); asset_root.mkdir(parents=True)
    assets = {'package_root': str(package), 'runtime_root': str(runtime_root)}
    modules = dict(binding['assets']['dependencies'])
    if parameters['verify_numpy_overlay']:
        modules.update(binding['assets']['dependency_metadata'])
    dependency_paths = {name: tmp_path / 'deps' / module for name, module in modules.items()}
    if parameters['dependency_field']:
        assets[parameters['dependency_field']] = {name: {'module_root': str(path)} for name, path in dependency_paths.items()}
    imported = {module: SimpleNamespace(__file__=str(dependency_paths[name] / '__init__.py')) for name, module in modules.items()}
    imported.update({module: SimpleNamespace(__file__=str(dependency_paths[name] / (module.rsplit('.', 1)[-1] + '.so')))
                     for name, module in parameters['dependency_submodules'].items()})
    imported['mani_skill'] = SimpleNamespace(__file__=str(package / '__init__.py'))
    monkeypatch.setattr(replay_runtime.importlib, 'import_module', lambda name: imported[name])
    monkeypatch.setattr(replay_runtime.importlib.metadata, 'version', lambda _: '3.0.1')
    monkeypatch.setattr(replay_runtime.importlib.metadata, 'distribution', lambda _: SimpleNamespace(locate_file=lambda _: package))
    if parameters['verify_numpy_overlay']:
        monkeypatch.setattr(replay_runtime.np, '__version__', '1.26.4')
    prompt = lambda *_: True
    download = SimpleNamespace(prompt_yes_no=prompt)
    monkeypatch.setitem(sys.modules, 'mani_skill', ModuleType('mani_skill'))
    monkeypatch.setitem(sys.modules, 'mani_skill.envs', ModuleType('mani_skill.envs'))
    monkeypatch.setitem(sys.modules, 'mani_skill.utils', SimpleNamespace(download_asset=download))
    monkeypatch.setitem(sys.modules, 'mani_skill.utils.registration', SimpleNamespace(REGISTERED_ENVS={binding['task_id']: object()}))
    monkeypatch.setitem(sys.modules, 'torch', SimpleNamespace(cuda=SimpleNamespace(is_available=lambda: True), set_num_threads=lambda _: None))
    from local_platform.runners import maniskill
    monkeypatch.setattr(maniskill, 'task_metadata', lambda task: task)
    monkeypatch.setattr(maniskill, '_verify_native_task', lambda *_: None)
    monkeypatch.setattr(maniskill, '_enable_gpu_physics', lambda *_: None)
    events, options = [], []
    env = SimpleNamespace(unwrapped=object(), close=lambda: events.append('close'))
    def make(task, **kwargs):
        options.append((task, kwargs))
        return env
    monkeypatch.setitem(sys.modules, 'gymnasium', SimpleNamespace(make=make))
    episode = {'key': 'traj_42', 'seed': 42, 'source_success': True}
    source = {'source': {'id': binding['source_id'], 'sha256': 'source', 'source_family_policy': 'fixed',
                        'source_revision': 'revision', 'archive': {'sha256': 'archive'}, 'reset_policy': 'one restore'},
              'files': {'trajectory.h5': {'sha256': 'h5'}, 'trajectory.json': {'sha256': 'metadata'}},
              'source_metadata': {'commit_info': {'commit_id': 'official'}}}
    monkeypatch.setattr(replay_runtime, 'selected_episode', lambda *_: episode)
    actions = np.zeros((2, binding['action_dimension']), np.float32)
    replay = {field: 0 for field in parameters['replay_metrics'].values()}
    def validate(native, frozen):
        assert native is env.unwrapped and frozen is assets
        events.append('validate')
        if failure == 'validate':
            raise ValueError('native validation failure')
    def run(environment, selected_actions, initial, selected_episode, buffer):
        assert environment is env and selected_actions is actions and selected_episode is episode
        events.append('episode')
        if failure == 'episode':
            raise ValueError('native episode failure')
        buffer.reset({'obs__qpos': np.zeros(1)})
        for step, command in enumerate(selected_actions, start=1):
            buffer.record(command, {'obs__qpos': np.zeros(1)}, 0.0, False, False, step == len(selected_actions), step)
        return {'recorded': True}, replay
    def loop(spec, output_dir, emit, candidate, **kwargs):
        with pytest.raises(RuntimeError, match='cannot download'):
            download.prompt_yes_no('missing asset')
        return candidate(0, 1, float('inf'), 1024**2)
    spec = {'recipe': {'task_id': binding['task_id']}, 'request': {'max_steps': binding['horizon']},
            'execution': {parameters['asset_key']: assets, 'asset_root': str(asset_root), 'cache_root': str(tmp_path / 'cache')}}
    def execute():
        return replay_runtime.generate(spec, tmp_path, lambda *_: None, binding=binding,
            verify_source=lambda _: source, verify_assets=lambda frozen: frozen,
            load_episode=lambda *_: (actions, {}), validate_native=validate, run_episode=run,
            profile=lambda *_: {'task': binding['task_id']}, loop=loop)
    if failure:
        with pytest.raises(ValueError, match='native .* failure'):
            execute()
    else:
        arrays, profile, quality, evidence = execute()
        assert arrays == {'recorded': True} and profile == {'task': binding['task_id']}
        assert quality['native_success_definition'] == parameters['profile']['native_success_definition']
        assert evidence['provider'] == binding['provider'] and evidence['source_episode'] == 'traj_42'
        assert evidence['source_steps'] == 2 and evidence['initial_state_restore_count'] == 1
        assert all(evidence[name] == value for name, value in parameters['provenance'].items())
    assert events[-1] == 'close' and events.count('close') == 1
    assert download.prompt_yes_no is prompt
    assert options[0][0] == binding['task_id']
    assert options[0][1]['control_mode'] == binding['control_mode']
    assert options[0][1]['robot_uids'] == binding['robot_id']
    assert options[0][1]['num_envs'] == 1 and options[0][1]['max_episode_steps'] == binding['horizon']
