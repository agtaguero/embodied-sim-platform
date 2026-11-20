from local_platform.generation.robocasa_shared import source_repositories
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import h5py
import pytest

from local_platform.generation.robocasa_mimicgen_drawers import runtime
from local_platform.generation.source_replay import file_hash


@pytest.fixture(params=['OpenDrawer', 'CloseDrawer'])
def bound_input(tmp_path, monkeypatch, request):
    task_id = request.param
    definition = json.loads(runtime.DEFINITION.read_text())
    task = definition['tasks'][task_id]
    for name, record in definition['sources'].items():
        directory = tmp_path / '.runtimes/sources' / record['directory']
        module = directory / name / '__init__.py'
        module.parent.mkdir(parents=True, exist_ok=True)
        module.write_text('# fixed fixture module\n')
    template = tmp_path / '.runtimes/sources/robocasa-mimicgen-source' / task['template']
    template.parent.mkdir(parents=True, exist_ok=True)
    template.write_text('{}')
    task['template_sha256'] = file_hash(template)
    compat = tmp_path / '.runtimes/sources/robocasa-source' / definition['pretrain_compat']['source']
    compat.parent.mkdir(parents=True, exist_ok=True)
    compat.write_text('# official pretrain fixture\n')
    definition['pretrain_compat']['sha256'] = file_hash(compat)
    raw = tmp_path / 'input.hdf5'
    raw.write_bytes(b'fixed retained source')
    prepared = tmp_path / task['prepared']['path']
    prepared.parent.mkdir(parents=True)
    with h5py.File(prepared, 'w') as out:
        for label in task['prepared']['demo_keys']:
            info = out.create_group(f'data/{label}/datagen_info')
            info.attrs.update(env_interface_name='MG_' + task_id, env_interface_type='robosuite')
    task['input_sha256'] = file_hash(raw)
    task['prepared'].update(sha256=file_hash(prepared), source_input_sha256=file_hash(raw))
    official = dict(source=dict(id=task['source_id'], task_id=task_id, benchmark_id='robocasa',
        robot_id='PandaOmron', control_mode='HYBRID_MOBILE_BASE_OSC_POSE',
        sha256=task['source_archive_sha256'], source_index_sha256=task['source_index_sha256'],
        dataset_meta_sha256=task['dataset_meta_sha256']), episodes=[])
    rows = []
    for row in task['selected_source_episodes']:
        official['episodes'].append(dict(key=row['source_key'], steps=row['steps'],
            state_width=row['state_width'], metadata_sha256=row['episode_metadata_sha256']))
        rows.append(dict(hdf5_demo=row['adapted_hdf5_key'], source_episode=row['source_key'],
            samples=row['steps'], ep_meta_sha256=row['episode_metadata_sha256'],
            official_forward_roundtrip_bitwise=True,
            # _array_record serializes dtype.str; these match converted inputs.
            states=dict(shape=[row['steps'], row['state_width']], dtype='<f8'),
            actions=dict(shape=[row['steps'], 12], dtype='<f8')))
    provenance = dict(schema_version='robocasa-mimicgen-input.v1', task_id=task_id, source_id=task['source_id'],
        sha256=file_hash(raw), source_identity=official, selection=dict(n=10, filter_key=None),
        original_published_hdf5=False, hdf5_path=str(raw), selected_episodes=rows)
    provenance_path = tmp_path / task['input_provenance']
    provenance_path.parent.mkdir(parents=True)
    provenance_path.write_text(json.dumps(provenance))
    task['input_provenance_sha256'] = file_hash(provenance_path)
    config = tmp_path / 'binding.json'
    config.write_text(json.dumps(definition))
    monkeypatch.setattr(runtime, 'DEFINITION', config)
    monkeypatch.setattr(runtime.software_egl, 'identity', lambda **kwargs: {'renderer': 'test-software'})
    monkeypatch.setattr(runtime.software_egl, 'configure', lambda expected: expected)
    monkeypatch.setattr(runtime.robocasa_mimicgen_assets, 'identity',
        lambda *a, **kw: {'manifest_sha256': kw['expected_manifest_sha256'], 'assets_verified': kw['fresh']})
    fresh_calls = []
    def source(selected_task, root, *, fresh):
        assert selected_task == task_id
        fresh_calls.append(fresh)
        return copy.deepcopy(official)
    monkeypatch.setattr(runtime, 'source_identity', source)
    def git(command, **kwargs):
        if command[3] == 'status':
            return ''
        directory = Path(command[2]).name
        return next(record['revision'] for record in definition['sources'].values() if record['directory'] == directory)
    monkeypatch.setattr(source_repositories.subprocess, 'check_output', git)
    recipe = dict(id=f'robocasa.{task_id}.mimicgen.v1', provider='robocasa_mimicgen_drawers',
        benchmark_id='robocasa', task_id=task_id, robot_id='PandaOmron', method='DEMO_AUGMENT',
        source_kind='official', backend_id='mujoco', control_mode='HYBRID_MOBILE_BASE_OSC_POSE')
    execution = dict(runtime_root=str(tmp_path), versions={'numpy': 'fixed'},
        **runtime.execution_binding(tmp_path, task_id))
    monkeypatch.setattr(runtime.importlib.metadata, 'version', lambda name: 'fixed')
    monkeypatch.setattr(runtime.importlib, 'import_module', lambda name: SimpleNamespace(
        __file__=str(Path(execution['mimicgen_runtime']['sources'][name]['path']) / name / '__init__.py')))
    monkeypatch.setattr(runtime.sys, 'path', list(runtime.sys.path))
    for key in ('MUJOCO_GL', 'NUMBA_CACHE_DIR', 'MPLCONFIGDIR'):
        monkeypatch.setenv(key, str(tmp_path / key))
    return SimpleNamespace(spec={'recipe': recipe, 'execution': execution}, root=tmp_path,
        raw=raw, prepared=prepared, provenance=provenance_path, template=template,
        config=config, task_id=task_id, fresh_calls=fresh_calls)


