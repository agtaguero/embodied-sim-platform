"""Capture capability evidence is separate from native expert-generation evidence."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from local_platform.data_assets.dataset import digest, read_json
from local_platform.native.source_identity import with_native_dependencies
from .identity import WORKER_SOURCES

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = ROOT / 'docs/validation/validation-capture-capabilities.json'
COMMON = ('capture.py', 'capture_models.py', 'capture_input.py', 'capture_worker.py', 'capture_catalog.py', 'capture_native.py')
DEPENDENCIES = {
    'portable': ('portable',),
    'maniskill': ('capture_maniskill.py', 'capture_assets.py', 'native.py', 'maniskill_shared/__init__.py', 'maniskill_shared/common.py'),
    'robotwin': ('capture_assets.py', 'capture_robotwin.py', 'native.py', 'robotwin_shared/__init__.py', 'robotwin_shared/expert.py', 'robotwin_augmentation_kinematics.py'),
}


def code_sources(backend='portable'):
    if backend not in DEPENDENCIES:
        raise ValueError('Unregistered capture backend')
    base = ROOT / 'local_platform/generation'
    paths = {base / name for name in COMMON}
    for name in DEPENDENCIES[backend]:
        path = base / name
        paths.update(path.rglob('*.py') if path.is_dir() else [path])
    paths.update(ROOT / name for name in WORKER_SOURCES)
    if backend in {'maniskill', 'robotwin'}:
        paths.add(ROOT / 'local_platform/runners' / (backend + '.py'))
        paths.add(ROOT / 'config/runtime-specs' / backend / 'tasks.json')
    if backend == 'robotwin':
        paths.update([ROOT / 'local_platform/runners/robocasa.py', ROOT / 'local_platform/benchmarks/catalog.py'])
    return with_native_dependencies(ROOT, [str(path.relative_to(ROOT)) for path in paths])


def code_identity(backend='portable'):
    return digest({name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in code_sources(backend)})


def controls(backend):
    return {'protocol': 'local-capture-input.v1' if backend == 'portable' else 'local-capture-input.v2',
            'arms': ['left', 'right'] if backend == 'robotwin' else ['single'], 'frames': ['world'],
            'angular_velocity_supported': backend == 'robotwin', 'gripper_supported': backend != 'portable',
            'velocity_limits_m_s': {'per_axis': .1, 'norm': .15},
            'angular_velocity_limits_rad_s': {'per_axis': .5, 'norm': .75},
            'gripper_range': [-1, 1], 'control_window': '15 native physics steps' if backend == 'robotwin' else 'one native control period'}


def portable_recipe(config=None):
    """Manual capture owns this task; it is not a generation capability."""
    from .catalog import _runtime
    from .portable.task import ROBOT_ID, TASK_ID, task_identity
    runtime = _runtime(config or {}, 'generation-mujoco', ('numpy', 'mujoco'), None)
    execution = {key: value for key, value in runtime.items() if key not in {'available', 'reason'}}
    execution['code_sha256'] = code_identity('portable')
    recipe = {'id': 'portable.panda_push_cube.mujoco.capture.v1',
              'task_id': TASK_ID, 'benchmark_id': 'portable', 'backend_id': 'mujoco',
              'robot_id': ROBOT_ID, 'control_mode': 'joint_position',
              'capture_backend': 'portable', 'capture_schema': 'native-capture.v1',
              'method': 'HUMAN_TELEOPERATION', 'controls': controls('portable'),
              'task_spec_sha256': task_identity(), 'execution': execution}
    return recipe, '' if runtime.get('available') else runtime.get('reason') or '采集运行时不可用'


def _admit(recipe, reason, evidence):
    identity = digest(recipe)
    entry = evidence.get(recipe['id'], {})
    verified = (entry.get('status') == 'passed' and entry.get('identity_sha256') == identity
                and entry.get('accepted_episodes', 0) > 0 and entry.get('hardware_validated') == [])
    return {**recipe, 'identity_sha256': identity, 'available': not reason and verified,
            'dependencies_available': not reason,
            'reason': reason or ('' if verified else '当前采集身份尚未完成独立原生协议验收'),
            'validation_evidence': entry if verified else None}


def get_catalog(generation, config=None):
    try:
        saved = read_json(EVIDENCE)
        evidence = saved.get('recipes', {}) if saved.get('schema_version') == 'capture-capability-evidence.v1' else {}
    except (OSError, ValueError):
        evidence = {}
    items = []
    for source in generation['items']:
        if source.get('method') != 'SCRIPT_PLANNER':
            continue
        if source.get('provider') == 'maniskill_motionplanning' and source.get('task_id') in {'PushCube-v1', 'PickCube-v1'} and source.get('robot_id') == 'panda':
            backend = 'maniskill'
        elif source.get('provider') == 'robotwin_expert' and source.get('task_id') == 'stack_blocks_two' and source.get('robotwin_task_config') == 'clean' and source.get('robot_id') == 'aloha-agilex':
            backend = 'robotwin'
        else:
            continue
        code = code_identity(backend)
        execution = dict(source['execution'], code_sha256=code)
        reason = source.get('reason') if not source.get('available') else ''
        # Native capture has its own execution/evidence gate; missing expert
        # evidence alone does not mean a simulator dependency is unavailable.
        if source.get('validation_status') == 'dependencies_checked' and reason == '该任务／方法／后端尚未完成当前版本的完整轨迹生成验收':
            reason = ''
        if backend == 'maniskill' and not reason:
            from .capture_assets import panda_identity
            try:
                execution['capture_robot_assets'] = panda_identity(execution['python'])
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                reason = str(exc)
        if backend == 'robotwin' and not reason:
            from .capture_assets import robotwin_identity
            try:
                execution['capture_robot_assets'] = robotwin_identity(execution['source_path'])
            except (OSError, ValueError) as exc:
                reason = str(exc)
        recipe = {key: source[key] for key in ('task_id', 'benchmark_id', 'backend_id', 'robot_id') if key in source}
        recipe.update(id=source['id'].replace('.script.', '.capture.'),
                      capture_backend=backend, capture_schema='native-capture.v2',
                      control_mode={'maniskill': 'pd_ee_delta_pos',
                                    'robotwin': 'native_dense_joint_position_velocity'}[backend],
                      method='HUMAN_TELEOPERATION', controls=controls(backend), execution=execution,
                      upstream_recipe_id=source['id'], upstream_identity_sha256=source['identity_sha256'])
        if backend == 'robotwin':
            recipe['robotwin_task_config'] = 'clean'
        items.append(_admit(recipe, reason, evidence))
    recipe, reason = portable_recipe(config)
    items.append(_admit(recipe, reason, evidence))
    return {'items': items}
