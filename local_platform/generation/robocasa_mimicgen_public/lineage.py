"""Bind actual stage indices to the selected published episodes and split owners."""
from ..robocasa_mimicgen_tasks_lineage import pool_families
from .binding import recipe_binding


def _pool(plan):
    recipe, execution = plan['recipe'], plan['execution']
    if any(recipe.get(k) != v for k, v in recipe_binding(recipe['task_id']).items()):
        raise ValueError('Expanded source recipe identity differs')
    source, adapted = execution['official_source']['source'], execution['mimicgen_input']
    keys = [row['source_episode'] for row in adapted['selected_episodes']]
    labels = [row['hdf5_demo'] for row in adapted['selected_episodes']]
    if (source['task_id'] != recipe['task_id'] or not 5 <= len(keys) <= 100
            or len(keys) != adapted['selection']['n']
            or keys != [f'episode_{i:06d}' for i in range(len(keys))]
            or labels != [f'demo_{i}' for i in range(len(keys))]):
        raise ValueError('Expanded source lineage differs from the release order')
    return source, adapted, None, labels, keys


def families(plan):
    return pool_families(_pool(plan))


def validate_episode(plan, metadata):
    source, adapted, _, labels, _ = _pool(plan)
    p = metadata['provenance']
    valid, inds = p['valid_source_demo_keys'], p['source_demo_inds']
    action_labels = p['source_demo_labels']
    if (metadata['task_id'] != source['task_id'] or p['provider'] != plan['recipe']['provider']
            or p['task_id'] != source['task_id'] or p['generation_method'] != 'DEMO_AUGMENT'
            or p['source_id'] != source['id'] or p['source_sha256'] != source['sha256'] or p['source_pool_sha256'] != adapted['source_pool_sha256']
            or p['source_selection'] != adapted['selection'] or not 5 <= len(valid) <= len(labels)
            or valid != [key for key in labels if key in valid]
            or p['excluded_source_demo_keys'] != sorted(set(labels) - set(valid))
            or not inds or any(type(i) is not int or not 0 <= i < len(valid) for i in inds)
            or p['source_demo_keys'] != [valid[i] for i in inds]
            or len(action_labels) != metadata['quality']['steps']
            or any(type(i) is not int or i not in inds for i in action_labels)):
        raise ValueError('Expanded MimicGen episode source indices differ from the selected pool')
    return families(plan)['pool_family']
