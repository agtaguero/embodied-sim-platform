"""Exact task/source ownership and observed lineage for registered MimicGen tasks."""
from __future__ import annotations

import hashlib
import re

from local_platform.data_assets.dataset import digest

from .robocasa_mimicgen_tasks_runtime import task_binding, recipe_binding


def _checksum(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _pool(spec):
    recipe, execution = spec.get('recipe', {}), spec.get('execution', {})
    if not isinstance(recipe, dict) or not isinstance(execution, dict):
        raise ValueError('Task recipe and execution identity must be objects')
    task_id = recipe.get('task_id')
    definition, task = task_binding(task_id)
    expected = recipe_binding(task_id)
    if any(recipe.get(key) != value for key, value in expected.items()):
        raise ValueError('Official task lineage requires its exact registered recipe binding')
    official, adapted = execution.get('official_source', {}), execution.get('mimicgen_input', {})
    prepared = execution.get('mimicgen_prepared', {})
    if not all(isinstance(value, dict) for value in (official, adapted, prepared)):
        raise ValueError('Task source identities must be objects')
    source = official.get('source', {})
    if (not isinstance(source, dict) or adapted.get('source_identity') != official
            or source != definition['source']
            or any(source.get(key) != recipe[key] for key in ('task_id', 'benchmark_id', 'robot_id', 'control_mode'))
            or adapted.get('task_id') != task_id or adapted.get('source_id') != source['id']
            or not _checksum(source.get('sha256')) or not _checksum(adapted.get('sha256'))
            or not _checksum(prepared.get('sha256'))
            or adapted.get('sha256') != task.get('input_sha256')
            or prepared.get('sha256') != task.get('prepared', {}).get('sha256')
            or prepared.get('source_input_sha256') != adapted['sha256']
            or prepared.get('interface_name') != 'MG_' + task_id
            or prepared.get('interface_type') != 'robosuite'):
        raise ValueError('Task input lost its fixed official task/source binding')
    rows, episodes = adapted.get('selected_episodes'), official.get('episodes')
    if (not isinstance(rows, list) or len(rows) != 10
            or not all(isinstance(row, dict) for row in rows)
            or not isinstance(episodes, list) or not all(isinstance(row, dict) for row in episodes)):
        raise ValueError('Task input source pool must contain its ten frozen demonstrations')
    labels = [row.get('hdf5_demo') for row in rows]
    keys = [row.get('source_episode') for row in rows]
    if (labels != [f'demo_{i}' for i in range(10)]
            or keys != definition['source']['frozen_selected_episode_keys']
            or prepared.get('demo_keys') != labels
            or not set(keys) <= {row.get('key') for row in episodes}):
        raise ValueError('Task source pool has unknown, swapped or duplicate demo bindings')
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
        raise ValueError('Task episode provenance must be an object')
    actual, valid = provenance.get('source_demo_keys'), provenance.get('valid_source_demo_keys')
    indices, action_labels = provenance.get('source_demo_inds'), provenance.get('source_demo_labels')
    excluded = provenance.get('excluded_source_demo_keys')
    if (metadata.get('task_id') != source['task_id']
            or provenance.get('provider') != spec['recipe']['provider']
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
            or len(actual) != len(task_binding(source['task_id'])[1]['official_subtasks'])
            or not isinstance(indices, list) or len(indices) != len(actual)
            or any(type(index) is not int or not 0 <= index < len(valid) for index in indices)
            or actual != [valid[index] for index in indices]
            or not isinstance(action_labels, list) or not action_labels
            or any(type(index) is not int or index not in indices for index in action_labels)
            or len(action_labels) != metadata.get('quality', {}).get('steps')):
        raise ValueError('Task episode lost its actual source demo lineage')
    return families(spec)['pool_family']
