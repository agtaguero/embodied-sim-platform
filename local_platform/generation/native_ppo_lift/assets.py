"""Fixed LiftPegUpright publications and independent task/model/scene identities."""
from __future__ import annotations

from pathlib import Path

from ..maniskill_shared.ppo_assets import (
    ASSET_TREES,
    REVISION,
    SOURCE_SHA256,
    _file,
    _regular,
    dependency_identity,
    native_source_identity,
    panda_scene_assets,
    publication_identity,
)
from ..maniskill_shared.ppo_assets import (
    initialization_dependency_identity as initialization_identity,
)
from ..maniskill_shared.profiles import ppo_profile

PARAMETERS = ppo_profile('native_ppo_lift')
NATIVE_SHA256 = PARAMETERS['native_sha256']


MODES = PARAMETERS['modes']


def initialization_dependency_identity(site, *, fresh=False):
    return initialization_identity(site, label=PARAMETERS['label'], fresh=fresh, file_identity=_file)


def asset_identity(runtime_root, package_asset_root, mode, *, fresh=False):
    if mode not in MODES:
        raise ValueError('Unsupported official LiftPegUpright PPO control mode')
    fixed = MODES[mode]
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source, model, metadata = publication_identity(runtime, 'LiftPegUpright-v1', fixed,
        label=PARAMETERS['label'], source_sha256=SOURCE_SHA256, fresh=fresh, file_identity=_file)
    native_sources = native_source_identity(package, NATIVE_SHA256, label=PARAMETERS['label'],
        fresh=fresh, file_identity=_file)
    trees, urdf, gpu = panda_scene_assets(runtime, package, asset_trees=ASSET_TREES, urdf_name=PARAMETERS['urdf_name'],
        fresh=fresh, file_identity=_file, regular=_regular)

    dependencies = (dependency_identity(package.parent, fresh=fresh)
                    if mode != 'pd_joint_delta_pos' else {})
    return {'schema_version': 'maniskill-official-ppo-lift-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'control_mode': mode, 'source': source, 'checkpoint': model,
            'metadata': metadata, 'checkpoint_revision': REVISION, 'native_sources': native_sources,
            'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu, 'ik_dependencies': dependencies,
            'initialization_dependencies': initialization_dependency_identity(package.parent, fresh=fresh)}


def verify_assets(expected, mode):
    if expected.get('control_mode') != mode:
        raise ValueError('LiftPegUpright PPO frozen assets select a different controller')
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', mode, fresh=True)
    if actual != expected:
        raise ValueError('LiftPegUpright PPO model, metadata, native source, IK/initialization dependency or scene assets changed')
    return actual
