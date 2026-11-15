"""Playback exposes recorded RGB frames only, after content validation."""
import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from local_platform.data_assets.dataset import publish_dataset, read_manifest, write_episode
from local_platform.generation_control.preview import mount_preview_api


@pytest.fixture
def preview(tmp_path):
    source, datasets = tmp_path / "source", tmp_path / "datasets"
    rgb = np.zeros((3, 8, 8, 3), np.uint8)
    rgb[1, :, :, 1] = 120
    arrays = {"obs__rgb_front": rgb, "obs__joint_position": np.ones((3, 2), np.float32),
              "command__joint_position": np.ones((2, 2), np.float32), "rewards": np.ones(2, np.float32),
              "terminated": np.array([False, True]), "truncated": np.zeros(2, bool),
              "sim_time_ns": np.array([0, 100, 200], np.int64)}
    metadata = {"task_id": "push", "profile": {"quaternion_order": "xyzw", "control_hz": 20},
                "provenance": {"backend_id": "mujoco"}, "quality": {"accepted": True, "native_success": True},
                "source_family_id": "family-1", "split": "TRAIN"}
    path = write_episode(source, "candidate-000000", arrays, metadata)
    publish_dataset(source, datasets, {"id": "dataset-one", "status": "READY", "task_id": "push"}, [path])

    class Service:
        def dataset_directory(self, identifier):
            assert identifier == "dataset-one"
            return datasets / identifier

        def dataset(self, identifier):
            return read_manifest(self.dataset_directory(identifier))

    app = FastAPI()
    mount_preview_api(app, Service())
    with TestClient(app) as client:
        yield client, datasets / "dataset-one"


def test_frame_is_actual_rgb_and_episode_fields_are_visible(preview):
    client, _ = preview
    base = "/api/datasets/dataset-one/episodes/candidate-000000"
    detail = client.get(base).json()
    assert detail["frames"] == 3
    assert detail["image_keys"] == ["obs__rgb_front"]
    assert detail["fields"]["command__joint_position"]["shape"] == [2, 2]
    response = client.get(base + "/frame?index=1&field=obs__rgb_front")
    assert response.status_code == 200 and response.headers["content-type"] == "image/png"
    import io
    from PIL import Image
    image = np.asarray(Image.open(io.BytesIO(response.content)))
    assert image.shape == (8, 8, 3) and np.all(image[:, :, 1] == 120)


def test_frame_rejects_unrecorded_fields_and_out_of_range_indices(preview):
    client, _ = preview
    base = "/api/datasets/dataset-one/episodes/candidate-000000/frame"
    assert client.get(base + "?index=0&field=obs__joint_position").status_code == 422
    assert client.get(base + "?index=3&field=obs__rgb_front").status_code == 422
    assert client.get(base + "?index=-1&field=obs__rgb_front").status_code == 422
    assert client.get("/api/datasets/dataset-one/episodes/missing").status_code == 404


def test_cached_playback_still_rejects_tampered_episode(preview):
    client, directory = preview
    base = "/api/datasets/dataset-one/episodes/candidate-000000/frame?index=0&field=obs__rgb_front"
    assert client.get(base).status_code == 200
    path = directory / "episodes/candidate-000000.npz"
    original = path.read_bytes()
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    assert client.get(base).status_code == 409


def test_warm_frame_reads_no_array_bytes_and_same_mtime_tamper_invalidates(preview, monkeypatch):
    import os
    from pathlib import Path
    client, directory = preview
    base = '/api/datasets/dataset-one/episodes/candidate-000000/frame?index=1&field=obs__rgb_front'
    assert client.get(base).status_code == 200
    path = directory / 'episodes/candidate-000000.npz'
    original = path.read_bytes(); old = path.stat()
    opened = []
    real_open = Path.open
    def tracked(self, *args, **kwargs):
        if self.suffix == '.npz': opened.append(self)
        return real_open(self, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', tracked)
    for _ in range(4): assert client.get(base).status_code == 200
    assert opened == []
    path.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    assert client.get(base).status_code == 409
