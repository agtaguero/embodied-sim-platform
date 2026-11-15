"""Reviewed source_replay_pokecube_joint binding to the shared finite replay implementation."""
from ..maniskill_shared.replay_source import ReplaySource

_source = ReplaySource('source_replay_pokecube_joint')
PROFILE = _source.profile
REGISTRY = _source.registry_path
PROVIDER = _source.profile['provider']
RECIPE_ID = _source.profile['recipe_id']
SOURCE_ID = _source.profile['source_id']
MODE = _source.profile['control_mode']
HORIZON = _source.profile['horizon']
registry = _source.registry
definition = _source.definition
definitions = _source.definitions
metadata_index = _source.metadata_index
source_identity = _source.source_identity
prepare = _source.prepare
load_episode = _source.load_episode


def verify_source(spec):
    return _source.verify_source(spec, source_identity)
