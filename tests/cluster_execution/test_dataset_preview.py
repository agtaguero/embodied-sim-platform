import hashlib
import io
import json
import os
import subprocess
import sys
import threading
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from local_platform.cluster_pod.preview import run_preview
from local_platform.data_assets.dataset import publish_dataset, read_manifest, write_episode
from local_platform.generation_control.preview import EpisodePreview


@pytest.fixture
def dataset(tmp_path):
    rgb = np.zeros((3, 8, 8, 3), np.uint8); rgb[1, :, :, 1] = 120
    arrays = {'obs__rgb': rgb, 'obs__qpos': np.zeros((3, 2), np.float32),
        'command__joint_position': np.ones((2, 2), np.float32), 'rewards': np.ones(2, np.float32),
        'terminated': np.array([False, True]), 'truncated': np.zeros(2, bool),
        'sim_time_ns': np.array([0, 100, 200], np.int64)}
    metadata = {'task_id': 'push', 'profile': {'control_hz': 20}, 'provenance': {'backend_id': 'mujoco'},
                'quality': {'accepted': True, 'native_success': True}, 'source_family_id': 'family', 'split': 'TRAIN'}
    source = tmp_path / 'source'
    path = write_episode(source, 'candidate-000000', arrays, metadata)
    datasets = tmp_path / 'datasets'
    publish_dataset(source, datasets, {'id': 'dataset', 'status': 'READY', 'task_id': 'push'}, [path])
    return datasets / 'dataset'


def test_preview_worker_decodes_exact_recorded_frame(dataset, tmp_path):
    output = tmp_path / 'worker'; output.mkdir()
    invocation = {'operation': 'frame', 'directory': str(dataset), 'dataset_id': 'dataset',
                  'episode_id': 'candidate-000000', 'index': 1, 'field': 'obs__rgb'}
    result = run_preview(invocation, SimpleNamespace(output=output, check=lambda: None))
    rgb = np.asarray(Image.open(output / result['preview_file']))
    assert rgb.shape == (8, 8, 3) and np.all(rgb[:, :, 1] == 120)
    chunk = dict(invocation, operation='frames', index=0, count=3)
    assert run_preview(chunk, SimpleNamespace(output=output, check=lambda: None))['count'] == 3
    np.testing.assert_array_equal(np.asarray(Image.open(output / 'frame-1.png')), rgb)
    with pytest.raises(ValueError, match='segment size'):
        run_preview(dict(chunk, count=17), SimpleNamespace(output=output, check=lambda: None))
    array = dataset / 'episodes/candidate-000000.npz'
    array.write_bytes(b'corrupted')
    with pytest.raises(Exception, match='完整性校验'):
        run_preview(invocation, SimpleNamespace(output=output, check=lambda: None))


def test_sealed_import_poster_validates_arrays_and_target_profile(dataset):
    from fastapi import HTTPException
    from local_platform.cluster_execution.models import document_digest
    from local_platform.cluster_pod.dataset_transfer import initial_preview
    from local_platform.data_assets.dataset import read_manifest
    from local_platform.generation_control.preview import EpisodePreview
    manifest = read_manifest(dataset)
    initial = initial_preview(dataset, manifest)
    assert initial['field'] == 'obs__rgb' and len(initial['frames']) == 3
    from base64 import b64decode
    pixels = np.asarray(Image.open(io.BytesIO(b64decode(initial['frames'][1]))))
    assert np.all(pixels[:, :, 1] == 120)
    receipt = {'profile_sha256': 'verified-profile', 'sha256': document_digest(initial), 'content': initial}
    service = SimpleNamespace(import_requests=SimpleNamespace(preview=lambda _: receipt))
    preview = EpisodePreview(service)
    key = (str(dataset), manifest['id'], initial['episode_id'], manifest['sha256'], initial['index_sha256'],
           initial['array_sha256'], (), 'verified-profile')
    array = dataset / 'episodes/candidate-000000.npz'
    assert preview._import_preview(key, {'T': 2}, array) == initial
    assert preview._import_preview((*key[:-1], 'changed-profile'), {'T': 2}, array) is None
    array.write_bytes(b'changed')
    with pytest.raises(HTTPException, match='轨迹数组'):
        preview._import_preview(key, {'T': 2}, array)


