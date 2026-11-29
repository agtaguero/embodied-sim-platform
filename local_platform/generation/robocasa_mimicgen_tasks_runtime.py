"""Reviewed per-task official MimicGen inputs and import bindings."""
from __future__ import annotations

import importlib
import importlib.metadata
import os
from pathlib import Path
from .robocasa_shared.source_repositories import frozen_sources
import re
import sys

from . import software_egl
from local_platform.data_assets.dataset import read_json
from .source_replay import file_hash
from .. import robocasa_assets as robocasa_mimicgen_assets
from .robocasa_mimicgen_tasks_source import source_identity, load_task_definition
from .provider_registry import registration

ROOT = Path(__file__).resolve().parents[2]


def _checksum(value):
    return isinstance(value, str) and re.fullmatch(r'[0-9a-f]{64}', value) is not None


def task_binding(task_id):
    """Only a reviewed local task file with its own registration is executable."""
    definition = load_task_definition(task_id)
    task = definition.get('runtime', {})
    provider = registration(task.get('provider_id'))
    path = f'config/generation/robocasa-mimicgen-tasks/{task_id}.json'
    selected = [name for name in provider['sources']
                if name.startswith('config/generation/robocasa-mimicgen-tasks/')
                and '/assets/' not in name]
    if (definition.get('schema_version') != 'robocasa-mimicgen-task.v1'
            or definition.get('task_id') != task_id
            or definition.get('official_task_name') != task_id
            or provider['module'] != 'robocasa_mimicgen_tasks' or selected != [path]
            or task.get('recipe_id') != f'robocasa.{task_id}.mimicgen.v1'):
        raise ValueError('Unsupported official MimicGen task registration binding')
    return definition, task


def resolved_gripper_binding(env):
    """Read actual instantiated classes; an omitted default is never guessed."""
    robots = []
    for robot in env.base_env.robots:
        if robot is None:
            raise ValueError('Official robot binding is not initialized; observe after the official reset')
        grippers = {}
        for arm, gripper in sorted(robot.gripper.items()):
            cls = type(gripper)
            grippers[arm] = dict(class_name=cls.__module__ + '.' + cls.__qualname__,
                                 dof=int(gripper.dof))
        if not grippers:
            raise ValueError('Official environment has no instantiated gripper')
        model = type(robot.robot_model)
        robots.append(dict(robot_model=model.__module__ + '.' + model.__qualname__,
            default_gripper=dict(robot.robot_model.default_gripper),
            requested_gripper=robot.gripper_type, grippers=grippers))
    if not robots:
        raise ValueError('Official environment has no instantiated robot')
    return dict(selection='official_environment_default', robots=robots)


def recipe_binding(task_id):
    _, task = task_binding(task_id)
    return dict(id=task['recipe_id'], provider=task['provider_id'], task_id=task_id,
        benchmark_id='robocasa', robot_id='PandaOmron', method='DEMO_AUGMENT',
        source_kind='official', backend_id='mujoco', control_mode='HYBRID_MOBILE_BASE_OSC_POSE')

def _inside(root, relative):
    path = (root / relative).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('Task input path escapes its runtime root')
    return path