def test_execution_rechecks_task_source_and_pinned_import_paths(bound_input):
    binding = runtime.verify_execution(bound_input.spec)
    assert binding['mimicgen_prepared']['source_input_sha256'] == file_hash(bound_input.raw)
    assert binding['mimicgen_runtime']['task_id'] == bound_input.task_id
    assert bound_input.fresh_calls == [False, True]


@pytest.mark.parametrize('changed', ['raw', 'prepared', 'template', 'provenance', 'package', 'import',
                                    'task', 'recipe_id', 'robot', 'null_prepared'])
def test_execution_rejects_changed_source_or_runtime(bound_input, monkeypatch, changed):
    f = bound_input
    if changed in ('raw', 'prepared', 'template', 'provenance'):
        getattr(f, changed).write_bytes(b'changed')
    elif changed == 'package':
        monkeypatch.setattr(runtime.importlib.metadata, 'version', lambda name: 'different')
    elif changed == 'import':
        monkeypatch.setattr(runtime.importlib, 'import_module', lambda name: SimpleNamespace(__file__='/tmp/other/module.py'))
    elif changed == 'null_prepared':
        value = json.loads(f.config.read_text())
        value['tasks'][f.task_id]['prepared']['sha256'] = None
        f.config.write_text(json.dumps(value))
    else:
        field = {'task': 'task_id', 'recipe_id': 'id', 'robot': 'robot_id'}[changed]
        f.spec['recipe'][field] = 'Different'
    with pytest.raises(ValueError):
        runtime.verify_execution(f.spec)


@pytest.mark.parametrize('changed', ['source_key', 'metadata', 'shape', 'dtype', 'interface', 'extra_demo', 'mask'])
def test_binding_rejects_wrong_provenance_or_annotations_even_before_plan(bound_input, changed):
    f = bound_input
    definition = json.loads(f.config.read_text())
    task = definition['tasks'][f.task_id]
    if changed in ('source_key', 'metadata', 'shape', 'dtype'):
        provenance = json.loads(f.provenance.read_text())
        row = provenance['selected_episodes'][0]
        if changed == 'source_key':
            row['source_episode'] = 'episode_000010'
        elif changed == 'metadata':
            row['ep_meta_sha256'] = 'f' * 64
        elif changed == 'shape':
            row['states']['shape'][1] += 1
        else:
            row['actions']['dtype'] = '<f4'
        f.provenance.write_text(json.dumps(provenance))
        task['input_provenance_sha256'] = file_hash(f.provenance)
    else:
        with h5py.File(f.prepared, 'a') as out:
            if changed == 'interface':
                out['data/demo_0/datagen_info'].attrs['env_interface_name'] = 'MG_Other'
            elif changed == 'extra_demo':
                out.create_group('data/demo_10')
            else:
                out.create_group('mask')
        task['prepared']['sha256'] = file_hash(f.prepared)
    f.config.write_text(json.dumps(definition))
    with pytest.raises(ValueError):
        runtime.execution_binding(f.root, f.task_id)


def test_unprepared_binding_fails_before_source_or_asset_work(tmp_path, monkeypatch):
    definition = json.loads(runtime.DEFINITION.read_text())
    definition['tasks']['OpenDrawer']['input_sha256'] = None
    path = tmp_path / 'unprepared.json'
    path.write_text(json.dumps(definition))
    monkeypatch.setattr(runtime, 'DEFINITION', path)
    monkeypatch.setattr(runtime, 'source_identity', lambda *a, **kw: pytest.fail('Unready input must fail first'))
    with pytest.raises(ValueError, match='not ready'):
        runtime.execution_binding(tmp_path, 'OpenDrawer')
