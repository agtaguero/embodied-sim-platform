"""Exact task ownership and dynamic-stage lineage checks."""
from .runtime import task_binding, recipe_binding
from ..robocasa_mimicgen_tasks_lineage import source_pool, pool_families, validate_dynamic_episode, check_dynamic_stages


def _pool(spec):
    return source_pool(spec, task_binding, recipe_binding)


def families(spec):
    return pool_families(_pool(spec))


def validate_dynamic_stages(provenance, steps, valid):
    """Opening has zero offsets and its official tuple-length check skips no stage."""
    return check_dynamic_stages(provenance, steps, valid,
                                boundary_offsets=(0, 0), skip_patterns=([False] * 4,))


def validate_episode(spec, metadata):
    return validate_dynamic_episode(spec, metadata, _pool(spec), validate_dynamic_stages)
