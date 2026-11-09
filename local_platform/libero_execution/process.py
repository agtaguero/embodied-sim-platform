"""Prepare one continuous LIBERO policy and native sequence for supervision."""
import hashlib
import json
from pathlib import Path

from ..native_rpc_invocation import execute as supervise
from ..runtime_paths import runtime_python
from ..runners.libero import resolve_task
from ..vla.catalog import MODELS
from ..vla.libero_metric import BOUNDARY
from .native import validate_configuration
from .results import collect


def prepare_workspace(spec, socket_path):
    config, model = spec['configuration'], spec['model']
    validate_configuration(config)
    definition = MODELS[model['vla_key']]
    if model['vla_key'] in {'oft-libero10', 'groot17-libero10'} and any(
            resolve_task(row['task_id'])['suite'] != 'libero_10' for row in config['inputs']['tasks']):
        raise ValueError('This checkpoint is registered only for LIBERO-10 tasks')
    output, project = Path(spec['cwd']), Path(spec['project'])
    output.mkdir(parents=True, exist_ok=False)
    policy_config = {'schema': 'libero-metric-policy.v2', 'vla_key': model['vla_key'],
        'manifest_path': model['manifest_path'], 'model_manifest_sha256': model['model_manifest_sha256'],
        'instructions': {row['task_id']: row['language'] for row in config['inputs']['tasks']},
        'seed': config['seed'], 'boundary': BOUNDARY}
    identities = {}
    for name, value in (('native', config), ('policy', policy_config)):
        payload = json.dumps(value, sort_keys=True, allow_nan=False).encode()
        (output / f'{name}-config.json').write_bytes(payload)
        identities[name] = hashlib.sha256(payload).hexdigest()
    policy = [str(runtime_python(project, definition['runtime'])), '-u', '-m', 'local_platform.vla.libero_metric_worker',
              '--config', str(output / 'policy-config.json'), '--identity', identities['policy'],
              '--socket', str(socket_path), '--ready', str(output / 'policy-ready.json')]
    native = [str(runtime_python(project, 'libero')), '-u', '-m', 'local_platform.libero_execution.worker',
              '--config', str(output / 'native-config.json'), '--identity', identities['native'],
              '--socket', str(socket_path), '--policy-identity', identities['policy'], '--output', str(output)]
    return {**spec, 'policy_identity': identities['policy'], 'policy_argv': policy, 'argv': native}


def execute(spec, **options):
    return supervise(spec, prepare_workspace=prepare_workspace, collect=collect, **options)
