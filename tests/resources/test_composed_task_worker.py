"""Native full-file execution, addressing, snapshot and bounded contract checks."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from local_platform.composed_tasks import contract, worker
from local_platform.native.worker_identity import worker_code_identity
from local_platform.resources.models import AssetData, SceneData
from local_platform.scene_composition.worker import _ref

ROOT = Path(__file__).resolve().parents[2]
PANDA = Path(os.environ.get('SIM_PLATFORM_TEST_PANDA_ASSETS',
    str(ROOT / '.runtimes/assets/mujoco-menagerie-b0655057a9df/franka_emika_panda')))


def asset(name, kind='object', props=None, path=None):
    data = {'asset_type': kind, 'format': 'mjcf' if path else 'primitive', 'declared_properties': props or {}}
    if path:
        data.update(entrypoint='panda.xml', files=[{'path': p.relative_to(PANDA).as_posix(),
            'size_bytes': p.stat().st_size, 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
            for p in sorted(PANDA.rglob('*')) if p.is_file()])
    data = AssetData.model_validate(data).model_dump(mode='json')
    return {'kind': 'asset', 'resource_id': name, 'version_id': 'v_'+name,
            'content_sha256': worker.digest(data), 'data': data}


@pytest.fixture
def native_request(monkeypatch):
    pytest.importorskip('mujoco')
    pytest.importorskip('numpy')
    if not (PANDA/'panda.xml').is_file():
        pytest.skip('Read-only local complete Menagerie Panda source is unavailable')
    monkeypatch.chdir(PANDA)
    items = [('robot', asset('robot', 'robot', path=PANDA/'panda.xml'), PANDA/'panda.xml', [0., 0., 0.]),
        ('cube', asset('cube', props={'shape': 'box', 'half_size_m': [.025]*3}), None, [.4, 0., .026]),
        ('goal', asset('goal', props={'shape': 'goal_marker', 'radius_m': .035}), None, [.56, 0., .025]),
        ('floor', asset('floor', 'environment', {'shape': 'plane'}), None, [0., 0., 0.])]
    scene = SceneData.model_validate({'objects': [{'node_id': name, 'asset': _ref(record), 'position': position,
        'parameters': {'mass_kg': .08} if name == 'cube' else {}} for name, record, _, position in items],
        'physics': {'engine': 'mujoco', 'gravity_m_s2': [0., 0., -9.81],
                    'timestep_seconds': .002, 'friction': .55}}).model_dump(mode='json')
    scene_ref = {'kind': 'scene', 'resource_id': 'scene', 'version_id': 'v_scene', 'content_sha256': worker.digest(scene)}
    data = contract.default_task_data(scene_ref, 'robot', 'cube', 'goal')
    task = {'kind': 'task', 'resource_id': 'task', 'version_id': 'v_task',
            'content_sha256': worker.digest(data), 'name': 'native push', 'data': data}
    return {'operation': 'sample', 'task': task, 'implementation_sha256': worker_code_identity(worker.WORKER_MODULE),
        'composition': {'scene': scene,
        'nodes': [{'node_id': name, 'asset': record, 'adaptation': None, 'entrypoint': str(path) if path else None}
                  for name, record, path, _ in items], 'seed': 2**63-1, 'steps': 1}}


def sampled_trial(request, **options):
    initial = worker.execute(request)
    trial = {**request, 'operation': 'trial', 'snapshot': initial['snapshot'], **options}
    return initial, trial


def test_full_panda_contact_success_and_exact_saved_trajectory(native_request):
    initial, request = sampled_trial(native_request)
    first, second = worker.execute(request), worker.execute(request)
    assert initial['snapshot']['seed'] == 2**63-1
    assert initial['snapshot']['state_count'] == len(initial['snapshot']['values'])
    assert initial['snapshot']['state_count'] > 16+15  # Includes more than qpos/qvel.
    assert initial['snapshot']['task_identity_sha256'] == worker.digest(native_request['task'])
    assert initial['composition']['nodes']['robot']['source_files'] == native_request['composition']['nodes'][0]['asset']['data']['files']
    assert len(initial['composition']['nodes']['robot']['source_files']) == 80
    assert initial['composition']['task_native_option_overrides']['integrator']['task'] == 'implicitfast'
    assert initial['composition']['source_composed_model_identity_sha256'] != initial['model_identity_sha256']
    assert first['success'] and first['execution_status'] == 'completed'
    assert first['predicate']['displacement_toward_goal_m'] > .1
    assert first['predicate']['final_distance_m'] < .015
    assert first['predicate']['robot_contact_control_steps'] > 20
    assert all(first['predicate']['checks'].values())
    assert first['trajectory'] == second['trajectory']
    assert first['observation'] == initial['observation']
    assert first['snapshot'] == initial['snapshot']
    measured = first['trajectory'][100]['observation']['joint_positions']
    command = first['trajectory'][100]['command']['joint_position_targets']
    assert measured != command
    assert len(worker.inspection._encode(first)) < worker.MAX_RESULT_BYTES
    short = worker.execute({**request, 'max_steps': 3})
    assert short['execution_status'] == 'completed' and short['success'] is False
    assert short['termination'] == 'time_limit' and short['control_steps'] == 3


def test_name_address_mapping_survives_object_before_robot_and_joint_order(native_request):
    composition = native_request['composition']
    composition['scene']['objects'] = composition['scene']['objects'][1:]+composition['scene']['objects'][:1]
    composition['nodes'] = list(reversed(composition['nodes']))
    p = native_request['task']['data']['initialization']['parameters']
    for name in ('joint_names', 'actuator_names', 'initial_joint_positions'):
        p[name] = list(reversed(p[name]))
    initial, request = sampled_trial(native_request)
    arm = initial['bindings']['arm']
    assert arm[0]['joint_name'] == 'joint7' and arm[0]['qpos_address'] == 13
    assert arm[-1]['qpos_address'] == 7 and arm[-1]['dof_address'] == 6
    result = worker.execute(request)
    assert result['success'] and result['predicate']['final_distance_m'] < .02


@pytest.mark.parametrize('field', ['values', 'count', 'model', 'runtime', 'task', 'seed', 'baseline', 'nan', 'truncated'])
def test_snapshot_tamper_or_wrong_identity_rejected(native_request, field):
    _, request = sampled_trial(native_request)
    s = request['snapshot']
    if field == 'values': s['values'][1] += .001
    elif field == 'count': s['state_count'] -= 1
    elif field in {'model', 'runtime', 'task'}: s[field+'_identity_sha256'] = '0'*64
    elif field == 'seed': s['seed'] -= 1
    elif field == 'baseline':
        s['baseline_observation']['object_position_m'][0] += .1
        s['sha256'] = worker.digest({k: v for k, v in s.items() if k != 'sha256'})
    elif field == 'nan': s['values'][0] = float('nan')
    else: s['values'].pop()
    with pytest.raises(ValueError): worker.execute(request)


@pytest.mark.parametrize('mutation', ['mode', 'unknown', 'wide_success', 'servo', 'tcp', 'actuator_range', 'already_goal', 'goal_height', 'free_root', 'static_object', 'primitive', 'huge_seed', 'bool_seed', 'budget'])
def test_unsupported_fields_bindings_and_trivial_task_rejected(native_request, mutation):
    p = native_request['task']['data']['initialization']['parameters']
    if mutation == 'mode': native_request['task']['data']['control_mode'] = 'torque'
    elif mutation == 'unknown': p['pretend_success'] = True
    elif mutation == 'wide_success': native_request['task']['data']['success']['parameters']['tolerance_m'] = .3
    elif mutation == 'servo': p['actuator_names'][0], p['actuator_names'][1] = p['actuator_names'][1], p['actuator_names'][0]
    elif mutation == 'tcp': p['tcp_body_name'] = 'missing'
    elif mutation == 'actuator_range': p['auxiliary_controls']['actuator8'] = 256.
    elif mutation == 'already_goal': native_request['composition']['scene']['objects'][2]['position'] = [.4, 0., .025]
    elif mutation == 'goal_height': native_request['composition']['scene']['objects'][2]['position'][2] = .2
    elif mutation == 'free_root': p['object_body_name'] = 'missing_free_root'
    elif mutation == 'static_object':
        native_request['composition']['scene']['objects'][1]['parameters'] = {}
        native_request['composition']['nodes'][1]['asset']['data']['declared_properties']['dynamic'] = False
    elif mutation == 'primitive': native_request['composition']['nodes'][0]['entrypoint'] = None
    elif mutation == 'huge_seed': native_request['composition']['seed'] = 2**63
    elif mutation == 'bool_seed': native_request['composition']['seed'] = True
    else: native_request['task']['data']['max_steps'] = 601
    with pytest.raises(ValueError): worker.execute(native_request)


@pytest.mark.egl
@pytest.mark.native
def test_full_native_cli_containment_and_render(native_request, tmp_path):
    request_path, result_path = tmp_path/'request.json', tmp_path/'sample.json'
    request_path.write_text(json.dumps(native_request))
    env = {**os.environ, 'PYTHONPATH': str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1',
           'SIM_PLATFORM_ASSET_PARENT_PID': str(os.getpid()),
           'SIM_PLATFORM_CPU_SLOTS': '1', 'SIM_PLATFORM_CPU_THREADS': '1'}
    command = [sys.executable, '-m', 'local_platform.composed_tasks.worker', str(request_path)]
    sample = subprocess.run([*command, str(result_path)], cwd=PANDA, env=env, capture_output=True, text=True, timeout=65)
    assert sample.returncode == 0, sample.stderr
    initial = json.loads(result_path.read_text())
    trial = {**native_request, 'operation': 'trial', 'snapshot': initial['snapshot'], 'render': True}
    request_path.write_text(json.dumps(trial))
    completed = subprocess.run([*command, str(result_path)], cwd=PANDA, env=env, capture_output=True, text=True, timeout=65)
    assert completed.returncode == 0, completed.stderr
    result = json.loads(result_path.read_text())
    assert result['success'] is True and result['execution_status'] == 'completed'
    assert result['control_steps'] > 200
    assert result['rendering']['backend'] == 'egl'
    assert result['rendering']['device_selection'] in {'EGL_MESA_device_software', 'explicit_environment'}
    import base64
    for value in result['renders'].values():
        assert base64.b64decode(value).startswith(b'\x89PNG\r\n\x1a\n')
    assert result_path.stat().st_size < worker.MAX_RESULT_BYTES
    assert not list(tmp_path.glob('*.tmp'))


def test_reader_rejects_duplicate_and_nonfinite_json(tmp_path):
    path = tmp_path/'request.json'
    for raw in ('{"seed":1,"seed":2}', '{"seed":NaN}'):
        path.write_text(raw)
        with pytest.raises(ValueError): worker._read_request(path)


@pytest.mark.parametrize('software_index', [0, 1, 4])
def test_render_device_selects_software_by_exact_extension(monkeypatch, software_index):
    monkeypatch.setenv('MUJOCO_GL', 'egl')
    # Register an undo even when the variable was originally absent: the selector
    # writes os.environ directly, and mocked device indices must not escape this test.
    monkeypatch.setenv('MUJOCO_EGL_DEVICE_ID', '')
    monkeypatch.delenv('MUJOCO_EGL_DEVICE_ID', raising=False)
    extensions = ['EGL_MESA_device_software_suffix EGL_EXT_device_drm'] * software_index
    extensions.append('EGL_EXT_device_drm_render_node EGL_MESA_device_software')
    monkeypatch.setattr(worker, '_egl_device_extensions', lambda: extensions)
    selection = worker._configure_render_device()
    assert os.environ['MUJOCO_EGL_DEVICE_ID'] == str(software_index)
    assert selection['device_id'] == str(software_index)
    assert selection['device_selection'] == 'EGL_MESA_device_software'


def test_render_device_preserves_explicit_override_without_enumeration(monkeypatch):
    monkeypatch.setenv('MUJOCO_GL', 'egl')
    monkeypatch.setenv('MUJOCO_EGL_DEVICE_ID', '7')
    def unexpected():
        raise AssertionError('Explicit devices must not enumerate or probe other devices')
    monkeypatch.setattr(worker, '_egl_device_extensions', unexpected)
    assert worker._configure_render_device()['device_selection'] == 'explicit_environment'
    assert os.environ['MUJOCO_EGL_DEVICE_ID'] == '7'


@pytest.mark.parametrize('extensions', [[], ['EGL_EXT_device_drm', 'EGL_MESA_device_software_suffix']])
def test_render_device_rejects_missing_software_device(monkeypatch, extensions):
    monkeypatch.setenv('MUJOCO_GL', 'egl')
    monkeypatch.delenv('MUJOCO_EGL_DEVICE_ID', raising=False)
    monkeypatch.setattr(worker, '_egl_device_extensions', lambda: extensions)
    with pytest.raises(RuntimeError, match='No EGL_MESA_device_software device'):
        worker._configure_render_device()
    assert 'MUJOCO_EGL_DEVICE_ID' not in os.environ
