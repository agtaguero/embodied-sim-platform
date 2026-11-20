"""Native success, transition accounting and replay of a saved human demonstration."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np
import pytest

from local_platform.composed_capture.recording import push_predicate
from local_platform.composed_capture.keyboard import KeyboardController
from local_platform.composed_capture.publication import seal_candidate
from local_platform.composed_capture.worker import ComposedInitialState, MODULE
from local_platform.composed_tasks import worker
from local_platform.data_assets.dataset import read_episode, read_manifest, source_fingerprint, write_episode
from local_platform.generation.capture_input import CaptureLimit
from local_platform.native.worker_identity import worker_sources
from tests.resources.test_composed_keyboard_control import _packet, _payload

pytest_plugins = ['tests.resources.test_composed_task_worker']


def test_capture_worker_identity_covers_recording_and_sealing_without_changing_sampler():
    capture = set(worker_sources(MODULE))
    recording = {'local_platform/composed_capture/' + f for f in ('keyboard.py', 'worker.py', 'recording.py', 'publication.py')}
    dataset = {'local_platform/data_assets/' + f for f in ('dataset.py', 'export_summary.py', 'lerobot_schema.py')}
    assert recording | dataset | {'local_platform/generation/native.py', 'local_platform/generation/capture_input.py',
                                  'local_platform/native/allocated_resources.py'} <= capture
    assert not recording & set(worker_sources(worker.WORKER_MODULE))


def test_push_predicate_agrees_with_saved_native_trial(native_request):
    snapshot = worker.execute(native_request)['snapshot']
    trial = worker.execute(dict(native_request, operation='trial', snapshot=snapshot))
    baseline = snapshot['baseline_observation']
    success = native_request['task']['data']['success']['parameters']
    contacts = trial['predicate']['robot_contact_control_steps']
    consecutive = 0
    for step in trial['trajectory'][-5:]:
        predicate = push_predicate(baseline, step['observation'], success, contacts, consecutive,
                                   settling=step['command']['phase'] == 'settle')
        consecutive = predicate['consecutive_success_steps']
    assert predicate == trial['predicate']
    final = trial['final_observation']
    for key, changed, count in [
        ('near_goal', {'object_position_m': baseline['object_position_m']}, contacts),
        ('displaced_toward_goal', {'object_position_m': baseline['object_position_m']}, contacts),
        ('height_preserved', {'object_position_m': [*final['object_position_m'][:2], 1.]}, contacts),
        ('low_velocity', {'object_linear_velocity_m_s': [1., 0., 0.]}, contacts),
        ('physically_supported', {'contacts': dict(final['contacts'], object_supported=False)}, contacts),
        ('robot_contact_observed', {}, 0),
    ]:
        result = push_predicate(baseline, dict(final, **changed), success, count, 4, settling=True)
        assert not result['checks'][key] and result['consecutive_success_steps'] == 0
    assert push_predicate(baseline, final, success, contacts, 4)['consecutive_success_steps'] == 0


def test_unmet_task_and_budgets_leave_no_candidate(native_request, tmp_path, monkeypatch):
    import mujoco
    renderer = Mock()
    renderer.render.return_value = np.zeros((240, 320, 3), np.uint8)
    renderer.render.return_value[:120] = 255
    monkeypatch.setattr(mujoco, 'Renderer', lambda *args, **kwargs: renderer)
    for reason in ('empty_trajectory', 'native_task_failure', 'step_budget', 'byte_budget'):
        request = deepcopy(native_request)
        if reason == 'step_budget':
            request['task']['data']['max_steps'] = 5
            request['task']['content_sha256'] = worker.digest(request['task']['data'])
        payload = dict(_payload(request), capture_id='cap-test')
        if reason == 'byte_budget':
            payload['max_bytes'] = 1024**2
        session = ComposedInitialState(payload, Path.cwd())
        try:
            initial = session.view()
            if reason != 'empty_trajectory':
                session.step(_packet(1, [.02, 0., 0.]))
            if reason == 'byte_budget':
                for seq in (2, 3):
                    session.step(_packet(seq, [.02, 0., 0.]))
                before = session.view()
                with pytest.raises(CaptureLimit, match='byte_budget'):
                    session.step(_packet(4, [.02, 0., 0.]))
                assert before == session.view()
            result = session.finish(tmp_path)
            assert result['episode_path'] is None and not (tmp_path / 'episodes').exists()
            quality = result['quality']
            assert not quality['accepted'] and not quality['native_success'] and quality['reason'] == reason
            assert quality['settle_steps'] == (25 if reason == 'native_task_failure' else 0)
            assert result['physics_steps'] == quality['steps'] * result['control_substeps']
            if reason == 'empty_trajectory':
                assert result['state'] == initial['state']
        finally:
            session.close()


def _record_push(payload, output):
    session = ComposedInitialState(payload, Path.cwd())
    first = session.view()
    try:
        # Human input approaches behind the cube, pushes to the fixed goal, then releases.
        for seq in range(1, 61):
            session.step(_packet(seq, [0., 0., -.1]))
        for seq in range(61, 200):
            move = _packet(seq, [.1, 0., 0.])
            moved = session.step(move)
            assert session.step(move) == moved
            if moved['state']['object_position_m'][0] >= first['state']['goal_position_m'][0] - .008:
                break
        released = session.step(_packet(seq + 1, [0., 0., 0.], False))
        assert released['steps'] == moved['steps'] and released['predicate']['consecutive_success_steps'] == 0
        result = session.finish(output)
        quality = result['quality']
        assert quality['accepted'] and quality['native_success'] and quality['rgb_valid']
        assert quality['keyboard_steps'] == moved['steps'] and 5 <= quality['settle_steps'] <= 25
        assert quality['predicate']['consecutive_success_steps'] == 5
        assert all(quality['predicate']['checks'].values())
        assert result['steps'] == quality['steps'] == quality['keyboard_steps'] + quality['settle_steps']
        assert result['physics_steps'] == result['steps'] * result['control_substeps']
        return first, result, seq
    finally:
        session.close()


def _native_demo(spec, output):
    worker._configure_render_device()
    payload = json.loads(Path(spec).read_text())
    live_hashes = []
    camera_image = KeyboardController.image

    def observe_camera(controller):
        rgb = camera_image(controller)
        live_hashes.append(hashlib.sha256(rgb.tobytes()).hexdigest())
        return rgb

    # Observe raw camera bytes before the recorder receives the reset, input
    # and settle frames. Storage must preserve every channel value exactly.
    with patch.object(KeyboardController, 'image', observe_camera):
        first, result, seq = _record_push(payload, output)
    quality = result['quality']
    meta, arrays = read_episode(output, result['episode_path'], max_bytes=payload['max_bytes'])
    assert meta['T'] == quality['steps'] and meta['quality'] == quality
    assert result['recording_sha256'] == source_fingerprint(meta, arrays)
    assert meta['provenance']['initial_snapshot'] == payload['snapshot'] and meta['provenance']['source'] == first['source']
    assert meta['source_family_id'] == 'source-' + first['source']['instance']['content_sha256']
    np.testing.assert_array_equal(arrays['command__phase'], [0] * quality['keyboard_steps'] + [1] * quality['settle_steps'])
    np.testing.assert_array_equal(arrays['command__device_sequence'], list(range(1, seq + 1)) + [0] * quality['settle_steps'])
    np.testing.assert_array_equal(arrays['command__device_deadman'], arrays['command__phase'] == 0)
    assert not arrays['command__device_velocity_world_m_s'][quality['keyboard_steps']:].any()
    assert not arrays['rewards'][:-1].any() and arrays['rewards'][-1] == 1
    assert not arrays['truncated'].any() and arrays['terminated'][-1]
    absolute = arrays['state__simulation_seconds']
    np.testing.assert_array_equal(arrays['sim_time_ns'], np.rint((absolute - absolute[0]) * 1e9).astype(np.int64))
    stored_rgb = arrays['obs__rgb_overview']
    assert len(live_hashes) == quality['keyboard_steps'] + quality['settle_steps'] + 1
    assert live_hashes[0] == first['source']['rgb_sha256']
    assert [hashlib.sha256(frame.tobytes()).hexdigest() for frame in stored_rgb] == live_hashes
    assert np.count_nonzero(arrays['command__robot_object_contact']) == quality['robot_object_contact_steps']
    _validate_real_and_modified_candidates(output, payload, meta, arrays, result)

    # Replay the recorded native servo targets in a fresh model restored to the
    # saved integration state. No Cartesian controller or task expert is run.
    replay = ComposedInitialState(payload, Path.cwd())
    try:
        runtime = replay.runtime
        # Independent GPU renders can round a channel one 8-bit level differently.
        # State, controls and contacts are compared exactly throughout the replay.
        np.testing.assert_allclose(np.asarray(replay.controller.image()), stored_rgb[0], rtol=0, atol=1)
        for i, targets in enumerate(arrays['command__joint_position_targets']):
            runtime._command(targets)
            np.testing.assert_array_equal(runtime.data.ctrl, arrays['command__actuator_controls'][i])
            contact = False
            for _ in range(runtime.p['control_substeps']):
                runtime._step(1)
                contact |= runtime.contacts()['robot_object']
            assert contact == arrays['command__robot_object_contact'][i]
            state = runtime.observation()
            for key, value in state.items():
                if key == 'contacts':
                    for name, flag in value.items():
                        assert flag == arrays['state__contacts_' + name][i + 1]
                else:
                    np.testing.assert_array_equal(value, arrays['state__' + key][i + 1])
            np.testing.assert_allclose(np.asarray(replay.controller.image()), stored_rgb[i + 1], rtol=0, atol=1)
        assert runtime.observation() == result['state']
    finally:
        replay.close()


def _validate_real_and_modified_candidates(output, payload, meta, arrays, result):
    path, source, quality, live = (result[k] for k in ('episode_path', 'source', 'quality', 'recording_sha256'))
    receipt = seal_candidate(output, path, payload, source, quality, live)
    manifest = read_manifest(Path(output) / 'sealed' / ('dataset-' + payload['capture_id']))
    assert receipt['manifest_sha256'] == manifest['sha256'] and manifest['recording_sha256'] == live

    def rejected(updates, evidence, expected, *, forge_live=False):
        # Regenerate both NPZ and its checksummed JSON index. These copies all
        # pass the ordinary dataset reader. The capture gate must still reject them.
        altered = {**arrays, **updates}
        with TemporaryDirectory(dir=output) as directory:
            index = write_episode(directory, 'capture-episode', altered, dict(meta, quality=evidence))
            read_episode(directory, index)
            checksum = source_fingerprint(meta, altered) if forge_live else live
            with pytest.raises(ValueError, match=expected):
                seal_candidate(directory, index, payload, source, evidence, checksum)
            assert not (Path(directory) / 'sealed').exists()

    for field in ('command__device_velocity_world_m_s', 'state__tcp_position_m'):
        changed = arrays[field].copy()
        changed[30, 0] += .001
        rejected({field: changed}, quality, 'differ from the live trajectory')
    terminal = arrays['state__object_position_m'].copy()
    terminal[-1] = terminal[0]
    rejected({'state__object_position_m': terminal}, quality, 'lacks a native success', forge_live=True)
    changed_quality = deepcopy(quality)
    changed_quality['predicate']['final_distance_m'] += .02
    rejected({}, changed_quality, 'differs from measured trajectory')
    targets = arrays['command__joint_position_targets'].copy()
    targets[-1, 0] += .001
    rejected({'command__joint_position_targets': targets}, quality, 'differ from the native actuator', forge_live=True)
    controls = arrays['command__actuator_controls'].copy()
    controls[-1, meta['profile']['arm_actuator_ids'][0]] += .001
    rejected({'command__joint_position_targets': targets, 'command__actuator_controls': controls}, quality,
             'must hold the final keyboard', forge_live=True)


@pytest.mark.native
@pytest.mark.egl
def test_native_episode_replays_every_recorded_state_contact_and_rgb(native_request, tmp_path):
    spec = tmp_path / 'spec.json'
    spec.write_text(json.dumps(dict(_payload(native_request), capture_id='cap-test', max_bytes=160 * 1024**2)))
    env = dict(os.environ, MUJOCO_GL='egl', PYOPENGL_PLATFORM='egl', OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1',
               PYTHONDONTWRITEBYTECODE='1', PYTHONPATH=str(Path(__file__).resolve().parents[2]))
    env.pop('MUJOCO_EGL_DEVICE_ID', None)
    subprocess.run([sys.executable, '-c', 'import sys; '
                    'from tests.resources.test_composed_demonstrations import _native_demo; _native_demo(*sys.argv[1:])',
                    str(spec), str(tmp_path)], env=env, cwd=Path.cwd(), check=True, timeout=150)
