"""Frozen official MimicGen source, preparation and import bindings."""
from __future__ import annotations

import importlib
import importlib.metadata
import os
from pathlib import Path
from local_platform.runtime_paths import runtime_source
import subprocess
import sys

from local_platform.data_assets.dataset import read_json
from .source_replay import file_hash
from .robocasa_sources import source_identity
from .. import robocasa_assets as robocasa_mimicgen_assets

ROOT = Path(__file__).resolve().parents[2]
DEFINITION = ROOT/'config/generation/robocasa-mimicgen.json'


def execution_binding(runtime_root, *, fresh=False):
    root = Path(runtime_root).resolve()
    definition = read_json(DEFINITION)
    if definition.get('schema_version') != 'robocasa-mimicgen-binding.v1':
        raise ValueError('Invalid RoboCasa MimicGen binding')
    sources = {}
    for name, record in definition['sources'].items():
        path = (runtime_source(root, record['directory'])).resolve(strict=True)
        def git(*args):
            return subprocess.check_output(['git', '-C', str(path), *args],
                text=True, stderr=subprocess.PIPE, timeout=15).strip()
        if (git('rev-parse', 'HEAD') != record['revision'] or
                git('status', '--porcelain', '--untracked-files=no', '--ignore-submodules=untracked')):
            raise ValueError('MimicGen requires clean frozen official source: '+name)
        sources[name] = dict(path=str(path), revision=record['revision'])
    template = Path(sources['mimicgen']['path'])/definition['template']
    compat = definition['pretrain_compat']
    official_pretrain = Path(sources['robocasa']['path'])/compat['source']
    if file_hash(official_pretrain) != compat['sha256']:
        raise ValueError('Official pretrain configuration identity differs')
    runtime = dict(sources=sources, template=dict(path=str(template), sha256=file_hash(template)),
        pretrain_compat=dict(path=str(official_pretrain), sha256=compat['sha256'], kwargs=compat['kwargs']))
    runtime['assets'] = robocasa_mimicgen_assets.identity(root,
        expected_manifest_sha256=definition['assets_manifest_sha256'], fresh=True)
    official = source_identity(definition['source_id'], root, fresh=fresh)
    input_record = read_json(root/definition['input_provenance'])
    if (input_record.get('schema_version') != 'robocasa-mimicgen-input.v1' or
            input_record.get('source_identity') != official or
            input_record.get('sha256') != definition['input_sha256'] or
            input_record.get('selection', {}).get('filter_key') is not None or
            input_record.get('selection', {}).get('n') != 10 or
            input_record.get('original_published_hdf5') is not False):
        raise ValueError('MimicGen adapted source provenance differs')
    source_hdf5 = Path(input_record['hdf5_path'])
    if not source_hdf5.resolve().is_relative_to(root) or file_hash(source_hdf5) != definition['input_sha256']:
        raise ValueError('MimicGen adapted source HDF5 differs')
    prepared = dict(definition['prepared'], path=str(root/definition['prepared']['path']))
    if (file_hash(prepared['path']) != prepared['sha256'] or
            prepared['source_input_sha256'] != input_record['sha256'] or
            prepared['demo_keys'] != [item['hdf5_demo'] for item in input_record['selected_episodes']]):
        raise ValueError('Official prepared source identity differs')
    return dict(official_source=official, mimicgen_input=input_record,
                mimicgen_prepared=prepared, mimicgen_runtime=runtime)


def verify_execution(spec):
    """Revalidate selected inputs and import only the frozen official code."""
    execution = spec['execution']
    recipe = spec['recipe']
    if any(recipe.get(key) != value for key, value in dict(provider='robocasa_mimicgen',
            benchmark_id='robocasa', task_id='PickPlaceCounterToSink', robot_id='PandaOmron',
            method='DEMO_AUGMENT', source_kind='official', backend_id='mujoco',
            control_mode='HYBRID_MOBILE_BASE_OSC_POSE').items()):
        raise ValueError('Unsupported RoboCasa MimicGen task or execution binding')
    current = execution_binding(execution['runtime_root'], fresh=True)
    if any(execution.get(key) != value for key, value in current.items()):
        raise ValueError('RoboCasa MimicGen source or preparation changed after plan creation')
    for name, version in execution['versions'].items():
        if importlib.metadata.version(name) != version:
            raise ValueError('MimicGen runtime package changed: '+name)
    os.environ.setdefault('MUJOCO_GL', 'egl')
    os.environ.setdefault('NUMBA_CACHE_DIR', str(Path(execution['runtime_root'])/'.cache/robocasa/numba'))
    os.environ.setdefault('MPLCONFIGDIR', str(Path(execution['runtime_root'])/'.cache/robocasa/matplotlib'))
    for source in current['mimicgen_runtime']['sources'].values():
        sys.path.insert(0, source['path'])
    for name in ('robosuite', 'robocasa', 'robomimic', 'mimicgen'):
        module = importlib.import_module(name)
        expected = Path(current['mimicgen_runtime']['sources'][name]['path'])/name/'__init__.py'
        if Path(module.__file__).resolve() != expected.resolve():
            raise ValueError('Imported module differs from frozen official source: '+name)
    return current
