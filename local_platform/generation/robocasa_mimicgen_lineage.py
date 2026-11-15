"""Source-family contract for the fixed official RoboCasa MimicGen input pool."""
from __future__ import annotations

import hashlib
import re

from local_platform.data_assets.dataset import digest


def _pool(spec):
    recipe = spec.get('recipe', {})
    if (not isinstance(recipe, dict) or recipe.get('provider') != 'robocasa_mimicgen' or recipe.get('method') != 'DEMO_AUGMENT'
            or recipe.get('source_kind') != 'official'):
        raise ValueError('Official MimicGen lineage requires its exact registered recipe binding')
    execution = spec.get('execution', {})
    if not isinstance(execution, dict):
        raise ValueError('MimicGen execution identity must be an object')
    fixed = execution.get('official_source', {})
    prepared = execution.get('mimicgen_input', {})
    if not isinstance(fixed, dict) or not isinstance(prepared, dict):
        raise ValueError('MimicGen source identities must be objects')
    source = fixed.get('source', {})
    prepared_source = prepared.get('source_identity', {})
    if (not isinstance(source, dict) or not source
            or not isinstance(prepared_source, dict) or prepared_source.get('source') != source
            or source.get('task_id') != recipe.get('task_id')
            or source.get('robot_id') != recipe.get('robot_id')
            or source.get('control_mode') != recipe.get('control_mode')
            or not isinstance(source.get('sha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', source['sha256'])
            or not isinstance(prepared.get('sha256'), str)
            or not re.fullmatch(r'[0-9a-f]{64}', prepared['sha256'])):
        raise ValueError('MimicGen input lost its fixed official source binding')
    selected = prepared.get('selected_episodes')
    if not isinstance(selected, list) or not selected:
        raise ValueError('MimicGen input source pool must be nonempty')
    episodes = fixed.get('episodes')
    if not isinstance(episodes, list) or not all(isinstance(entry, dict) for entry in episodes):
        raise ValueError('Official MimicGen source episode index is invalid')
    available = {entry.get('key') for entry in episodes}
    labels, keys = set(), set()
    for row in selected:
        if not isinstance(row, dict):
            raise ValueError('Invalid MimicGen source pool entry')
        label, key = row.get('hdf5_demo'), row.get('source_episode')
        if (not isinstance(label, str) or not re.fullmatch(r'demo_[0-9]+', label)
                or not isinstance(key, str) or key not in available
                or label in labels or key in keys):
            raise ValueError('MimicGen source pool has unknown or duplicate demo bindings')
        labels.add(label)
        keys.add(key)
    return source, prepared, labels, sorted(keys)


def families(spec):
    """Return stable pool ownership and exact SOURCE_REPLAY individual families."""
    source, _, _, keys = _pool(spec)
    individual = {}
    for key in keys:
        # Must match source_replay.source_family, including its version prefix.
        value = f"official-source-v1:{source['sha256']}:{source['task_id']}:{key}"
        individual[key] = 'source-' + hashlib.sha256(value.encode()).hexdigest()
    pool = 'source-pool-' + digest(dict(schema_version='official-mimicgen-pool.v1',
        source_sha256=source['sha256'], task_id=source['task_id'], source_episodes=keys))
    return dict(pool_family=pool, source_families=individual)


def validate_episode(spec, metadata):
    """Bind actual DataGenerator source demo keys to the frozen input pool."""
    source, prepared, labels, _ = _pool(spec)
    provenance = metadata.get('provenance', {})
    if not isinstance(provenance, dict):
        raise ValueError('MimicGen episode provenance must be an object')
    actual = provenance.get('source_demo_keys')
    if (metadata.get('task_id') != source['task_id']
            or provenance.get('input_sha256') != prepared['sha256']
            or provenance.get('source_sha256') != source['sha256']
            or not isinstance(actual, list) or not actual
            or any(not isinstance(key, str) or key not in labels for key in actual)):
        raise ValueError('MimicGen episode lost its actual source demo lineage')
    return families(spec)['pool_family']
