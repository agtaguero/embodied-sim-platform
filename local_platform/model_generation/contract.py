"""Small frozen recording contract, separate from successful demonstrations."""
import hashlib
import json
from pathlib import Path

SCHEMA = 'model-rollout.v1'
REQUEST_SCHEMA = 'model-rollout-request.v1'
ROOT = Path(__file__).resolve().parents[2]
SOURCES = tuple('local_platform/model_generation/' + name for name in
                ('__init__.py', 'contract.py', 'recorder.py', 'dataset.py', 'worker.py')) + tuple(
    'local_platform/resource_evaluation/' + name for name in ('worker.py', 'native.py', 'contract.py'))


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def implementation_identity():
    return hashlib.sha256(encoded({name: hashlib.sha256((ROOT/name).read_bytes()).hexdigest()
                                   for name in SOURCES})).hexdigest()


def validate_request(value):
    fields = {'schema_version', 'plan_id', 'attempt_id', 'source_family_id', 'split',
              'max_storage_bytes', 'minimum_free_bytes', 'implementation_sha256'}
    if not isinstance(value, dict) or set(value) != fields or value['schema_version'] != REQUEST_SCHEMA:
        raise ValueError('Unknown model rollout recording request')
    for key in ('plan_id', 'attempt_id', 'source_family_id'):
        if not isinstance(value[key], str) or not value[key] or len(value[key]) > 240:
            raise ValueError('Invalid rollout identity: ' + key)
    if value['split'] not in {'TRAIN', 'DEV', 'TEST'}:
        raise ValueError('Rollout requires a frozen dataset split')
    for key, minimum, maximum in [('max_storage_bytes', 1024**2, 64*1024**3),
                                  ('minimum_free_bytes', 0, 1024**4)]:
        if type(value[key]) is not int or not minimum <= value[key] <= maximum:
            raise ValueError('Invalid rollout budget: ' + key)
    if value['implementation_sha256'] != implementation_identity():
        raise ValueError('Frozen rollout recorder implementation changed')
    return dict(value)
