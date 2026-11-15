"""Independent checkpoint process for the original LIBERO metric algorithm API."""
import argparse
import hashlib
import json
from pathlib import Path

from local_platform.native.policy_rpc import serve
from .catalog import MODELS
from .libero_metric import BOUNDARY, MetricPolicy


class TaskMetricPolicy(MetricPolicy):
    def __init__(self, policy, instructions, seed):
        self.instructions = instructions
        super().__init__(policy, next(iter(instructions.values())), seed)

    def select_task(self, task_id):
        self.set_instruction(self.instructions[task_id])


def create_policy(config):
    if (not isinstance(config, dict) or set(config) != {'schema', 'vla_key', 'manifest_path',
            'model_manifest_sha256', 'instructions', 'seed', 'boundary'}
            or config['schema'] != 'libero-metric-policy.v2' or config['boundary'] != BOUNDARY
            or config['vla_key'] not in MODELS or type(config['seed']) is not int
            or not 0 <= config['seed'] < 2**31):
        raise ValueError('Unsupported frozen LIBERO metric policy configuration')
    instructions = config['instructions']
    if (not isinstance(instructions, dict) or not 1 <= len(instructions) <= 130
            or any(not isinstance(key, str) or not key or len(key) > 256
                   or not isinstance(value, str) or not value.strip() or len(value) > 4096
                   for key, value in instructions.items())):
        raise ValueError('Invalid frozen LIBERO task instructions')
    from .policy import VLAPolicy
    policy = VLAPolicy({'vla_key': config['vla_key'], 'manifest_path': config['manifest_path']})
    if policy.manifest_sha256 != config['model_manifest_sha256']:
        raise ValueError('LIBERO model manifest differs from the frozen invocation')
    return TaskMetricPolicy(policy, instructions, config['seed'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--identity', required=True)
    parser.add_argument('--socket', type=Path, required=True)
    parser.add_argument('--ready', type=Path, required=True)
    args = parser.parse_args()
    with args.config.open('rb') as stream:
        raw = stream.read(4 * 1024**2 + 1)
    if len(raw) > 4 * 1024**2 or hashlib.sha256(raw).hexdigest() != args.identity:
        raise ValueError('LIBERO metric policy request changed or exceeds its budget')
    config = json.loads(raw)
    policy = create_policy(config)

    def ready():
        import os
        import sys
        temporary = args.ready.with_suffix('.tmp')
        if args.ready.exists():
            raise FileExistsError('Use a fresh policy readiness path')
        with temporary.open('x') as stream:
            json.dump({'schema': 'native-policy-ready.v1', 'pid': os.getpid(),
                'identity': args.identity, 'python': sys.executable, 'socket': str(args.socket),
                'model_manifest_sha256': config['model_manifest_sha256'], 'boundary': BOUNDARY,
                'validation_status': 'LOADED_NOT_QUALIFIED'}, stream)
        temporary.replace(args.ready)

    methods = ('select_task', 'reset', 'get_action', 'summary')
    serve(args.socket, args.identity, {name: getattr(policy, name) for name in methods}, ready=ready)


if __name__ == '__main__':
    main()
