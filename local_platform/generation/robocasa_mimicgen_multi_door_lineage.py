"""Exact task ownership and dynamic-stage lineage checks."""
from .robocasa_mimicgen_multi_door_runtime import task_binding, recipe_binding
from .robocasa_mimicgen_tasks_lineage import source_pool, pool_families, validate_dynamic_episode, check_dynamic_stages


def _pool(spec):
    return source_pool(spec, task_binding, recipe_binding)


def families(spec):
    return pool_families(_pool(spec))


def validate_dynamic_stages(provenance, steps, valid):
    """Closing uses randomized 10..20 offsets and may skip the second door."""
    return check_dynamic_stages(provenance, steps, valid,
                                boundary_offsets=(10, 20), skip_patterns=([False] * 4, [False, False, True, True]))


def validate_episode(spec, metadata):
    return validate_dynamic_episode(spec, metadata, _pool(spec), validate_dynamic_stages)
