"""Official xArm6 bindings, raw-angle controls and frozen external assets."""
import hashlib
import struct
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.generation import catalog, native_xarm6, provider_registry
from local_platform.generation.native_xarm6 import assets as asset_module
from local_platform.generation.native_xarm6.assets import ARM_JOINTS, COMMAND_JOINTS, FINGER_JOINTS, PASSIVE_JOINTS
from tests.generation.runtime_layout_identity_baseline import retired_provider_identity


@pytest.fixture
def assets(tmp_path, monkeypatch):
    runtime = tmp_path / 'runtime'
    external = runtime / '.runtimes/assets/maniskill'
    package = tmp_path / 'mani_skill'
    robot = external / 'data/robots/xarm6'
    robot.mkdir(parents=True)
    source = 'examples/motionplanning/xarm6/run.py'
    path = package / source
    path.parent.mkdir(parents=True)
    path.write_bytes(b'# reviewed source fixture\n')
    monkeypatch.setattr(asset_module, 'SOURCE_SHA256', {source: hashlib.sha256(path.read_bytes()).hexdigest()})
    joints = ''.join(f'<joint name="{name}" type="revolute"><limit lower="{0 if name in FINGER_JOINTS else -2}" upper="{.8 if name in FINGER_JOINTS else 2}"/></joint>'
                     for name in ARM_JOINTS + FINGER_JOINTS + PASSIVE_JOINTS)
    (robot / 'xarm6_robotiq.urdf').write_text('<robot>' + joints + '<mesh filename="mesh.stl"/></robot>')
    (robot / 'xarm6_robotiq.srdf').write_text('<robot/>')
    (robot / 'mesh.stl').write_bytes(b'fixture mesh')
    for name in asset_module.PACKAGE_TREES.values():
        (package / name).mkdir(parents=True)
    body = b'{"asset":{"version":"2.0"}}'; body += b' ' * (-len(body) % 4)
    (package / asset_module.PACKAGE_TREES['table'] / 'table.glb').write_bytes(
        struct.pack('<III', 0x46546c67, 2, len(body) + 20) + struct.pack('<II', len(body), 0x4e4f534a) + body)
    (package / asset_module.PACKAGE_TREES['ground'] / 'grid_texture.png').write_bytes(b'fixture texture')
    return asset_module.asset_identity(external, package / 'assets'), runtime


def native(identity):
    def controller(names, values, shape):
        return NS(config=NS(joint_names=names.copy(), normalize_action=False, use_delta=False, use_target=False,
            interpolate=False, drive_mode='force', lower=None, upper=None,
            **dict(zip(('stiffness', 'damping', 'force_limit', 'friction'), values))), single_action_space=NS(shape=shape))
    arm = controller(ARM_JOINTS, (1e4, 1e3, 100, .1), (6,))
    gripper = controller(FINGER_JOINTS, (1e5, 2000, .1, 1), (1,))
    gripper.config.mimic = {'left_outer_knuckle_joint': {'joint': 'right_outer_knuckle_joint', 'multiplier': 1.0, 'offset': 0.0}}
    gripper.control_joint_indices = np.array([1])
    passive = NS(config=NS(joint_names=PASSIVE_JOINTS.copy(), damping=0, friction=0), single_action_space=NS(shape=(0,)))
    joints = [NS(name=name, type='revolute') for name in ARM_JOINTS + FINGER_JOINTS + PASSIVE_JOINTS]
    robot = NS(get_active_joints=lambda: joints)
    limits = np.asarray([identity['joint_limits_rad'][name] for name in COMMAND_JOINTS])
    return NS(agent=NS(uid='xarm6_robotiq', arm_joint_names=ARM_JOINTS.copy(), robot=robot, urdf_path=identity['urdf_path'],
        controller=NS(controllers={'arm': arm, 'gripper_active': gripper, 'gripper_passive': passive},
                      action_mapping={'arm': (0, 6), 'gripper_active': (6, 7), 'gripper_passive': (7, 7)})),
        single_action_space=NS(shape=(7,), low=limits[:, 0].copy(), high=limits[:, 1].copy()),
        control_mode='pd_joint_pos', control_freq=20, sim_freq=100)


def test_seven_raw_angles_keep_twelve_observed_joints(assets):
    identity, _ = assets
    env = native(identity)
    native_xarm6.validate_controller(env, identity)
    data = native_xarm6.profile(env)
    command = data['command_fields']['environment_action']
    assert command['joint_order'] == COMMAND_JOINTS and command['units'] == ['rad'] * 7
    assert command['normalize_action'] is False
    assert command['mimic']['left_outer_knuckle_joint']['joint'] == 'right_outer_knuckle_joint'
    assert len(data['observation_fields']['qpos']['joint_order']) == 12


