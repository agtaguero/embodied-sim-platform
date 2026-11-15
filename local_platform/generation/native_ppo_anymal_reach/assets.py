"""Independent fixed publication, floating-base robot assets and native source identity."""
from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

from ..maniskill_shared.ppo_assets import (
    REVISION,
    SOURCE_SHA256,
    _file,
    _regular,
    native_source_identity,
    publication_identity,
)
from ..maniskill_shared.ppo_assets import (
    initialization_dependency_identity as initialization_identity,
)
from ..maniskill_shared.profiles import ppo_profile
from ..source_replay_assets import validate_asset_references

PARAMETERS = ppo_profile('native_ppo_anymal_reach')
NATIVE_SHA256 = PARAMETERS['native_sha256']
ROBOT_SHA256 = PARAMETERS['robot_sha256']
SAPIEN_SHA256 = PARAMETERS['sapien_sha256']
SCENE_SHA256 = PARAMETERS['scene_sha256']


MODES = PARAMETERS['modes']


def initialization_dependency_identity(site, *, fresh=False):
    return initialization_identity(site, label=PARAMETERS['label'], fresh=fresh, file_identity=_file)


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official AnymalC-Reach PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source, model, metadata = publication_identity(runtime, 'AnymalC-Reach-v1', fixed,
        label=PARAMETERS['label'], source_sha256=SOURCE_SHA256, fresh=fresh, file_identity=_file)
    native_sources = native_source_identity(package, NATIVE_SHA256, label=PARAMETERS['label'],
        fresh=fresh, file_identity=_file)
    robot = runtime / '.runtimes/assets/maniskill/data/robots/anymal_c'
    robot_assets = {name: _file(robot / name, robot, fresh) for name in ROBOT_SHA256}
    scene_assets = {name: _file(package / name, package, fresh) for name in SCENE_SHA256}
    sapien_root = package.parent / 'sapien'
    loader_sources = {name: _file(sapien_root / name, sapien_root, fresh) for name in SAPIEN_SHA256}
    for actual, expected in ((robot_assets, ROBOT_SHA256), (scene_assets, SCENE_SHA256),
                             (loader_sources, SAPIEN_SHA256)):
        if any(actual[name]['sha256'] != digest for name, digest in expected.items()):
            raise ValueError('AnymalC-Reach PPO robot, scene asset or SAPIEN loader source differs')
    urdf = _regular(robot / 'urdf/anymal.urdf', robot)
    srdf = _regular(robot / 'urdf/anymal.srdf', robot)
    if max(urdf.stat().st_size, srdf.stat().st_size) > 4 * 1024**2:
        raise ValueError('AnymalC-Reach PPO URDF/SRDF exceeds parsing budget')
    try:
        model_xml = ET.parse(urdf)
        ET.parse(srdf)  # Native SAPIEN automatically loads this sibling file.
    except ET.ParseError as exc:
        raise ValueError('AnymalC-Reach PPO URDF/SRDF is invalid') from exc
    joints = [(node.get('name'), node.get('type')) for node in model_xml.iter('joint')
              if node.get('type') != 'fixed']
    if joints != [(leg + '_' + axis, 'revolute') for leg in ('LF', 'RF', 'LH', 'RH')
                  for axis in ('HAA', 'HFE', 'KFE')]:
        raise ValueError('AnymalC-Reach PPO requires the twelve original ANYmalC revolute joints')
    resources = set()
    for node in model_xml.iter():
        ref = node.get('filename') if node.tag in {'mesh', 'texture'} else None
        if ref:
            if any(c in ref for c in (':', '\\', '%', '?', '#')) or Path(ref).is_absolute():
                raise ValueError('AnymalC-Reach PPO robot resource URI is invalid')
            resources.add(_regular((urdf.parent / ref).resolve(), robot))
    if {path.relative_to(robot).as_posix() for path in resources} != {
            name for name in ROBOT_SHA256 if name.endswith('.dae')}:
        raise ValueError('AnymalC-Reach PPO robot resource binding is incomplete')
    validate_asset_references(resources, robot)
    for name in SCENE_SHA256:
        path = package / name
        validate_asset_references([path], path.parent)
    gpu = _file(runtime / '.runtimes/assets/maniskill/physx/105.1-physx-5.3.1.patch0/libPhysXGpu_64.so', runtime, fresh)
    return {'schema_version': 'maniskill-official-ppo-anymal-reach-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'robot_assets': robot_assets, 'scene_assets': scene_assets, 'robot_asset_root': str(robot),
            'sapien_loader_sources': loader_sources, 'sapien_package_root': str(sapien_root),
            'urdf_path': str(urdf), 'srdf_path': str(srdf), 'physx_gpu_library': gpu, 'robot_uid': 'anymal_c',
            'initialization_dependencies': initialization_dependency_identity(package.parent, fresh=fresh)}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('AnymalC-Reach PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('AnymalC-Reach PPO model, metadata, native source, dependency or scene assets changed')
    return actual
