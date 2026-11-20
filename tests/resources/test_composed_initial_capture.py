"""Read-only session and exact initial-state regression tests."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image, JpegImagePlugin
import pytest

from local_platform.composed_capture.service import ComposedCaptureService, WORKER, mount_initial_state_api
from local_platform.composed_capture.worker import ComposedInitialState
from local_platform.composed_tasks import worker
from local_platform.generation import composed_capture_cluster
from local_platform.generation.capture import mount_capture_api
from local_platform.native.worker_identity import worker_code_identity
from local_platform.resources.service import reference
from tests.resources.test_composed_tasks_api import application, make_scene, make_task, sample


pytest_plugins = ["tests.resources.test_composed_task_worker"]

def test_composed_restore_does_not_step_or_generate_a_new_scene(native_request, monkeypatch):
    # Native math and exact baseline, independent of GPU rendering qualification.
    initial = worker.execute(native_request)
    package = Path.cwd()
    nodes = deepcopy(native_request['composition']['nodes'])
    for node in nodes:
        if node['entrypoint']:
            node['entrypoint'] = str(Path(node['entrypoint']).relative_to(package))
    task = native_request['task']
    payload = {'composition': dict(native_request['composition'], nodes=nodes), 'scene': task['data']['scene'],
               'task': task, 'snapshot': initial['snapshot'], 'instance': {'kind': 'instance'},
               'implementation_sha256': worker_code_identity(WORKER)}
    png = BytesIO()
    Image.new('RGB', (2, 2), 'blue').save(png, 'PNG')
    monkeypatch.setattr(worker, '_render', lambda runtime: base64.b64encode(png.getvalue()))
    monkeypatch.setattr(worker.NativePushRuntime, '_step', lambda *args: pytest.fail('restoration advanced physics'))
    monkeypatch.setattr(worker.NativePushRuntime, 'initialize', lambda *args: pytest.fail('fresh initialization'))
    first = ComposedInitialState(payload, package)
    second = ComposedInitialState(payload, package)
    assert first.view() == second.view()
    assert first.view()['state'] == initial['snapshot']['baseline_observation']
    assert first.view()['physics_steps'] == first.view()['steps'] == 0
    assert first.view()['source']['model_identity_sha256'] == initial['model_identity_sha256']
    with pytest.raises(ValueError, match='model_identity_sha256'):
        ComposedInitialState({**payload, 'snapshot': dict(payload['snapshot'], model_identity_sha256='0'*64)}, package)
    first.close()
    second.close()


def _render_saved_instance(spec_path, frame_path):
    """Child entry for an independent EGL context on each reopen."""
    worker._configure_render_device()
    session = ComposedInitialState(json.loads(Path(spec_path).read_bytes()), Path.cwd())
    try:
        Path(frame_path).write_text(json.dumps(session.view()))
    finally:
        session.close()


@pytest.mark.native
@pytest.mark.egl
def test_saved_instance_rgb_matches_native_trial_before_for_two_layouts(native_request, tmp_path):
    package = Path.cwd()
    scene = native_request['composition']['scene']
    scene['randomization'] = [{'node_id': 'cube', 'parameter': 'position.y', 'minimum': -.04, 'maximum': .04}]
    task = native_request['task']
    task['data']['scene']['content_sha256'] = worker.digest(scene)
    task['content_sha256'] = worker.digest(task['data'])
    env = dict(os.environ, MUJOCO_GL='egl', PYOPENGL_PLATFORM='egl',
               SIM_PLATFORM_ASSET_PARENT_PID=str(os.getpid()), SIM_PLATFORM_CPU_SLOTS='1',
               SIM_PLATFORM_CPU_THREADS='1', OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1',
               PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    env.pop('MUJOCO_EGL_DEVICE_ID', None)  # Both independent paths select the same software EGL device.
    baselines, expected_rgb = {}, {}
    for layout, seed in [('A', 1), ('B', 2)]:
        request = deepcopy(native_request)
        request['composition']['seed'] = seed
        snapshot = worker.execute(request)['snapshot']
        baselines[layout] = snapshot['baseline_observation']
        trial = dict(request, operation='trial', snapshot=snapshot, render=True, max_steps=1)
        trial_path, result_path = tmp_path / f'trial-{layout}.json', tmp_path / f'result-{layout}.json'
        trial_path.write_text(json.dumps(trial))
        subprocess.run([sys.executable, '-m', 'local_platform.composed_tasks.worker', str(trial_path), str(result_path)],
                       env=env, cwd=package, timeout=65, check=True)
        result = json.loads(result_path.read_bytes())
        with Image.open(BytesIO(base64.b64decode(result['renders']['before_png_base64']))) as image:
            expected_rgb[layout] = image.convert('RGB')
        composition = request['composition']
        for node in composition['nodes']:
            if node['entrypoint']:
                node['entrypoint'] = str(Path(node['entrypoint']).relative_to(package))
        payload = {'composition': composition, 'task': task, 'scene': task['data']['scene'],
                   'instance': {'kind': 'instance', 'resource_id': layout, 'version_id': 'v_' + layout,
                                'content_sha256': worker.digest(snapshot)},
                   'snapshot': snapshot, 'implementation_sha256': worker_code_identity(WORKER)}
        (tmp_path / f'saved-{layout}.json').write_text(json.dumps(payload))

    assert baselines['A']['object_position_m'] != baselines['B']['object_position_m']
    assert expected_rgb['A'].tobytes() != expected_rgb['B'].tobytes()
    browser_pixels = []
    for index, layout in enumerate(['A', 'B', 'A']):
        result_path = tmp_path / f'frame-{index}.json'
        subprocess.run([sys.executable, '-c',
                        'import sys; from tests.resources.test_composed_initial_capture import _render_saved_instance; '
                        '_render_saved_instance(*sys.argv[1:])', str(tmp_path / f'saved-{layout}.json'), str(result_path)],
                       cwd=package, env=env, timeout=65, check=True)
        view = json.loads(result_path.read_bytes())
        assert view['steps'] == view['physics_steps'] == view['sequence'] == 0
        assert view['state'] == baselines[layout]
        rgb = expected_rgb[layout]
        assert view['source']['rgb_sha256'] == hashlib.sha256(rgb.tobytes()).hexdigest()
        with Image.open(BytesIO(base64.b64decode(view['frame_jpeg']))) as browser_frame:
            # Re-encode the independent PNG using the actual transport quantization
            # and subsampling; compare decoded pixels without confusing JPEG loss with scene drift.
            encoded = BytesIO()
            rgb.save(encoded, format='JPEG', qtables=browser_frame.quantization,
                     subsampling=JpegImagePlugin.get_sampling(browser_frame))
            with Image.open(encoded) as reference_frame:
                assert browser_frame.tobytes() == reference_frame.tobytes()
            browser_pixels.append(browser_frame.tobytes())
    assert browser_pixels[0] == browser_pixels[2] and browser_pixels[0] != browser_pixels[1]


@pytest.mark.parametrize('mode', ['initial_state', 'keyboard_control'])
def test_view_lifecycle_exact_source_and_release(tmp_path, monkeypatch, mode):
    # Mock only the Pod's native view; keep real resource versioning/staging and HTTP fencing.
    with application(tmp_path) as (resources_api, resources, files, tasks):
        scene, _ = make_scene(resources_api, native_robot=True)
        task = make_task(resources_api, scene)
        instance = sample(resources_api, task)['instance']
        manager = SimpleNamespace(directory=tmp_path, compute_lock=tasks.capacity, cluster_execution=object())
        service = ComposedCaptureService(manager, None, composed_tasks=tasks)
        releases = []

        def begin(cluster, capture_id, payload, package):
            source = payload['snapshot']
            frame = {'ok': True, 'frame_jpeg': 'transport-fixture', 'steps': 0, 'physics_steps': 0,
                     'sequence': 0, 'mode': payload['mode'], 'state': source['baseline_observation'],
                     'source': {'instance': payload['instance'], 'scene': payload['scene'],
                                'task': reference(task), 'snapshot_sha256': source['sha256'],
                                'state_sha256': worker.digest(source['baseline_observation']),
                                'runtime_identity_sha256': source['runtime_identity_sha256'],
                                'model_identity_sha256': source['model_identity_sha256']}}
            path = payload['composition']['nodes'][0]['entrypoint']
            assert not path.startswith('/') and (package / path).is_file()
            def command(operation, packet):
                if operation == 'step':
                    assert payload['mode'] == 'keyboard_control' and packet['protocol'] == 'local-capture-input.v1'
                    frame.update(sequence=packet['sequence'], steps=1, physics_steps=10)
                return frame
            transport = SimpleNamespace(ready=lambda timeout: frame, command=command, poll=lambda: None)
            lease = SimpleNamespace(id=capture_id, assert_current=lambda: None,
                                    release=releases.append, cpu_slots=1, gpu_uuid=None)
            return transport, lease

        monkeypatch.setattr(composed_capture_cluster, 'begin', begin)
        app = FastAPI()
        mount_initial_state_api(app, service)
        mount_capture_api(app, service)
        with TestClient(app) as client:
            request = {'instance': reference(instance)}
            if mode == 'keyboard_control':
                request['mode'] = mode
            first = client.post('/api/capture-sessions/composed-initial-state', json=request)
            assert first.status_code == 201, first.text
            session = first.json()
            assert session['mode'] == mode and session['steps'] == session['physics_steps'] == 0
            assert session['source']['scene'] == reference(scene)
            assert session['state'] == instance['data']['static_configuration']['native_snapshot']['baseline_observation']
            path = '/api/capture-sessions/' + session['id']
            headers = {'X-Capture-Token': session['token']}
            assert client.get(path).status_code == 403
            assert client.post(path + '/heartbeat', headers=headers).json()['steps'] == 0
            packet = {'sequence': 1, 'deadman': True, 'velocity_m_s': [0.01, 0, 0]}
            if mode == 'keyboard_control':
                assert client.post(path + '/input', json=packet).status_code == 403
                bad = dict(packet, protocol='local-capture-input.v2', arm='single', frame='world',
                           angular_velocity_rad_s=[0, 0, 0], gripper=1)
                assert client.post(path + '/input', json=bad, headers=headers).status_code == 422
                moved = client.post(path + '/input', json=packet, headers=headers)
                assert moved.status_code == 200 and moved.json()['sequence'] == 1
                assert client.post(path + '/heartbeat', headers=headers).json()['physics_steps'] == 10
            else:
                assert client.post(path + '/input', json=packet, headers=headers).status_code == 409
                assert client.post(path + '/finish', headers=headers).status_code == 409
            assert resources.repository.external_incoming([instance['version_id']])
            assert client.post(path + '/cancel', headers=headers).json()['status'] == 'cancelled'
            assert releases == ['cancelled']
            assert not resources.repository.external_incoming([instance['version_id']])
            assert not (service.root / session['id'] / 'output').exists()
            again = client.post('/api/capture-sessions/composed-initial-state', json=request).json()
            assert again['source'] == session['source'] and again['state'] == session['state']
            assert again['steps'] == again['physics_steps'] == again['sequence'] == 0
        service.close()
