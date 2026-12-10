"""Selected model and subprocess execution code bind without lifecycle/API spillover."""
import hashlib
import json
from pathlib import Path
import shutil
from types import SimpleNamespace as NS

import pytest

from local_platform.libero_execution import preflight as libero
from local_platform.robocasa_execution import model_registry as robocasa_model
from local_platform.robocasa_serial import service as robocasa_serial
from local_platform.robotwin_serial import service as robotwin_serial
from local_platform.vla.catalog import MODELS
from local_platform.vla.source_identity import implementation_sources as policy_sources

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize('key', sorted(MODELS))
@pytest.mark.parametrize('reader', [policy_sources, libero.implementation_sources], ids=['model', 'libero'])
def test_selected_checkpoint_binds_its_dynamic_adapter_without_other_models_or_control_plane(key, reader):
    sources = set(reader(key))
    selected = 'local_platform/vla/' + MODELS[key]['module'] + '.py'
    adapters = {'local_platform/vla/' + item['module'] + '.py' for item in MODELS.values()}
    assert sources & adapters == {selected}
    assert 'local_platform/vla/source_identity.py' in sources
    assert 'local_platform/vla/libero_metric_worker.py' in sources
    assert 'local_platform/vla/policy.py' in sources
    assert 'local_platform/integration/checkpoint_mapping.py' in sources
    assert not any(name.endswith('/control.py') or name.endswith('/api.py') for name in sources)


def test_robocasa_model_qualification_does_not_bind_sequence_api_or_registry_lifecycle():
    sources = set(robocasa_model.platform_sources())
    assert {'local_platform/robocasa_execution/model_registry.py',
            'local_platform/robocasa_execution/policy.py',
            'local_platform/robocasa_execution/native_input.py',
            'local_platform/robocasa_execution/native.py'} <= sources
    assert not any(name.endswith('/control.py') or name.endswith('/api.py') for name in sources)
    assert not {'local_platform/robocasa_execution/service.py',
                'local_platform/robocasa_execution/ledger.py',
                'local_platform/robocasa_execution/process.py'} & sources


@pytest.mark.parametrize('module,service,protocol,configuration,stream,native', [
    (robocasa_serial, robocasa_serial.RoboCasaSerialService, 'robocasa-pretrain-default.v4',
     {'task_id': 'CloseBlenderLid'},
     {'eval_seed': 7, 'split': 'pretrain', 'tasks': [{'task_id': 'CloseBlenderLid', 'max_steps': 900}]},
     {'7': {'schema': 'robocasa-official-sequence-runtime.v2',
            'tasks': [{'task_id': 'CloseBlenderLid', 'horizon': 900}], 'split': 'pretrain',
            'gym_kwargs': {'split': 'pretrain', 'seed': 7}}}),
    (robotwin_serial, robotwin_serial.RoboTwinSerialService, 'robotwin-serial-native.v4',
     {'id': 'stack_blocks_two:easy', 'task_id': 'stack_blocks_two', 'groups': {'difficulty': 'easy'}},
     {}, {'items': [{'task_id': 'stack_blocks_two', 'difficulty': 'easy'}]}),
], ids=['robocasa', 'robotwin'])
@pytest.mark.parametrize('changed', ['policy.py', 'io.py'])
def test_serial_preflight_binds_policy_bytes_directly_even_with_unchanged_model_qualification(
        tmp_path, monkeypatch, module, service, protocol, configuration, stream, native, changed):
    for name in module.implementation_sources():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    ffmpeg = tmp_path / '.runtimes/tools/bin/ffmpeg'
    ffmpeg.parent.mkdir(parents=True)
    ffmpeg.write_bytes(b'fixture-encoder')
    binding = {'native_python': '/fixture/python', 'native_source': '/fixture/source',
               'identity_sha256': 'a' * 64}
    subject = object.__new__(service)
    subject.project, subject.registry = tmp_path, NS(binding=lambda _: binding)
    monkeypatch.setattr(module.subprocess, 'run', lambda *args, **kwargs: NS(stdout=json.dumps(native)))
    monkeypatch.setattr(module, 'process_environment', lambda _: {})
    monkeypatch.setattr(module, 'driver_identity', lambda: {'fixture': True})
    plan = {'protocol': {'id': protocol}, 'configurations': [configuration]}
    before = subject.freeze(plan, [stream], {'model_id': 'unchanged-qualification'})
    benchmark = 'robocasa' if module is robocasa_serial else 'robotwin'
    name = f'local_platform/{benchmark}_execution/{changed}'
    path = tmp_path / name
    path.write_bytes(path.read_bytes() + b'\n# changed executable policy dependency\n')
    after = subject.freeze(plan, [stream], {'model_id': 'unchanged-qualification'})
    assert before['binding'] == after['binding']
    assert after['implementation'][name]['sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert before['implementation'][name] != after['implementation'][name]
    assert before['sha256'] != after['sha256']
