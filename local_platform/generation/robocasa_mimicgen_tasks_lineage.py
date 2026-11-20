"""Exact task/source ownership and observed lineage for registered MimicGen tasks."""
from __future__ import annotations

import hashlib
import re

from local_platform.native.content import digest

from .robocasa_mimicgen_tasks_runtime import task_binding, recipe_binding, official_interface_name


def _checksum(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def _pool(spec):
    return source_pool(spec, task_binding, recipe_binding)


def families(spec):
    return pool_families(_pool(spec))


def validate_episode(spec, metadata):
    pool = _pool(spec)
    validate_episode_sources(spec, metadata, pool)
    if len(metadata['provenance']['source_demo_keys']) != len(task_binding(pool[0]['task_id'])[1]['official_subtasks']):
        raise ValueError('Task episode lost its actual source demo lineage')
    return pool_families(pool)['pool_family']


def source_pool(spec, task_binding, recipe_binding):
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
            or prepared.get('interface_name') != official_interface_name(task_id)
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


def pool_families(pool):
    """Use the same individual ownership as official replay; keep tasks distinct."""
    source, _, _, _, keys = pool
    individual = {}
    for key in keys:
        value = f"official-source-v1:{source['sha256']}:{source['task_id']}:{key}"
        individual[key] = 'source-' + hashlib.sha256(value.encode()).hexdigest()
    pool = 'source-pool-' + digest(dict(schema_version='official-mimicgen-pool.v1',
        source_sha256=source['sha256'], task_id=source['task_id'], source_episodes=sorted(keys)))
    return dict(pool_family=pool, source_families=individual)


def validate_dynamic_episode(spec, metadata, pool, validate_dynamic_stages):
    valid = validate_episode_sources(spec, metadata, pool)
    validate_dynamic_stages(metadata['provenance'], metadata.get('quality', {}).get('steps'), valid)
    return pool_families(pool)['pool_family']


def validate_episode_sources(spec, metadata, pool):
    """Validate the actual generator's filtered keys, stage indices and labels."""
    source, adapted, prepared, labels, _ = pool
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
            or not isinstance(indices, list) or len(indices) != len(actual)
            or any(type(index) is not int or not 0 <= index < len(valid) for index in indices)
            or actual != [valid[index] for index in indices]
            or not isinstance(action_labels, list) or not action_labels
            or any(type(index) is not int or index not in indices for index in action_labels)
            or len(action_labels) != metadata.get('quality', {}).get('steps')):
        raise ValueError('Task episode lost its actual source demo lineage')
    return valid


def check_dynamic_stages(provenance, steps, valid, *, boundary_offsets, skip_patterns):
    """Check observed calls and source ranges without inventing skipped lineage."""
    trace = provenance.get('dynamic_stage_trace')
    parsed = provenance.get('source_subtask_indices')
    randomized = provenance.get('randomized_source_subtask_indices')
    indices, labels = provenance.get('source_demo_inds'), provenance.get('source_demo_labels')
    if (type(steps) is not int or steps <= 0 or not isinstance(valid, list)
            or not 5 <= len(valid) <= 10 or len(set(valid)) != len(valid)
            or not isinstance(trace, list) or len(trace) != 4
            or not isinstance(indices, list) or not indices
            or any(type(i) is not int or not 0 <= i < len(valid) for i in indices)
            or not isinstance(labels, list) or len(labels) != steps
            or any(type(i) is not int for i in labels)):
        raise ValueError('Dynamic-door execution trace or source labels are invalid')
    for matrix in (parsed, randomized):
        if (not isinstance(matrix, list) or len(matrix) != len(valid)
                or any(not isinstance(row, list) or len(row) != 4
                       or any(not isinstance(pair, list) or len(pair) != 2
                              or any(type(i) is not int for i in pair) for pair in row)
                       for row in matrix)):
            raise ValueError('Dynamic-door source ranges differ from the filtered pool')
    # Verify the observed output of the one official randomization call. In
    # particular, its unguarded sentinel propagation also excludes terminal
    # stage 4 of one-door sources, although their raw parser stage 4 is nonnull.
    for raw, actual in zip(parsed, randomized):
        if actual[0][0] != raw[0][0] or actual[3][1] != raw[3][1]:
            raise ValueError('Official dynamic boundary endpoints changed')
        for stage in range(3):
            if (not boundary_offsets[0] <= actual[stage][1] - raw[stage][1] <= boundary_offsets[1]
                    or actual[stage + 1][0] != actual[stage][1]):
                raise ValueError('Official dynamic boundary offsets or propagation changed')
    eligible = [[valid[i] for i, row in enumerate(randomized)
                 if min(row[stage]) >= 0] for stage in range(4)]
    end, executed = 0, []
    for stage, row in enumerate(trace):
        if (not isinstance(row, dict)
                or set(row) != {'stage_index', 'skipped', 'action_start', 'action_end'}
                or type(row['stage_index']) is not int or row['stage_index'] != stage
                or type(row['skipped']) is not bool
                or type(row['action_start']) is not int or row['action_start'] != end
                or type(row['action_end']) is not int or not end <= row['action_end'] <= steps
                or (row['skipped'] and row['action_end'] != end)
                or (not row['skipped'] and not eligible[stage])):
            raise ValueError('Dynamic-door original stage calls or action bounds differ')
        if not row['skipped'] and row['action_end'] > end:
            executed.append(stage)
        end = row['action_end']
    if ([row['skipped'] for row in trace] not in skip_patterns
            or end != steps or len(indices) != len(executed)
            or provenance.get('executed_stage_indices') != executed):
        raise ValueError('Dynamic-door nonempty executed stages differ from source indices')
    for stage, index in zip(executed, indices):
        row = trace[stage]
        if (valid[index] not in eligible[stage]
                or labels[row['action_start']:row['action_end']] != [index] * (row['action_end'] - row['action_start'])):
            raise ValueError('Dynamic-door segment labels or eligible source differ')
    return eligible