def test_cloud_preview_never_decodes_arrays_on_controller_and_invalidates_cache(dataset, tmp_path, monkeypatch):
    from local_platform.cluster_execution import runner
    from local_platform.generation_control import preview as module
    pixels = np.zeros((8, 8, 3), np.uint8)
    image = io.BytesIO(); Image.fromarray(pixels).save(image, format='PNG')
    raw = image.getvalue()
    frame = tmp_path / 'preview.png'; frame.write_bytes(raw)
    profile = SimpleNamespace(sha256='profile-one')
    service = SimpleNamespace(dataset_directory=lambda _: dataset, dataset=lambda _: read_manifest(dataset),
        stop=threading.Event(), manager=SimpleNamespace(cluster_execution=SimpleNamespace(profile_for=lambda *a, **kw: profile)))
    calls, closed = [], []
    class Runner:
        def __init__(self, _):
            pass
        def run(self, scope, identifier, handler, invocation, **kwargs):
            assert handler == 'dataset.preview' and kwargs['route'] == 'dataset_preview'
            assert set(kwargs['inputs']) == {'dataset/manifest.json', 'dataset/episodes/candidate-000000.json',
                                             'dataset/episodes/candidate-000000.npz'}
            calls.append(invocation['operation'])
            return SimpleNamespace(result={'preview': {'frames': 3, 'image_keys': ['obs__rgb']}, 'start': 0, 'count': 3},
                path=lambda _: frame, assert_current=lambda: None, close=lambda: closed.append(invocation['operation']),
                manifest={'files': [{'path': f'frame-{i}.png', 'size_bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()} for i in range(3)]},
                handle=SimpleNamespace(cleanup_inputs=lambda: None))
    monkeypatch.setattr(runner, 'RemoteWorkerRunner', Runner)
    monkeypatch.setattr(module, 'read_episode', lambda *a, **kw: pytest.fail('Controller decoded NPZ'))
    preview = EpisodePreview(service)
    assert preview.details('dataset', 'candidate-000000')['frames'] == 3
    assert preview.frame('dataset', 'candidate-000000', 1, 'obs__rgb') == raw
    assert preview.frame('dataset', 'candidate-000000', 1, 'obs__rgb') == raw
    for index in (0, 2):
        assert preview.frame('dataset', 'candidate-000000', index, 'obs__rgb') == raw
    assert calls == ['metadata', 'frames']
    array = dataset / 'episodes/candidate-000000.npz'; before = array.stat()
    data = array.read_bytes(); array.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    os.utime(array, ns=(before.st_atime_ns, before.st_mtime_ns))
    preview.frame('dataset', 'candidate-000000', 1, 'obs__rgb')
    assert calls == ['metadata', 'frames', 'frames']
    profile.sha256 = 'new-image-profile'
    preview.frame('dataset', 'candidate-000000', 1, 'obs__rgb')
    assert calls == ['metadata', 'frames', 'frames', 'frames']
    assert closed == calls


@pytest.mark.parametrize("changed_code", [False, True])
def test_import_worker_seals_inspection_for_the_exact_import(dataset, tmp_path, changed_code):
    from local_platform.data_assets.dataset import export_dataset
    from local_platform.data_assets.dataset_inspection import code_identity

    archive, output = tmp_path / "trajectory.zip", tmp_path / "import-output"
    export_dataset(dataset, archive)
    request = {"operation": "import_inspected", "archive": str(archive), "output": str(output),
               "import_id": "import-short", "families": {}, "aliases": {}, "initial_preview": True,
               "inspection_sha256": "0" * 64 if changed_code else code_identity()}
    source, response = tmp_path / "request.json", tmp_path / "response.json"
    source.write_text(json.dumps(request))
    worker = subprocess.run([sys.executable, "-B", "-m", "local_platform.cluster_pod.dataset_transfer",
                             source, response], env={**os.environ, "SIM_PLATFORM_MEMORY_MIB": "2048",
                                                     "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
                            capture_output=True, text=True)
    if changed_code:
        assert worker.returncode != 0 and "code differs" in worker.stderr
        assert not response.exists()
        return
    assert worker.returncode == 0, worker.stderr
    value = json.loads(response.read_bytes())
    report = output / "inspection.json"
    assert hashlib.sha256(report.read_bytes()).hexdigest() == value["inspection_sha256"]
    inspection = json.loads(report.read_bytes())["result"]
    assert inspection["manifest"] == value["manifest"]
    assert inspection["implementation_sha256"] == code_identity()
    assert {row["format"] for row in inspection["files"]} == {
        "npz", "local-generation-dataset.v1", "local-generation-episode.v1"}
    assert len(value["initial_preview"]["frames"]) == 3
