"""Fixed official policy bytes, native source and Panda scene asset identity."""
from __future__ import annotations

from pathlib import Path

from ..maniskill_shared.ppo_assets import (
    ASSET_TREES,
    REVISION,
    SOURCE_SHA256,
    _file,
    _regular,
    native_source_identity,
    panda_scene_assets,
    publication_identity,
)
from ..maniskill_shared.profiles import ppo_profile

PARAMETERS = ppo_profile('native_ppo')
NATIVE_SHA256 = PARAMETERS['native_sha256']
MODE = PARAMETERS['modes']['pd_joint_delta_pos']


def asset_identity(runtime_root, package_asset_root, *, fresh=False):
    runtime = Path(runtime_root).absolute()
    package = Path(package_asset_root).absolute().parent
    source, model, metadata = publication_identity(runtime, 'PickCube-v1', MODE,
        label=PARAMETERS['label'], source_sha256=SOURCE_SHA256, fresh=fresh, file_identity=_file)
    native_sources = native_source_identity(package, NATIVE_SHA256, label=PARAMETERS['label'],
        fresh=fresh, file_identity=_file)
    trees, urdf, gpu = panda_scene_assets(runtime, package, asset_trees=ASSET_TREES, urdf_name=PARAMETERS['urdf_name'],
        fresh=fresh, file_identity=_file, regular=_regular)
    return {'schema_version': 'maniskill-official-ppo-assets.v1', 'runtime_root': str(runtime),
            'package_root': str(package), 'source': source, 'checkpoint': model, 'metadata': metadata, 'checkpoint_revision': REVISION,
            'native_sources': native_sources, 'trees': trees, 'urdf_path': str(urdf), 'physx_gpu_library': gpu}


def verify_assets(expected):
    actual = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', fresh=True)
    if actual != expected:
        raise ValueError('PPO assets, source or checkpoint differ from frozen execution')
    return actual
