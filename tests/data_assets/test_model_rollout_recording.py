"""Verify saved legacy rollouts after retiring collection and recorder code."""
import json
from pathlib import Path
import numpy as np
import pytest
from local_platform.data_assets import rollout_dataset as dataset
from tests.data_assets.rollout_fixtures import legacy_rollout


@pytest.fixture
def saved(tmp_path):
    return legacy_rollout(tmp_path/'legacy')


@pytest.mark.parametrize('outcome,steps', [('task-failure', 3), ('success', 2)])
def test_legacy_outcomes_keep_terminal_observation_and_frozen_provenance(tmp_path, outcome, steps):
    root = legacy_rollout(tmp_path/'saved', outcome)
    report = dataset.validate_rollout(root, {'attempt_id': 'a'*32, 'split': 'TRAIN'})
    assert report['status'] == 'COMPLETE' and report['steps'] == steps and report['frames'] == steps+1
    assert report['outcome'] == ('SUCCESS' if outcome == 'success' else 'TASK_FAILURE')
    transitions = list(dataset.iter_transitions(root))
    assert len(transitions) == steps
    for index, value in enumerate(transitions):
        assert value['observation']['agentview_image'][128, 128, 0] == index
        assert value['next_observation']['robot0_eye_in_hand_image'][128, 128, 0] == index+2
        assert value['next_observation']['integration_state'][0] == index+1
    assert report['model_manifest_sha256'] == 'b'*64 and report['weights_sha256'] == 'c'*64


def test_frozen_identity_and_exact_file_inventory_are_verified(saved):
    request = {"output_dir": str(saved)}
    with pytest.raises(ValueError, match='expected identity'):
        dataset.validate_rollout(request['output_dir'], {'policy_seed': 123})
    frame = Path(request['output_dir'], 'rollout/frame-000001.npz')
    data = frame.read_bytes(); frame.write_bytes(data[:-1]+bytes([data[-1]^1]))
    with pytest.raises(ValueError, match='checksum'):
        dataset.validate_rollout(request['output_dir'])


@pytest.mark.parametrize('preview', [None, 2])
def test_cpu_checker_cli_roundtrip_and_error(saved, tmp_path, preview):
    request = {"output_dir": str(saved)}
    import os
    import subprocess
    import sys
    expected = tmp_path/'expected.json'; expected.write_text(json.dumps({'attempt_id': 'a'*32}))
    output = tmp_path/'check.json'
    process = subprocess.run([sys.executable, '-m', 'local_platform.data_assets.rollout_dataset',
        '--directory', request['output_dir'], '--expected', str(expected), '--output', str(output),
        *([] if preview is None else ['--preview-frame', str(preview)])],
        env=dict(os.environ, CUDA_VISIBLE_DEVICES='', OPENBLAS_NUM_THREADS='1'), timeout=15, capture_output=True)
    assert process.returncode == 0, process.stderr.decode()
    value = json.loads(output.read_text())['result']
    assert value['status'] == 'COMPLETE'
    if preview is not None:
        assert value['preview']['frame'] == preview and value['preview']['agentview_png_base64']
    else:
        assert 'preview' not in value


def test_valid_file_hashes_do_not_allow_relabelled_model_observations(saved):
    request = {"output_dir": str(saved)}
    root = Path(request['output_dir'])
    first, second = root/'rollout/frame-000000.npz', root/'rollout/frame-000001.npz'
    first.write_bytes(second.read_bytes())
    path = root/'rollout/manifest.json'; manifest = json.loads(path.read_bytes())
    manifest['files'] = [dataset.file_info(root, item['path'], item['format']) for item in manifest['files']]
    path.write_bytes(dataset.encoded(manifest))
    with pytest.raises(ValueError, match='model input'):
        dataset.validate_rollout(root)


@pytest.mark.parametrize('field,value', [('physics_steps', 500), ('simulation_time_seconds', 5.)])
def test_control_time_misalignment_is_rejected_even_with_updated_hashes(saved, field, value):
    request = {"output_dir": str(saved)}
    root = Path(request['output_dir'])
    path = root/'rollout/transitions.jsonl'
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    rows[0][field] = value
    path.write_bytes(b''.join(dataset.encoded(row)+b'\n' for row in rows))
    manifest_path = root/'rollout/manifest.json'
    manifest = json.loads(manifest_path.read_bytes())
    manifest['files'] = [dataset.file_info(root, item['path'], item['format']) for item in manifest['files']]
    manifest_path.write_bytes(dataset.encoded(manifest))
    with pytest.raises(ValueError, match='timing'):
        dataset.validate_rollout(root)


def test_preview_reverses_model_orientation_for_both_native_cameras(saved, monkeypatch):
    import base64
    import io
    from PIL import Image
    request = {"output_dir": str(saved)}
    for index in (0, 1, 3):
        value = dataset.preview_frame(request['output_dir'], index, {'attempt_id': 'a'*32})
        preview = value['preview']
        assert preview['frame'] == index and preview['display_orientation'] == 'native_top_left_rgb'
        assert preview['stored_orientation'] == 'model_input_rotated_180'
        arrays = dataset.read_frame(request['output_dir'], f'rollout/frame-{index:06d}.npz')
        for key, image_key in [('agentview_png_base64', 'agentview_image'), ('wrist_png_base64', 'robot0_eye_in_hand_image')]:
            png = base64.b64decode(preview[key])
            assert len(png) <= 256*1024
            pixels = np.asarray(Image.open(io.BytesIO(png)))
            np.testing.assert_array_equal(pixels, arrays[image_key][::-1, ::-1])
        assert len(dataset.encoded({'ok': True, 'result': value})) <= 1024**2


@pytest.mark.parametrize('index', [-1, 4])
def test_preview_cli_rejects_out_of_range_frames_with_bounded_error(saved, tmp_path, index):
    import os
    import subprocess
    import sys
    request = {"output_dir": str(saved)}
    expected = tmp_path/'expected.json'; expected.write_text(json.dumps({'attempt_id': 'a'*32}))
    output = tmp_path/'preview.json'
    result = subprocess.run([sys.executable, '-m', 'local_platform.data_assets.rollout_dataset',
        '--directory', request['output_dir'], '--expected', str(expected), '--output', str(output),
        '--preview-frame', str(index)], env=dict(os.environ, CUDA_VISIBLE_DEVICES='', OPENBLAS_NUM_THREADS='1'),
        timeout=15, capture_output=True)
    assert result.returncode == 1
    value = json.loads(output.read_bytes())
    assert value['ok'] is False and 'Preview frame' in value['error']
    assert len(output.read_bytes()) < 1024


def test_preview_requires_full_binding_and_all_frames_unchanged(saved):
    request = {"output_dir": str(saved)}
    with pytest.raises(ValueError, match='expected identity'):
        dataset.preview_frame(request['output_dir'], 0, {'model_id': 'different-model'})
    path = Path(request['output_dir'], 'rollout/frame-000003.npz')
    payload = path.read_bytes(); path.write_bytes(payload[:-1]+bytes([payload[-1]^1]))
    with pytest.raises(ValueError, match='checksum'):
        dataset.preview_frame(request['output_dir'], 0)
