"""Prepare one continuous LIBERO policy and native sequence for supervision."""
import hashlib
import json
from pathlib import Path

from local_platform.native.rpc_invocation import execute as supervise
from local_platform.native.input_identity import file_identity
from ..runtime_paths import runtime_python
from ..vla.catalog import MODELS
from ..vla.libero_suite import BOUNDARY
from .native import validate_configuration, validate_checkpoint_tasks
from .results import collect


def prepare_workspace(spec, socket_path):
    config, model = spec['configuration'], spec['model']
    validate_configuration(config)
    definition = MODELS[model['vla_key']]
    validate_checkpoint_tasks(model['vla_key'], [row['task_id'] for row in config['inputs']['tasks']])
    output, project = Path(spec['cwd']), Path(spec['project'])
    environment = {}
    if 'ffmpeg' in spec:
        ffmpeg = spec['ffmpeg']
        path = project / '.runtimes/tools/bin/ffmpeg'
        if not spec.get('paired_simulator') and ffmpeg != {'path': str(path), **file_identity(path)}:
            raise ValueError('Native video tool differs from its frozen identity')
        environment['SIM_PLATFORM_FFMPEG'] = str(path)
    output.mkdir(parents=True, exist_ok=False)
    policy_config = {'schema': 'libero-suite-policy.v1', 'vla_key': model['vla_key'],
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
    return {**spec, 'policy_identity': identities['policy'], 'native_identity': identities['native'], 'policy_argv': policy, 'argv': native,
            'environment': environment}


def execute(spec, *, simulator=None, **options):
    if simulator:
        spec = {**spec, 'paired_simulator': True}
    return supervise(spec, simulator=simulator, prepare_workspace=prepare_workspace, collect=collect, **options)
