"""Frozen, task-specific official MimicGen drawer inputs and import bindings."""
from __future__ import annotations

import importlib
import importlib.metadata
import os
from pathlib import Path
from local_platform.runtime_paths import runtime_source
import re
import subprocess
import sys

from local_platform.data_assets.dataset import read_json
from ..source_replay import file_hash
from ... import robocasa_assets as robocasa_mimicgen_assets
from .source import source_identity

ROOT = Path(__file__).resolve().parents[3]
DEFINITION = ROOT / 'config/generation/robocasa-mimicgen-drawers.json'
TASKS = ('OpenDrawer', 'CloseDrawer')


def _checksum(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def task_binding(task_id):
    definition = read_json(DEFINITION)
    if (definition.get('schema_version') != 'robocasa-mimicgen-drawers-binding.v1'
            or set(definition.get('tasks', {})) != set(TASKS) or task_id not in TASKS):
        raise ValueError('Unsupported RoboCasa MimicGen drawer binding')
    return definition, definition['tasks'][task_id]


def _inside(root, relative):
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('Drawer input path escapes its runtime root')
    return path


def _selected_input(task, record, official):
    rows = record.get('selected_episodes')
    expected = task['selected_source_episodes']
    if not isinstance(rows, list) or len(rows) != 10 or len(expected) != 10:
        raise ValueError('Drawer input requires the ten frozen source demonstrations')
    available = {row['key']: row for row in official['episodes']}
    for row, fixed in zip(rows, expected):
        episode = available.get(fixed['source_key'], {})
        if (row.get('hdf5_demo') != fixed['adapted_hdf5_key']
                or row.get('source_episode') != fixed['source_key']
                or row.get('samples') != fixed['steps']
                or row.get('states', {}).get('shape') != [fixed['steps'], fixed['state_width']]
                or row.get('states', {}).get('dtype') != '<f8'
                or row.get('actions', {}).get('shape') != [fixed['steps'], 12]
                or row.get('actions', {}).get('dtype') != '<f8'
                or row.get('ep_meta_sha256') != fixed['episode_metadata_sha256']
                or row.get('official_forward_roundtrip_bitwise') is not True
                or episode.get('steps') != fixed['steps']
                or episode.get('state_width') != fixed['state_width']
                or episode.get('metadata_sha256') != fixed['episode_metadata_sha256']):
            raise ValueError('Drawer selected source demonstration identity differs')


def _prepared_annotations(prepared, task_id):
    import h5py
    with h5py.File(prepared['path'], 'r') as dataset:
        if ('data' not in dataset or set(dataset['data']) != set(prepared['demo_keys'])
                or 'mask' in dataset):
            raise ValueError('Official drawer prepared demo pool differs')
        for label in prepared['demo_keys']:
            info = dataset['data'][label].get('datagen_info')
            if (info is None or info.attrs.get('env_interface_name') != 'MG_' + task_id
                    or info.attrs.get('env_interface_type') != 'robosuite'):
                raise ValueError('Official drawer prepared interface differs')


def execution_binding(runtime_root, task_id, *, fresh=False):
    """Fail closed until source conversion and official preparation are frozen."""
    root = Path(runtime_root).resolve()
    definition, task = task_binding(task_id)
    prepared_spec = task.get('prepared', {})
    if (not all(_checksum(task.get(key)) for key in ('input_sha256', 'input_provenance_sha256', 'template_sha256'))
            or not _checksum(prepared_spec.get('sha256'))
            or prepared_spec.get('source_input_sha256') != task['input_sha256']):
        raise ValueError('Official drawer input and preparation identity is not ready: ' + task_id)
    if (task.get('recipe_id') != f'robocasa.{task_id}.mimicgen.v1'
            or prepared_spec.get('interface_name') != 'MG_' + task_id
            or prepared_spec.get('interface_type') != 'robosuite'
            or prepared_spec.get('demo_keys') != [f'demo_{i}' for i in range(10)]):
        raise ValueError('Official drawer task/interface binding differs')
    sources = {}
    for name, record in definition['sources'].items():
        path = (runtime_source(root, record['directory'])).resolve(strict=True)
        def git(*args):
            return subprocess.check_output(['git', '-C', str(path), *args],
                text=True, stderr=subprocess.PIPE, timeout=15).strip()
        if (git('rev-parse', 'HEAD') != record['revision'] or
                git('status', '--porcelain', '--untracked-files=no', '--ignore-submodules=untracked')):
            raise ValueError('MimicGen requires clean frozen official source: ' + name)
        sources[name] = dict(path=str(path), revision=record['revision'])
    template = Path(sources['mimicgen']['path']) / task['template']
    compat = definition['pretrain_compat']
    official_pretrain = Path(sources['robocasa']['path']) / compat['source']
    if file_hash(template) != task['template_sha256']:
        raise ValueError('Official drawer template identity differs')
    if file_hash(official_pretrain) != compat['sha256']:
        raise ValueError('Official pretrain configuration identity differs')
    runtime = dict(task_id=task_id, sources=sources,
        template=dict(path=str(template), sha256=task['template_sha256']),
        pretrain_compat=dict(path=str(official_pretrain), sha256=compat['sha256'], kwargs=compat['kwargs']))
    official = source_identity(task_id, root, fresh=fresh)
    source = official['source']
    expected_source = dict(id=task['source_id'], task_id=task_id, benchmark_id='robocasa',
        robot_id='PandaOmron', control_mode='HYBRID_MOBILE_BASE_OSC_POSE',
        sha256=task['source_archive_sha256'], source_index_sha256=task['source_index_sha256'],
        dataset_meta_sha256=task['dataset_meta_sha256'])
    if any(source.get(key) != value for key, value in expected_source.items()):
        raise ValueError('Official drawer source/task binding differs')
    provenance_path = _inside(root, task['input_provenance'])
    if file_hash(provenance_path) != task['input_provenance_sha256']:
        raise ValueError('Drawer adapted source provenance file differs')
    input_record = read_json(provenance_path)
    if (input_record.get('schema_version') != 'robocasa-mimicgen-input.v1'
            or input_record.get('task_id') != task_id
            or input_record.get('source_id') != task['source_id']
            or input_record.get('source_identity') != official
            or input_record.get('sha256') != task['input_sha256']
            or input_record.get('selection', {}).get('filter_key') is not None
            or input_record.get('selection', {}).get('n') != 10
            or input_record.get('original_published_hdf5') is not False):
        raise ValueError('Drawer adapted source provenance differs')
    _selected_input(task, input_record, official)
    source_hdf5 = _inside(root, input_record['hdf5_path'])
    if file_hash(source_hdf5) != task['input_sha256']:
        raise ValueError('Drawer adapted source HDF5 differs')
    prepared = dict(prepared_spec, path=str(_inside(root, prepared_spec['path'])))
    if (file_hash(prepared['path']) != prepared['sha256']
            or prepared['demo_keys'] != [row['hdf5_demo'] for row in input_record['selected_episodes']]):
        raise ValueError('Official drawer prepared source identity differs')
    _prepared_annotations(prepared, task_id)
    runtime['assets'] = robocasa_mimicgen_assets.identity(root,
        expected_manifest_sha256=definition['assets_manifest_sha256'], fresh=True)
    return dict(official_source=official, mimicgen_input=input_record,
                mimicgen_prepared=prepared, mimicgen_runtime=runtime)


def verify_execution(spec):
    """Revalidate this exact task and import only the frozen official code."""
    execution, recipe = spec['execution'], spec['recipe']
    task_id = recipe.get('task_id')
    expected = dict(id=f'robocasa.{task_id}.mimicgen.v1', provider='robocasa_mimicgen_drawers',
        benchmark_id='robocasa', robot_id='PandaOmron', method='DEMO_AUGMENT',
        source_kind='official', backend_id='mujoco', control_mode='HYBRID_MOBILE_BASE_OSC_POSE')
    if task_id not in TASKS or any(recipe.get(key) != value for key, value in expected.items()):
        raise ValueError('Unsupported RoboCasa MimicGen drawer task or execution binding')
    current = execution_binding(execution['runtime_root'], task_id, fresh=True)
    if any(execution.get(key) != value for key, value in current.items()):
        raise ValueError('RoboCasa drawer source or preparation changed after plan creation')
    for name, version in execution['versions'].items():
        if importlib.metadata.version(name) != version:
            raise ValueError('MimicGen runtime package changed: ' + name)
    os.environ.setdefault('MUJOCO_GL', 'egl')
    os.environ.setdefault('NUMBA_CACHE_DIR', str(Path(execution['runtime_root']) / '.cache/robocasa/numba'))
    os.environ.setdefault('MPLCONFIGDIR', str(Path(execution['runtime_root']) / '.cache/robocasa/matplotlib'))
    for source in current['mimicgen_runtime']['sources'].values():
        sys.path.insert(0, source['path'])
    for name in ('robosuite', 'robocasa', 'robomimic', 'mimicgen'):
        module = importlib.import_module(name)
        expected = Path(current['mimicgen_runtime']['sources'][name]['path']) / name / '__init__.py'
        if Path(module.__file__).resolve() != expected.resolve():
            raise ValueError('Imported module differs from frozen official source: ' + name)
    return current
