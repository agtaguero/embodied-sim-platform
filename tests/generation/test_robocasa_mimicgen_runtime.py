from local_platform.generation.robocasa_shared import source_repositories
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_platform.generation import robocasa_mimicgen_runtime as runtime
from local_platform.generation.source_replay import file_hash


@pytest.fixture
def bound_input(tmp_path, monkeypatch):
    definition = json.loads(runtime.DEFINITION.read_text())
    for name, record in definition['sources'].items():
        directory = tmp_path/'.runtimes/sources'/record['directory']
        directory.mkdir(parents=True)
        module = directory/name/'__init__.py'
        module.parent.mkdir(parents=True, exist_ok=True)
        module.write_text('# fixed fixture module\n')
    template = tmp_path/'.runtimes/sources/robocasa-mimicgen-source'/definition['template']
    template.parent.mkdir(parents=True, exist_ok=True); template.write_text('{}')
    compat = tmp_path/'.runtimes/sources/robocasa-source'/definition['pretrain_compat']['source']
    compat.parent.mkdir(parents=True, exist_ok=True); compat.write_text('# official pretrain fixture\n')
    definition['pretrain_compat']['sha256'] = file_hash(compat)
    raw = tmp_path/'input.hdf5'; raw.write_bytes(b'fixed retained source')
    prepared = tmp_path/definition['prepared']['path']
    prepared.parent.mkdir(parents=True); prepared.write_bytes(b'fixed official datagen info')
    definition['input_sha256'] = file_hash(raw)
    definition['prepared'].update(sha256=file_hash(prepared), source_input_sha256=file_hash(raw))
    official = {'source': {'id': definition['source_id']}, 'episodes': []}
    provenance = {'schema_version': 'robocasa-mimicgen-input.v1', 'sha256': file_hash(raw),
        'source_identity': official, 'selection': {'n': 10, 'filter_key': None},
        'original_published_hdf5': False, 'hdf5_path': str(raw),
        'selected_episodes': [{'hdf5_demo': key} for key in definition['prepared']['demo_keys']]}
    provenance_path = tmp_path/definition['input_provenance']
    provenance_path.parent.mkdir(parents=True); provenance_path.write_text(json.dumps(provenance))
    definition['input_provenance_sha256'] = file_hash(provenance_path)
    config = tmp_path/'binding.json'; config.write_text(json.dumps(definition))
    monkeypatch.setattr(runtime, 'DEFINITION', config)
    monkeypatch.setattr(runtime.software_egl, 'identity', lambda **kwargs: {'renderer': 'test-software'})
    monkeypatch.setattr(runtime.software_egl, 'configure', lambda expected: expected)
    monkeypatch.setattr(runtime.robocasa_mimicgen_assets, 'identity',
        lambda *a, **kw: {'manifest_sha256': kw['expected_manifest_sha256'], 'assets_verified': kw['fresh']})
    fresh_calls = []
    def source(source_id, root, *, fresh):
        fresh_calls.append(fresh)
        return copy.deepcopy(official)
    monkeypatch.setattr(runtime, 'source_identity', source)
    def git(command, **kwargs):
        if command[3] == 'status':
            return ''
        directory = Path(command[2]).name
        return next(record['revision'] for record in definition['sources'].values() if record['directory'] == directory)
    monkeypatch.setattr(source_repositories.subprocess, 'check_output', git)
    recipe = dict(provider='robocasa_mimicgen', benchmark_id='robocasa', task_id='PickPlaceCounterToSink',
        robot_id='PandaOmron', method='DEMO_AUGMENT', source_kind='official', backend_id='mujoco',
        control_mode='HYBRID_MOBILE_BASE_OSC_POSE')
    execution = dict(runtime_root=str(tmp_path), versions={'numpy': 'fixed'}, **runtime.execution_binding(tmp_path))
    monkeypatch.setattr(runtime.importlib.metadata, 'version', lambda name: 'fixed')
    monkeypatch.setattr(runtime.importlib, 'import_module', lambda name: SimpleNamespace(
        __file__=str(Path(execution['mimicgen_runtime']['sources'][name]['path'])/name/'__init__.py')))
    monkeypatch.setattr(runtime.sys, 'path', list(runtime.sys.path))
    for key in ('MUJOCO_GL', 'NUMBA_CACHE_DIR', 'MPLCONFIGDIR'):
        monkeypatch.setenv(key, str(tmp_path/key))
    return SimpleNamespace(spec={'recipe': recipe, 'execution': execution}, root=tmp_path,
        raw=raw, prepared=prepared, provenance=provenance_path, template=template, fresh_calls=fresh_calls)


def test_execution_rechecks_source_and_pinned_import_paths(bound_input):
    binding = runtime.verify_execution(bound_input.spec)
    assert binding['mimicgen_prepared']['source_input_sha256'] == file_hash(bound_input.raw)
    assert bound_input.fresh_calls == [False, True]


@pytest.mark.parametrize('changed', ['raw', 'prepared', 'template', 'source_labels', 'package', 'import', 'task'])
def test_execution_rejects_changed_source_or_runtime(bound_input, monkeypatch, changed):
    f = bound_input
    if changed in ('raw', 'prepared', 'template'):
        getattr(f, changed).write_bytes(b'changed')
    elif changed == 'source_labels':
        value = json.loads(f.provenance.read_text())
        value['selected_episodes'].reverse(); f.provenance.write_text(json.dumps(value))
    elif changed == 'package':
        monkeypatch.setattr(runtime.importlib.metadata, 'version', lambda name: 'different')
    elif changed == 'import':
        monkeypatch.setattr(runtime.importlib, 'import_module', lambda name: SimpleNamespace(__file__='/tmp/other/module.py'))
    else:
        f.spec['recipe']['task_id'] = 'UnsupportedTask'
    with pytest.raises(ValueError):
        runtime.verify_execution(f.spec)


def test_catalog_requires_ten_matching_successes(monkeypatch):
    from local_platform.generation import catalog
    key = 'robocasa.PickPlaceCounterToSink.mimicgen.v1'
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'available': True, 'reason': '', 'versions': {'mimicgen': 'fixed', 'robomimic': 'fixed'}, 'python': '/test/python'})
    monkeypatch.setattr(runtime, 'execution_binding', lambda *args: {'mimicgen_input': {'selected_episodes': [{}]*10}})
    evidence = {}
    monkeypatch.setattr(catalog, '_evidence', lambda: evidence)
    item = catalog.get_catalog(recipe_ids={key})['items'][0]
    assert not item['available'] and item['source_episode_count'] == 10
    evidence[key] = {'status': 'passed', 'identity_sha256': item['identity_sha256'], 'accepted_episodes': 9}
    assert not catalog.get_catalog(recipe_ids={key})['items'][0]['available']
    evidence[key]['accepted_episodes'] = 10
    assert catalog.get_catalog(recipe_ids={key})['items'][0]['available']
