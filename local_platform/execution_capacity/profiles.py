"""Resource requests from explicit administrator-owned profile files.

No request/API field selects these paths. The application/deployment supplies
an exact file and a frozen execution identity; profile quantities are scheduling
budgets, not a claim of measured peak consumption or mandatory OS isolation.
"""
import json
from pathlib import Path
from .resources import ResourceRequest, Resources, digest, quantity


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate resource profile field: ' + key)
        result[key] = value
    return result


def load_profile(path, *, execution_identity, minimum_gpu_memory_mib=0):
    """Read only a trusted deployment-supplied path; never a user's job path."""
    quantity(minimum_gpu_memory_mib, 'Minimum GPU memory', zero=True)
    value = json.loads(Path(path).read_text(), object_pairs_hook=_object)
    required = {'schema_version', 'id', 'execution_identity', 'resources', 'gpu_memory_policy'}
    if not isinstance(value, dict) or set(value) != required or value['schema_version'] != 'execution-resource-profile.v1':
        raise ValueError('Invalid execution resource profile schema')
    if not execution_identity or value['execution_identity'] != execution_identity:
        raise ValueError('Resource profile does not match the frozen execution identity')
    resources = Resources.from_dict(value['resources'])
    if resources.gpu_memory_mib < minimum_gpu_memory_mib:
        raise ValueError('Resource profile cannot lower the execution minimum GPU memory')
    return ResourceRequest(resources, value['id'], digest(value), value['gpu_memory_policy'])