def _localized_input(root, task, source, record, official):
    """Rebind paths from the byte-pinned provenance only for a staged official source."""
    from local_platform.native.content import digest
    from .robocasa_mimicgen_tasks_source import bootstrap_assets
    from .robocasa_registry_sources import resource_path

    registered = Path(record["provenance_path"])
    relative = Path(task["input_provenance"])
    if not registered.is_absolute() or registered.parts[-len(relative.parts):] != relative.parts:
        raise ValueError("Native provenance does not identify its registered preparation path")
    original = registered.parents[len(relative.parts) - 1]
    raw_source = record["source_identity"]
    original_demo = original / ".local-data/source-replay" / source["id"]
    original_hdf5 = original / relative.with_name("source.hdf5")
    if raw_source.get("directory") != str(original_demo) or record["hdf5_path"] != str(original_hdf5):
        raise ValueError("Official source and HDF5 have different registered installation roots")
    bindings = []
    for item in bootstrap_assets(source, root):
        location = resource_path(item["path"], root).resolve(strict=True).relative_to(root)
        bindings.append({"path": item["path"], "sha256": item["sha256"], "resolved_path": str(original / location)})
    reconstructed = {**official, "directory": str(original_demo), "asset_bindings_sha256": digest(bindings)}
    if raw_source != reconstructed:
        raise ValueError("Relocated demonstrations differ from their pinned original source identity")
    current = {**record, "source_identity": official, "hdf5_path": str(root / relative.with_name("source.hdf5")),
               "provenance_path": str(root / relative)}
    return current, original


def _selected_input(task, record, official):
    rows = record.get('selected_episodes')
    expected = task['selected_source_episodes']
    if not isinstance(rows, list) or len(rows) != 10 or len(expected) != 10:
        raise ValueError('Task input requires the ten frozen source demonstrations')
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
            raise ValueError('Task selected source demonstration identity differs')


def official_interface_name(task_id):
    # The released environments use PickPlace; the official MimicGen fork uses PnP.
    name = 'PnP' + task_id.removeprefix('PickPlace') if task_id.startswith('PickPlace') else task_id
    return 'MG_' + name


def _prepared_annotations(prepared, task_id):
    import h5py
    with h5py.File(prepared['path'], 'r') as dataset:
        if ('data' not in dataset or set(dataset['data']) != set(prepared['demo_keys'])
                or 'mask' in dataset):
            raise ValueError('Official task prepared demo pool differs')
        for label in prepared['demo_keys']:
            info = dataset['data'][label].get('datagen_info')
            if (info is None or info.attrs.get('env_interface_name') != official_interface_name(task_id)
                    or info.attrs.get('env_interface_type') != 'robosuite'):
                raise ValueError('Official task prepared interface differs')


def execution_binding(runtime_root, task_id, *, fresh=False):
    return bind_execution(runtime_root, task_id, task_binding, fresh=fresh)


def verify_execution(spec):
    return verify_bound_execution(spec, recipe_binding, execution_binding)


