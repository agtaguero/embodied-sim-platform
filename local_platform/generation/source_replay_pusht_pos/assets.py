"""Reviewed PushT-v1 replay asset and dependency binding."""
import importlib as importlib
from pathlib import Path
from ..maniskill_shared import replay_assets
from ..maniskill_shared.pusht_position_ik import source_identity as position_controller_identity
from .source import PROFILE, registry, definition

DEPENDENCIES = PROFILE['assets']['dependencies']
DEPENDENCY_METADATA = PROFILE['assets']['dependency_metadata']


def robot_asset_identity(package, *, fresh=False):
    return replay_assets.robot_asset_identity(package, PROFILE, fresh=fresh)


def dependency_identity(site, *, fresh=False):
    return replay_assets.dependency_identity(site, None, dependencies=DEPENDENCIES,
        metadata=DEPENDENCY_METADATA, fresh=fresh)


def asset_identity(runtime_root, package_asset_root, *, fresh=False):
    assets = replay_assets.asset_identity(runtime_root, package_asset_root, binding=PROFILE,
        registry=registry, definition=definition, robot_identity=robot_asset_identity,
        dependency_reader=dependency_identity, fresh=fresh)
    controller = position_controller_identity(runtime_root, fresh=fresh)
    if controller['revision'] != definition()['source_metadata_binding']['commit_info']['commit_id']:
        raise ValueError('PushT position controller and demonstration revisions differ')
    return {**assets, 'position_controller': controller}


def verify_assets(expected):
    current = asset_identity(expected['runtime_root'], Path(expected['package_root']) / 'assets', fresh=True)
    if current != expected:
        raise ValueError('Replay runtime source/scene/runtime dependencies changed after plan freeze')
    return current
