"""Task-specific source ownership and actual selected lineage for G2 drawers."""
from __future__ import annotations

import hashlib
import re

from local_platform.data_assets.dataset import digest

SOURCE_IDS = {
    'OpenDrawer': 'robocasa-open-drawer-pretrain-20250819-registry-v1',
    'CloseDrawer': 'robocasa-close-drawer-pretrain-20250819-registry-v1',
}


def _checksum(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _pool(spec):
    recipe, execution = spec.get('recipe', {}), spec.get('execution', {})
    if not isinstance(recipe, dict) or not isinstance(execution, dict):
        raise ValueError('Drawer recipe and execution identity must be objects')
    task_id = recipe.get('task_id')
    expected = dict(id=f'robocasa.{task_id}.mimicgen.v1', provider='robocasa_mimicgen_drawers',
        benchmark_id='robocasa', robot_id='PandaOmron', method='DEMO_AUGMENT',
        source_kind='official', backend_id='mujoco', control_mode='HYBRID_MOBILE_BASE_OSC_POSE')
    if task_id not in SOURCE_IDS or any(recipe.get(key) != value for key, value in expected.items()):
        raise ValueError('Official drawer lineage requires its exact registered recipe binding')
    official, adapted = execution.get('official_source', {}), execution.get('mimicgen_input', {})
    prepared = execution.get('mimicgen_prepared', {})
    if not all(isinstance(value, dict) for value in (official, adapted, prepared)):
        raise ValueError('Drawer source identities must be objects')
    source = official.get('source', {})
    if (not isinstance(source, dict) or adapted.get('source_identity') != official
            or source.get('id') != SOURCE_IDS[task_id]
            or any(source.get(key) != recipe[key] for key in ('task_id', 'benchmark_id', 'robot_id', 'control_mode'))
            or adapted.get('task_id') != task_id or adapted.get('source_id') != source['id']
            or not _checksum(source.get('sha256')) or not _checksum(adapted.get('sha256'))
            or not _checksum(prepared.get('sha256'))
            or prepared.get('source_input_sha256') != adapted['sha256']
            or prepared.get('interface_name') != 'MG_' + task_id
            or prepared.get('interface_type') != 'robosuite'):
        raise ValueError('Drawer input lost its fixed official task/source binding')
    rows, episodes = adapted.get('selected_episodes'), official.get('episodes')
    if (not isinstance(rows, list) or len(rows) != 10
            or not all(isinstance(row, dict) for row in rows)
            or not isinstance(episodes, list) or not all(isinstance(row, dict) for row in episodes)):
        raise ValueError('Drawer input source pool must contain its ten frozen demonstrations')
    labels = [row.get('hdf5_demo') for row in rows]
    keys = [row.get('source_episode') for row in rows]
    if (labels != [f'demo_{i}' for i in range(10)]
            or keys != [f'episode_{i:06d}' for i in range(10)]
            or prepared.get('demo_keys') != labels
            or not set(keys) <= {row.get('key') for row in episodes}):
        raise ValueError('Drawer source pool has unknown, swapped or duplicate demo bindings')
    return source, adapted, prepared, labels, keys


def families(spec):
    """Use the same individual ownership as official replay; keep tasks distinct."""
    source, _, _, _, keys = _pool(spec)
    individual = {}
    for key in keys:
        value = f"official-source-v1:{source['sha256']}:{source['task_id']}:{key}"
        individual[key] = 'source-' + hashlib.sha256(value.encode()).hexdigest()
    pool = 'source-pool-' + digest(dict(schema_version='official-mimicgen-pool.v1',
        source_sha256=source['sha256'], task_id=source['task_id'], source_episodes=sorted(keys)))
    return dict(pool_family=pool, source_families=individual)


def validate_episode(spec, metadata):
    """Validate the actual generator's filtered keys, stage indices and labels."""
    source, adapted, prepared, labels, _ = _pool(spec)
    provenance = metadata.get('provenance', {})
    if not isinstance(provenance, dict):
        raise ValueError('Drawer episode provenance must be an object')
    actual, valid = provenance.get('source_demo_keys'), provenance.get('valid_source_demo_keys')
    indices, action_labels = provenance.get('source_demo_inds'), provenance.get('source_demo_labels')
    excluded = provenance.get('excluded_source_demo_keys')
    if (metadata.get('task_id') != source['task_id']
            or provenance.get('provider') != 'robocasa_mimicgen_drawers'
            or provenance.get('generation_method') != 'DEMO_AUGMENT'
            or provenance.get('task_id') != source['task_id']
            or provenance.get('source_id') != source['id']
            or provenance.get('input_sha256') != adapted['sha256']
            or provenance.get('prepared_sha256') != prepared['sha256']
            or provenance.get('source_sha256') != source['sha256']
            or not isinstance(valid, list) or not 5 <= len(valid) <= 10
            or any(not isinstance(key, str) or key not in labels for key in valid)
            or len(set(valid)) != len(valid)
            or excluded != sorted(set(labels) - set(valid))
            or not isinstance(actual, list) or not actual
            or not isinstance(indices, list) or len(indices) != len(actual)
            or any(type(index) is not int or not 0 <= index < len(valid) for index in indices)
            or actual != [valid[index] for index in indices]
            or not isinstance(action_labels, list) or not action_labels
            or any(type(index) is not int or index not in indices for index in action_labels)
            or len(action_labels) != metadata.get('quality', {}).get('steps')):
        raise ValueError('Drawer episode lost its actual source demo lineage')
    return families(spec)['pool_family']