@pytest.mark.parametrize('change', ['normalized_gripper', 'delta_arm', 'wrong_mimic', 'gripper_bounds', 'passive_action', 'arm_order'])
def test_changed_action_semantics_are_rejected(assets, change):
    identity, _ = assets
    env = native(identity)
    groups = env.agent.controller.controllers
    if change == 'normalized_gripper': groups['gripper_active'].config.normalize_action = True
    elif change == 'delta_arm': groups['arm'].config.use_delta = True
    elif change == 'wrong_mimic': groups['gripper_active'].config.mimic['left_outer_knuckle_joint']['multiplier'] = -1
    elif change == 'gripper_bounds': env.single_action_space.low[-1] = -1
    elif change == 'passive_action': groups['gripper_passive'].single_action_space.shape = (4,)
    elif change == 'arm_order': env.agent.robot.get_active_joints = lambda: list(reversed(native(identity).agent.robot.get_active_joints()))
    with pytest.raises(ValueError, match='xArm6'):
        native_xarm6.validate_controller(env, identity)


@pytest.mark.parametrize('target', ['robot_mesh', 'source', 'ground'])
def test_changed_assets_or_official_source_invalidate_plan(assets, target):
    identity, _ = assets
    assert asset_module.verify_assets(identity) == identity
    path = {'robot_mesh': Path(identity['urdf_path']).parent / 'mesh.stl',
            'source': Path(identity['package_root']) / next(iter(asset_module.SOURCE_SHA256)),
            'ground': Path(identity['trees']['ground']['root']) / 'grid_texture.png'}[target]
    path.write_bytes(path.read_bytes() + b'changed')
    with pytest.raises(ValueError, match='xArm6'):
        asset_module.verify_assets(identity)


def test_external_asset_escape_and_symlink_are_rejected(assets, tmp_path):
    identity, _ = assets
    urdf = Path(identity['urdf_path']); original = urdf.read_text()
    urdf.write_text(original.replace('mesh.stl', '../../../outside.stl'))
    with pytest.raises(ValueError):
        asset_module.verify_assets(identity)
    urdf.write_text(original)
    mesh = urdf.parent / 'mesh.stl'; mesh.unlink(); mesh.symlink_to(tmp_path / 'outside.stl')
    with pytest.raises(ValueError):
        asset_module.verify_assets(identity)


@pytest.mark.parametrize('field,value', [('task_id', 'DrawSVG-v1'), ('robot_id', 'panda'),
    ('control_mode', 'pd_joint_pos_vel'), ('backend_id', 'mujoco'), ('provider', 'maniskill_motionplanning')])
def test_nonofficial_binding_fails_before_native_imports(field, value):
    recipe = dict(task_id='PickCube-v1', provider=native_xarm6.PROVIDER, robot_id='xarm6_robotiq',
                  method='SCRIPT_PLANNER', control_mode='pd_joint_pos', backend_id='sapien')
    recipe[field] = value
    with pytest.raises(ValueError, match='Unregistered xArm6'):
        native_xarm6.generate({'recipe': recipe, 'request': {}, 'execution': {}}, None, None)


def test_four_catalog_bindings_remain_closed_without_native_evidence(assets, monkeypatch):
    identity, runtime = assets
    monkeypatch.setattr(catalog, 'runtime_root', lambda: runtime)
    monkeypatch.setattr(catalog, '_runtime', lambda *args: dict(available=True, reason='', python='/fixed/python',
        source_path='', maniskill_package_asset_root=str(Path(identity['package_root']) / 'assets')))
    monkeypatch.setattr(catalog, '_evidence', lambda: {})
    tasks = {'PickCube-v1', 'PushCube-v1', 'StackCube-v1', 'PlugCharger-v1'}
    recipes = [f'maniskill.{task}.xarm6_robotiq.script.v1' for task in sorted(tasks)]
    items = catalog.get_catalog(recipe_ids=recipes)['items']
    assert len(items) == 4 and {item['task_id'] for item in items} == tasks
    assert all(not item['available'] and item['validation_evidence'] is None for item in items)
    assert all(item['execution']['xarm6_native_assets'] == identity for item in items)
    assert all(item['robot_id'] == 'xarm6_robotiq' and item['control_mode'] == 'pd_joint_pos' for item in items)
    assert provider_registry.load_provider(native_xarm6.PROVIDER) is native_xarm6


def test_existing_panda_and_so100_provider_identities_are_retired_after_layout_migration():
    assert retired_provider_identity('maniskill_motionplanning') == '138ce2fc214ddbc299fc06a9f9b518c6b9dd03749e563c475d3e1a2fc4596ab0'
    assert retired_provider_identity('maniskill_so100_motionplanning') == 'ec268b253d4d504a6af0b6c1ab6606bf835ee95511cad2739dc39208e59e0b24'
