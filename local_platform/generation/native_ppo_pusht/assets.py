"""Fixed official PushT publications, PandaStick resources and execution sources."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from ..maniskill_shared.ppo_assets import (
    REVISION,
    SOURCE_SHA256,
    _file,
    _regular,
    dependency_identity,
    native_source_identity,
    publication_identity,
)
from ..maniskill_shared.ppo_assets import (
    initialization_dependency_identity as initialization_identity,
)
from ..maniskill_shared.profiles import ppo_profile
from ..source_replay_assets import validate_asset_references
from .historical_ik import source_identity as position_controller_identity

PARAMETERS = ppo_profile('native_ppo_pusht')
NATIVE_SHA256 = PARAMETERS['native_sha256']
ROBOT_SHA256 = PARAMETERS['robot_sha256']
SCENE_SHA256 = PARAMETERS['scene_sha256']


MODES = PARAMETERS['modes']


def initialization_dependency_identity(site, *, fresh=False):
    return initialization_identity(site, label=PARAMETERS['label'], fresh=fresh, file_identity=_file)


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official PushT PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source, model, metadata = publication_identity(runtime, 'PushT-v1', fixed,
        label=PARAMETERS['label'], source_sha256=SOURCE_SHA256, fresh=fresh, file_identity=_file)
    native_sources = native_source_identity(package, NATIVE_SHA256, label=PARAMETERS['label'],
        fresh=fresh, file_identity=_file)
    robot_assets = {name: _file(package / name, package, fresh) for name in ROBOT_SHA256}
    scene_assets = {name: _file(package / name, package, fresh) for name in SCENE_SHA256}
    for actual, expected in ((robot_assets, ROBOT_SHA256), (scene_assets, SCENE_SHA256)):
        if any(actual[name]['sha256'] != digest for name, digest in expected.items()):
            raise ValueError('PushT PPO robot or scene asset differs from official ManiSkill 3.0.1')
    robot = package / 'assets/robots/panda'
    urdf = _regular(robot / 'panda_stick.urdf', robot)
    if urdf.stat().st_size > 4 * 1024**2:
        raise ValueError('PushT PPO PandaStick URDF exceeds parsing budget')
    try:
        model_xml = ET.parse(urdf)
    except ET.ParseError as exc:
        raise ValueError('PushT PPO PandaStick URDF is invalid') from exc
    joints = [(node.get('name'), node.get('type')) for node in model_xml.iter('joint')
              if node.get('type') != 'fixed']
    if joints != [(f'panda_joint{i}', 'revolute') for i in range(1, 8)]:
        raise ValueError('PushT PPO requires exactly seven PandaStick arm joints without fingers')
    resources = set()
    for node in model_xml.iter():
        ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if ref:
            if any(c in ref for c in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('PushT PPO PandaStick resource URI is invalid')
            resources.add(_regular(robot / ref, robot))
    if {path.relative_to(package).as_posix() for path in resources} != set(ROBOT_SHA256) - {
            urdf.relative_to(package).as_posix()}:
        raise ValueError('PushT PPO PandaStick resource binding is incomplete')
    validate_asset_references(resources, robot)
    for name in SCENE_SHA256:
        path = package / name
        validate_asset_references([path], path.parent)
    gpu = _file(runtime / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', runtime, fresh)
    dependencies = (dependency_identity(package.parent, fresh=fresh)
                    if mode != 'pd_joint_delta_pos' else {})
    return {'schema_version': 'maniskill-official-ppo-pusht-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'robot_assets': robot_assets, 'scene_assets': scene_assets,
            'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies,
            'initialization_dependencies': initialization_dependency_identity(package.parent, fresh=fresh),
            'position_controller': (position_controller_identity(runtime, fresh=fresh)
                                    if mode == 'pd_ee_delta_pos' else None)}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('PushT PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('PushT PPO model, metadata, native source, IK/initialization dependency or scene assets changed')
    return actual
