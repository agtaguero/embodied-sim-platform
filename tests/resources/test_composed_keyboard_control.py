"""Real Panda manual control from a saved MuJoCo integration state."""
import base64
from copy import deepcopy
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import numpy as np
from PIL import Image
import pytest

from local_platform.composed_capture.worker import ComposedInitialState, MODULE
from local_platform.composed_tasks import worker
from local_platform.generation.capture_input import CaptureLimit
from local_platform.native.worker_identity import worker_code_identity

pytest_plugins = ['tests.resources.test_composed_task_worker']


def _payload(request):
    snapshot = worker.execute(request)['snapshot']
    composition = deepcopy(request['composition'])
    for node in composition['nodes']:
        if node['entrypoint']:
            node['entrypoint'] = str(Path(node['entrypoint']).relative_to(Path.cwd()))
    task = request['task']
    return {'mode': 'keyboard_control', 'snapshot': snapshot, 'task': task,
            'instance': {'kind': 'instance', 'resource_id': 'push', 'version_id': 'v_push',
                         'content_sha256': worker.digest(snapshot)},
            'scene': task['data']['scene'], 'composition': composition,
            'implementation_sha256': worker_code_identity(MODULE)}


def _packet(sequence, velocity, deadman=True):
    return {'protocol': 'local-capture-input.v1', 'sequence': sequence,
            'deadman': deadman, 'velocity_m_s': velocity}


def _pixels(frame):
    with Image.open(BytesIO(base64.b64decode(frame['frame_jpeg']))) as image:
        return np.asarray(image).copy()


def _check_native_control(spec_path):
    worker._configure_render_device()
    payload = json.loads(Path(spec_path).read_text())
    readonly = ComposedInitialState(dict(payload, mode='initial_state'), Path.cwd())
    baseline = readonly.view()
    try:
        with pytest.raises(ValueError, match='初态查看'):
            readonly.step(_packet(1, [.1, 0., 0.]))
    finally:
        readonly.close()
    session = ComposedInitialState(payload, Path.cwd())
    try:
        first = session.view()
        assert first['source'] == baseline['source']
        assert np.array_equal(_pixels(first), _pixels(baseline))
        assert first['state'] == baseline['state'] == payload['snapshot']['baseline_observation']
        assert first['steps'] == first['physics_steps'] == first['sequence'] == 0
        for seq in range(1, 61):
            down = session.step(_packet(seq, [0., 0., -.1]))
        assert down['state']['tcp_position_m'][2] < first['state']['tcp_position_m'][2] - .10
        assert down['robot_object_contact_steps'] == 0
        assert np.linalg.norm(np.subtract(down['state']['object_position_m'], first['state']['object_position_m'])) < .001
        for seq in range(61, 136):
            push = session.step(_packet(seq, [.1, 0., 0.]))
        assert push['robot_object_contact_steps'] > 20
        assert push['state']['contacts']['object_supported']
        assert push['state']['object_position_m'][0] > first['state']['object_position_m'][0] + .08
        assert push['steps'] == push['sequence'] == 135
        assert push['physics_steps'] == push['steps'] * push['control_substeps']
        assert push['state']['simulation_seconds'] - first['state']['simulation_seconds'] == pytest.approx(
            push['steps'] * push['control_dt_seconds'])
        assert push['source'] == first['source']
        assert not np.array_equal(_pixels(push), _pixels(first))
        # Fresh independent sampler render agrees with the cached browser frame.
        with Image.open(BytesIO(base64.b64decode(worker._render(session.runtime)))) as current:
            jpeg = BytesIO()
            current.convert('RGB').save(jpeg, format='JPEG', quality=85)
        assert base64.b64decode(push['frame_jpeg']) == jpeg.getvalue()
    finally:
        session.close()
    reopened = ComposedInitialState(payload, Path.cwd())
    try:
        assert reopened.view() == first
    finally:
        reopened.close()


@pytest.mark.native
@pytest.mark.egl
def test_saved_keyboard_push_uses_contact_and_reopens_at_original_rgb(native_request, tmp_path):
    spec = tmp_path / 'control.json'
    spec.write_text(json.dumps(_payload(native_request)))
    env = dict(os.environ, MUJOCO_GL='egl', PYOPENGL_PLATFORM='egl', OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1',
               PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    env.pop('MUJOCO_EGL_DEVICE_ID', None)
    subprocess.run([sys.executable, '-c', 'import sys; '
                    'from tests.resources.test_composed_keyboard_control import _check_native_control; '
                    '_check_native_control(sys.argv[1])', str(spec)], env=env, cwd=Path.cwd(), check=True, timeout=120)


def test_keyboard_sequences_limits_and_partial_failures(native_request, monkeypatch):
    import mujoco
    task = native_request['task']
    task['data']['max_steps'] = 2
    task['content_sha256'] = worker.digest(task['data'])
    renderer = Mock()
    renderer.render.return_value = np.zeros((2, 2, 3), np.uint8)
    monkeypatch.setattr(mujoco, 'Renderer', lambda *args, **kwargs: renderer)
    session = ComposedInitialState(_payload(native_request), Path.cwd())
    try:
        initial = session.view()
        for packet in (_packet(2, [.05, 0., 0.]), _packet(1, [.11, 0., 0.]), _packet(1, [float('nan'), 0., 0.]),
                       dict(_packet(1, [.05, 0., 0.]), protocol='local-capture-input.v2')):
            with pytest.raises(ValueError):
                session.step(packet)
            assert session.view() == initial
        for packet in (_packet(1, [.1, 0., 0.], False), _packet(2, [0., 0., 0.])):
            accepted = session.step(packet)
            assert accepted == dict(initial, sequence=packet['sequence'])
            assert session.step(packet) == accepted
        packet = _packet(3, [.05, 0., 0.])
        moved = session.step(packet)
        assert moved['steps'] == 1 and session.step(packet) == moved
        with pytest.raises(ValueError, match='连续'):
            session.step(_packet(3, [0., .05, 0.]))
        assert session.view() == moved
        limited = session.step(_packet(4, [-.05, 0., 0.]))
        with pytest.raises(CaptureLimit, match='step_budget'):
            session.step(_packet(5, [0., 0., .05]))
        assert session.view() == limited
    finally:
        session.close()
    # A render failure occurs after actual physics and is terminal on the pipe.
    failed = ComposedInitialState(_payload(native_request), Path.cwd())
    try:
        renderer.render.side_effect = ValueError('lost camera')
        before = failed.view()['state']['simulation_seconds']
        with pytest.raises(RuntimeError, match='after advancing physics'):
            failed.step(_packet(1, [.05, 0., 0.]))
        assert failed.runtime.data.time > before
    finally:
        failed.close()
