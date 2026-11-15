"""Freeze current checkpoint admission and independent native sequence inputs."""
from local_platform.native.source_identity import ROOT, execution_sources
import json
import os
from pathlib import Path
import subprocess

from ..evaluation_protocols import digest, get_protocol
from local_platform.native.input_identity import driver_identity, file_identity
from local_platform.native.runtime_identity import inspect_environment, pinned_packages
from ..runtime_paths import runtime_python, runtime_source
from ..vla.artifacts import verify_source
from ..vla.catalog import MODELS
from .contract import PROTOCOL_ID
from .native import validate_checkpoint_tasks


def implementation_sources():
    """Repository code bound into the LIBERO preflight."""
    names = sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / 'local_platform/libero_execution').glob('*.py'))
    names += ['local_platform/' + name for name in (
        'runners/libero.py', 'benchmarks/libero_catalog.py', 'native/execution_service.py', 'native/rpc_invocation.py', 'native/policy_rpc.py',
        'native/episode_media.py', 'native/processes.py', 'native/input_identity.py', 'runs/media.py', 'native/runtime_identity.py',
        'runtime_paths.py', 'models/control.py', 'model_entry/control.py')]
    return execution_sources(names)


def freeze(project, models, plan, model_id):
    project = Path(project).resolve(strict=True)
    model = models.model(model_id)
    if model.get('algorithm') not in MODELS:
        raise ValueError('LIBERO native evaluation requires a registered local checkpoint')
    key = model['algorithm']
    task_ids = [row['task_id'] for row in plan['configurations']]
    validate_checkpoint_tasks(key, task_ids)
    admission = models.pretrained_binding(model_id, verify_weights=True)
    source = runtime_source(project, MODELS[key]['source'])
    verify_source(source, model['source']['source_revision'])
    policy_sources, modules = [source], {}
    if key == 'oft-libero10':
        from ..vla.oft import TRANSFORMERS_REVISION
        transformer = runtime_source(project, 'oft-transformers-source')
        verify_source(transformer, TRANSFORMERS_REVISION)
        policy_sources.append(transformer)
        modules['transformers'] = transformer / 'src/transformers'
    runtime = MODELS[key]['runtime']
    policy_environment = inspect_environment(project, runtime, allowed_sources=tuple(policy_sources), modules=modules,
                                             python_version=admission['runtime']['python_version'])
    locks = [project / 'config/runtime-specs/libero' / name for name in ('requirements.txt', 'reference-requirements.txt')]
    native_source = runtime_source(project, 'libero-source')
    native_environment = inspect_environment(project, 'libero', allowed_sources=(native_source,),
                                             pins=pinned_packages(locks))
    argv = [str(runtime_python(project, 'libero')), '-m', 'local_platform.libero_execution.probe']
    for task_id in task_ids:
        argv.extend(('--task', task_id))
    environment = {**os.environ, 'PYTHONPATH': str(project), 'PYTHONDONTWRITEBYTECODE': '1'}
    environment.pop('PYTHONHOME', None)
    try:
        probe = subprocess.run(argv, cwd=project, env=environment, capture_output=True, text=True, timeout=120, check=True)
    except subprocess.TimeoutExpired as error:
        raise ValueError('LIBERO native input inspection timed out') from error
    except subprocess.CalledProcessError as error:
        raise ValueError('LIBERO native input inspection failed: ' + error.stderr[-2000:]) from error
    if len(probe.stdout) > 4 * 1024**2:
        raise ValueError('Native LIBERO input inspection exceeds its byte budget')
    inputs = json.loads(probe.stdout)
    if [row['task_id'] for row in inputs['tasks']] != task_ids:
        raise ValueError('Native LIBERO inspection differs from selected task order')
    files = [project / name for name in implementation_sources()]
    files += locks + [project / 'config/runtime-specs/libero/source.json']
    ffmpeg = project / '.runtimes/tools/bin/ffmpeg'
    value = {'schema': 'libero-native-preflight.v1', 'model_id': model_id,
             'model': {'vla_key': key, 'manifest_path': str(models.directory / 'models' / model_id / 'manifest.json'),
                       'model_manifest_sha256': admission['model_manifest_sha256']},
             'admission': admission, 'inputs': inputs,
             'environments': {'libero': native_environment, runtime: policy_environment},
             'ffmpeg': {'path': str(ffmpeg), **file_identity(ffmpeg)}, 'driver': driver_identity(),
             'protocol_sha256': get_protocol(PROTOCOL_ID)['sha256'],
             'implementation': {str(path.relative_to(project)): file_identity(path) for path in files},
             'official_score_available': False}
    return {**value, 'sha256': digest(value)}
