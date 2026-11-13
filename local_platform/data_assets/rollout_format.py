"""Preserved model-rollout.v1 format for reading retired collector artifacts."""
import json

SCHEMA = 'model-rollout.v1'


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()