def bind_execution(runtime_root, task_id, task_binding, *, fresh=False):
    """Fail closed until source conversion and official preparation are frozen."""
    root = Path(runtime_root).resolve()
    definition, task = task_binding(task_id)
    prepared_spec = task.get('prepared', {})
    resolved_gripper = task.get('resolved_gripper_binding')
    if (not all(_checksum(task.get(key)) for key in ('input_sha256', 'input_provenance_sha256', 'template_sha256'))
            or not _checksum(prepared_spec.get('sha256'))
            or prepared_spec.get('source_input_sha256') != task['input_sha256']
            or not isinstance(resolved_gripper, dict)
            or resolved_gripper.get('selection') != 'official_environment_default'
            or not resolved_gripper.get('robots')):
        raise ValueError('Official task input and preparation identity is not ready: ' + task_id)
    if (task.get('recipe_id') != f'robocasa.{task_id}.mimicgen.v1'
            or prepared_spec.get('interface_name') != official_interface_name(task_id)
            or prepared_spec.get('interface_type') != 'robosuite'
            or prepared_spec.get('demo_keys') != [f'demo_{i}' for i in range(10)]):
        raise ValueError('Official task/interface binding differs')
    if set(task['sources']) != {'robocasa', 'robosuite', 'mimicgen', 'robomimic'}:
        raise ValueError('Official runtime requires its four frozen repositories')
    selected = task.get('selected_source_episodes', [])
    if ([row.get('source_key') for row in selected] != definition['source']['frozen_selected_episode_keys']
            or [row.get('adapted_hdf5_key') for row in selected] != prepared_spec['demo_keys']):
        raise ValueError('Official selected source pool differs from the task definition')
    sources = frozen_sources(root, task['sources'])
    template = Path(sources['mimicgen']['path']) / task['template']
    compat = task['pretrain_compat']
    official_pretrain = Path(sources['robocasa']['path']) / compat['source']
    if file_hash(template) != task['template_sha256']:
        raise ValueError('Official task template identity differs')
    if file_hash(official_pretrain) != compat['sha256']:
        raise ValueError('Official pretrain configuration identity differs')
    runtime = dict(task_id=task_id, provider_id=task['provider_id'], sources=sources,
        resolved_gripper_binding=resolved_gripper, official_subtasks=task['official_subtasks'],
        template=dict(path=str(template), sha256=task['template_sha256']),
        pretrain_compat=dict(path=str(official_pretrain), sha256=compat['sha256'], kwargs=compat['kwargs']))
    official = source_identity(task_id, root, fresh=fresh)
    source = official['source']
    if source != definition['source']:
        raise ValueError('Official task source binding differs')
    provenance_path = _inside(root, task['input_provenance'])
    if file_hash(provenance_path) != task['input_provenance_sha256']:
        raise ValueError('Task adapted source provenance file differs')
    input_record = read_json(provenance_path)
    original_root = None
    if os.environ.get("SIM_PLATFORM_FROZEN_SOURCE_LAYOUT") == "robocasa-mimicgen/" + task_id:
        input_record, original_root = _localized_input(root, task, source, input_record, official)
    if (input_record.get('schema_version') != 'robocasa-mimicgen-input.v1'
            or input_record.get('task_id') != task_id
            or input_record.get('source_id') != definition['source']['id']
            or input_record.get('source_identity') != official
            or input_record.get('sha256') != task['input_sha256']
            or input_record.get('selection', {}).get('filter_key') is not None
            or input_record.get('selection', {}).get('n') != 10
            or input_record.get('original_published_hdf5') is not False):
        raise ValueError('Task adapted source provenance differs')
    _selected_input(task, input_record, official)
    source_hdf5 = _inside(root, input_record['hdf5_path'])
    if file_hash(source_hdf5) != task['input_sha256']:
        raise ValueError('Task adapted source HDF5 differs')
    prepared = dict(prepared_spec, path=str(_inside(root, prepared_spec['path'])))
    if (file_hash(prepared['path']) != prepared['sha256']
            or prepared['demo_keys'] != [row['hdf5_demo'] for row in input_record['selected_episodes']]):
        raise ValueError('Official task prepared source identity differs')
    _prepared_annotations(prepared, task_id)
    runtime['assets'] = robocasa_mimicgen_assets.identity(root,
        expected_manifest_sha256=task['assets_manifest_sha256'], fresh=True,
        **({"registered_root": original_root} if original_root is not None else {}))
    return dict(software_renderer=software_egl.identity(fresh=fresh), official_source=official, mimicgen_input=input_record,
                mimicgen_prepared=prepared, mimicgen_runtime=runtime)


def verify_bound_execution(spec, recipe_binding, execution_binding):
    """Revalidate this exact task and import only the frozen official code."""
    execution, recipe = spec['execution'], spec['recipe']
    task_id = recipe.get('task_id')
    expected = recipe_binding(task_id)
    if any(recipe.get(key) != value for key, value in expected.items()):
        raise ValueError('Unsupported RoboCasa MimicGen task or execution binding')
    from .identity import verified_release
    current = execution if verified_release(spec) else execution_binding(execution['runtime_root'], task_id, fresh=True)
    if any(execution.get(key) != value for key, value in current.items()):
        raise ValueError('RoboCasa task source or preparation changed after plan creation')
    for name, version in execution['versions'].items():
        if importlib.metadata.version(name) != version:
            raise ValueError('MimicGen runtime package changed: ' + name)
    software_egl.configure(execution['software_renderer'])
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
