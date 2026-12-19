import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import h5py
import numpy as np
import pytest

from local_platform.generation_control.api import mount_generation_api
from local_platform.data_assets.dataset import atomic_json, export_dataset, publish_dataset, source_fingerprint, write_episode
from local_platform.generation.exports import write_hdf5
from local_platform.generation_control.service import GenerationService


@pytest.fixture
def store(tmp_path, execution_capacity):
    class Manager:
        directory = tmp_path / "data"
        compute_lock = execution_capacity
    service = GenerationService(Manager(), lambda: [])
    app = FastAPI()
    mount_generation_api(app, service)
    with TestClient(app) as client:
        yield service, client


@pytest.mark.parametrize("mode", ["no-worker", "ambiguous", "denied"])
def test_export_requires_an_execution_route_before_loading_the_dataset(store, monkeypatch, mode):
    from types import SimpleNamespace
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.cluster_execution.service import ClusterService

    service, client = store
    dataset(service)
    profiles = {"data": SimpleNamespace(handlers=["cli.dataset_transfer"])}
    routes = {}
    if mode == "ambiguous":
        for name in ("a", "b"):
            profiles[name] = SimpleNamespace(handlers=["cli.dataset_export"])
    if mode == "denied":
        profiles["export"] = SimpleNamespace(handlers=["cli.dataset_export"])
        routes["dataset_export"] = "data"
    executor = AttemptProtocol(None, SimpleNamespace(routes=routes, profiles=profiles))
    monkeypatch.setattr(service.manager, "cluster_execution", ClusterService(executor), raising=False)
    reply = client.get("/api/datasets/example/export-options")
    assert reply.status_code == 200
    options = reply.json()
    assert not options["hdf5_available"] and not options["lerobot_v3"]["available"]
    assert "任务路由" in options["unavailable_reason"]

    def unexpected(*args, **kwargs):
        pytest.fail("A disabled export must not read the dataset tree or start a worker")

    monkeypatch.setattr(service, "dataset_directory", unexpected)
    for payload in ({}, {"format": "robomimic_hdf5"}, {"format": "lerobot_v3"}):
        response = client.post("/api/datasets/example/exports", json=payload)
        assert response.status_code == 409
        assert response.json()["detail"] == options["unavailable_reason"]
    assert not (service.root / "exports").exists()


def test_unique_export_worker_needs_no_explicit_route_and_submit_rechecks_it(store, monkeypatch):
    from types import SimpleNamespace
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.cluster_execution.service import ClusterService

    service, client = store
    dataset(service)
    # The dedicated worker can run HDF5 even without the LeRobot capability probe.
    profile = SimpleNamespace(handlers=["cli.dataset_export"], sha256="a" * 64)
    profiles = {"export": profile}
    executor = AttemptProtocol(None, SimpleNamespace(routes={}, profiles=profiles))
    monkeypatch.setattr(service.manager, "cluster_execution", ClusterService(executor), raising=False)
    options = client.get("/api/datasets/example/export-options").json()
    assert options["hdf5_available"] and not options["lerobot_v3"]["available"]
    assert "unavailable_reason" not in options
    monkeypatch.setattr(service, "export_training_dataset", lambda *_: {"created": True})
    assert client.post("/api/datasets/example/exports", json={}).status_code == 201
    profiles.clear()
    assert client.post("/api/datasets/example/exports", json={}).status_code == 409


@pytest.mark.parametrize("fault", ["http-busy", "storage", "queue", "worker", "forbidden",
                                   "kube-busy", "kube-forbidden", "attempt-fenced"])
def test_hdf5_choices_are_independent_of_reader_capacity(store, monkeypatch, fault):
    from types import SimpleNamespace
    from local_platform.cluster_execution.kubernetes import KubernetesError
    from local_platform.execution_errors import AttemptFenced, ClusterExecutionError, QueueFull
    service, client = store
    manifest, _, _ = dataset(service)
    profile = SimpleNamespace(image="registry.test/cpu@sha256:" + "b" * 64, sha256="a" * 64)
    errors = {"http-busy": HTTPException(429, "PROJECT_QUEUE_FULL"),
              "storage": HTTPException(503, "STORAGE_ADMISSION_PAUSED"),
              "queue": QueueFull("PROJECT_QUEUE_FULL"), "worker": ClusterExecutionError("verification unavailable"),
              "forbidden": HTTPException(403, "unauthorized"),
              "kube-busy": KubernetesError("GET", "pods", 503),
              "kube-forbidden": KubernetesError("GET", "pods", 403),
              "attempt-fenced": AttemptFenced("attempt no longer owns publication")}

    def observe(scope, handler, *args, **kwargs):
        assert handler == "dataset.export_capabilities"
        raise errors[fault]

    cluster = SimpleNamespace(profile_for=lambda *args, **kwargs: profile,
        executor=SimpleNamespace(configuration=SimpleNamespace(routes={"dataset_export": "cpu"})),
        display_probes=SimpleNamespace(observe=observe))
    monkeypatch.setattr(service.manager, "cluster_execution", cluster, raising=False)
    if fault in {"kube-forbidden", "attempt-fenced"}:
        with pytest.raises(type(errors[fault])) as caught:
            service.dataset_export_options(manifest["id"])
        assert caught.value is errors[fault]
        return
    with TestClient(client.app, raise_server_exceptions=False) as http:
        reply = http.get("/api/datasets/" + manifest["id"] + "/export-options")
    if fault == "forbidden":
        assert reply.status_code == 403
        return
    assert reply.status_code == 200
    value = reply.json()
    assert value["dataset_sha256"] == manifest["sha256"] and value["hdf5_available"]
    assert value["native_hdf5"]["supported"] and value["robomimic_hdf5"]["supported"]
    assert value["lerobot_v3"]["available"] is False and value["lerobot_v3"]["reason"]


def dataset(service, dataset_id="example", *, dense=False, split="TRAIN", created=None, source=None, parent=None, profile_change=False):
    root = service.root / "test-staging" / dataset_id
    arrays = {"obs__qpos": np.arange(6, dtype=np.float32).reshape(3, 2),
              "obs__rgb": np.arange(3 * 4 * 4 * 3, dtype=np.uint8).reshape(3, 4, 4, 3),
              "state__privileged": np.arange(9, dtype=np.float32).reshape(3, 3),
              "command__joint": np.array([[0.5, 1.], [-0.5, -1.]]),
              "rewards": np.array([0., 1.]), "terminated": np.array([False, True]),
              "truncated": np.array([False, False]), "sim_time_ns": np.array([0, 10, 20], dtype=np.int64)}
    metadata = {"task_id": "unit-task", "profile": {"robot_id": "panda", "control_mode": "joint_position",
                "command_fields": {"joint": {"units": ["rad", "rad"], "joint_order": ["joint1", "joint2"]}}},
                "provenance": {"backend_id": "unit"}, "quality": {"accepted": True, "native_success": True},
                "split": split, "source_family_id": "unit-family"}
    if dense:
        arrays["command__joint"] = np.zeros((2, 15, 2))
        arrays["command__valid_substeps"] = np.ones((2, 15), dtype=bool)
    paths = [write_episode(root, "candidate-0", arrays, metadata)]
    if profile_change:
        second = copy.deepcopy(metadata)
        second["profile"]["robot_id"] = "another"
        paths.append(write_episode(root, "candidate-1", arrays, second))
    manifest = publish_dataset(root, service.datasets, {
        "id": dataset_id, "created_at": created or (datetime.now(timezone.utc) - timedelta(days=60)).isoformat(),
        "task_id": "unit-task", "status": "READY", "split": split, "generation_id": "gen-" + dataset_id,
        "source_dataset_id": source, "parent_dataset_id": parent,
    }, paths)
    return manifest, arrays, metadata


def export_request(**changes):
    return {"format": "robomimic_hdf5", "action_key": "command__joint", "action_low": [-1, -2], "action_high": [1, 2],
            "observation_keys": ["obs__qpos", "obs__rgb"], **changes}


def test_native_hdf5_is_lossless_including_dense_commands(store, tmp_path):
    service, _ = store
    manifest, arrays, _ = dataset(service, dense=True)
    output = write_hdf5(service.dataset_directory(manifest["id"]), tmp_path / "native.hdf5", {"format": "native_hdf5"})
    with h5py.File(output) as exported:
        assert json.loads(exported.attrs["manifest_json"]) == manifest
        demo = exported["data/demo_0"]
        assert demo.attrs["num_samples"] == 2
        for key, value in arrays.items():
            np.testing.assert_array_equal(demo[key][:], value)
            assert demo[key].dtype == value.dtype
        assert list(exported["mask/train"][:]) == [b"demo_0"]
        assert exported["data"].attrs["total"] == 2


def test_mapped_export_preserves_alignment_and_invertible_actions(store, tmp_path):
    service, client = store
    manifest, arrays, _ = dataset(service)
    response = client.post("/api/datasets/example/exports", json=export_request())
    assert response.status_code == 201, response.text
    result = response.json()
    download = client.get(result["download_url"])
    assert download.status_code == 200 and "hdf5" in download.headers["content-type"]
    output = tmp_path / "download.hdf5"
    output.write_bytes(download.content)
    with h5py.File(output) as exported:
        demo = exported["data/demo_0"]
        np.testing.assert_array_equal(demo["obs/qpos"][:], arrays["obs__qpos"][:-1])
        np.testing.assert_array_equal(demo["next_obs/qpos"][:], arrays["obs__qpos"][1:])
        np.testing.assert_array_equal(demo["next_obs/rgb"][:], arrays["obs__rgb"][1:])
        assert demo["obs/rgb"].dtype == np.uint8
        assert "privileged" not in demo["obs"]
        np.testing.assert_array_equal(demo["native/state__privileged"][:], arrays["state__privileged"])
        normalized = demo["actions"][:]
        assert (abs(normalized) <= 1).all()
        low, high = np.array([-1, -2]), np.array([1, 2])
        np.testing.assert_allclose(low + (normalized + 1) * (high - low) / 2, arrays["command__joint"])
        np.testing.assert_array_equal(demo["dones"][:], [False, True])
        env = json.loads(exported["data"].attrs["env_args"])
        assert env["offline_only"] and env["requires_custom_env_adapter"] and env["type"] is None
        assert json.loads(exported.attrs["manifest_json"])["sha256"] == manifest["sha256"]


@pytest.mark.parametrize("changes", [
    {"action_key": "state__privileged"}, {"action_low": None}, {"action_low": [0, 0]},
    {"action_low": [1, 2]}, {"action_high": [1]}, {"observation_keys": ["state__privileged"]},
    {"observation_keys": []}, {"observation_keys": ["obs__qpos", "obs__qpos"]},
    {"action_low": [-1e308, -1e308], "action_high": [1e308, 1e308]},
])
def test_mapped_export_rejects_ambiguous_or_lossy_conversion(store, changes):
    service, client = store
    dataset(service)
    response = client.post("/api/datasets/example/exports", json=export_request(**changes))
    assert response.status_code == 422, response.text
    assert not list((service.root / "exports").glob("*.hdf5"))
    assert not list((service.root / "exports").glob("*.tmp"))


@pytest.mark.parametrize("changes", [{"dense": True}, {"profile_change": True}])
def test_mapped_export_refuses_incompatible_robot_profiles(store, changes):
    service, client = store
    dataset(service, **changes)
    options = client.get("/api/datasets/example/export-options").json()
    assert options["hdf5_available"]
    assert not options["robomimic_hdf5"]["supported"] and options["robomimic_hdf5"]["reasons"]
    assert client.post("/api/datasets/example/exports", json=export_request()).status_code == 422


def test_export_detects_source_tampering_and_never_publishes(store):
    service, client = store
    dataset(service)
    (service.dataset_directory("example") / "episodes/candidate-0.npz").write_bytes(b"corrupt")
    assert client.post("/api/datasets/example/exports", json={"format": "native_hdf5"}).status_code == 422
    options = client.get("/api/datasets/example/export-options")
    assert options.status_code == 200
    assert options.json()["verification_scope"] == "PUBLICATION_SUMMARY"
    assert not list((service.root / "exports").glob("*.hdf5"))
    assert client.get("/api/dataset-exports/export-invalid").status_code == 404


def test_export_dependency_failure_is_explicit(store, monkeypatch):
    service, client = store
    dataset(service)
    def unavailable():
        raise HTTPException(503, "h5py missing")
    monkeypatch.setattr("local_platform.generation.exports._h5py", unavailable)
    assert client.post("/api/datasets/example/exports", json={"format": "native_hdf5"}).status_code == 503
    assert client.get("/api/datasets/example/download").status_code == 200


def delete(client, dataset_id, preview=None):
    preview = preview or client.get(f"/api/datasets/{dataset_id}/deletion-preview").json()
    return client.request("DELETE", f"/api/datasets/{dataset_id}", json={"preview_sha256": preview["preview_sha256"], "confirm_dataset_id": dataset_id})


@pytest.mark.parametrize("relation", ["source", "parent"])
def test_deletion_protects_source_and_retry_parent(store, relation):
    service, client = store
    dataset(service)
    dataset(service, "child", **{relation: "example"})
    preview = client.get("/api/datasets/example/deletion-preview").json()
    assert not preview["can_delete"] and preview["references"] == [{"kind": "dataset", "id": "child"}]
    assert delete(client, "example", preview).status_code == 409
    assert delete(client, "child").status_code == 200
    assert delete(client, "example").status_code == 200


@pytest.mark.parametrize("status,process", [("queued", False), ("running", False), ("cancelled", True)])
def test_deletion_protects_active_family_references_and_cancellation_cleanup(store, status, process):
    service, client = store
    manifest, _, _ = dataset(service)
    atomic_json(service.root / "plans/plan.json", {"id": "plan", "source": {"dataset_id": "another-source", "manifest": manifest}})
    atomic_json(service.root / "jobs/job.json", {"id": "job", "plan_id": "plan", "status": status, "created_at": "2026-01-01"})
    if process:
        service.processes["job"] = object()
    preview = client.get("/api/datasets/example/deletion-preview").json()
    assert preview["references"] == [{"kind": "active_job", "id": "job"}]
    assert delete(client, "example", preview).status_code == 409


def test_delete_requires_fresh_review_and_pin_guards(store):
    service, client = store
    dataset(service)
    preview = client.get("/api/datasets/example/deletion-preview").json()
    assert preview["can_delete"]
    assert client.put("/api/datasets/example/pin", json={"pinned": True}).status_code == 200
    assert delete(client, "example", preview).status_code == 409
    assert not client.get("/api/datasets/example/deletion-preview").json()["can_delete"]
    client.put("/api/datasets/example/pin", json={"pinned": False})
    preview = client.get("/api/datasets/example/deletion-preview").json()
    (service.dataset_directory("example") / "unexpected.txt").write_text("new file")
    assert delete(client, "example", preview).status_code == 409
    fresh = client.get("/api/datasets/example/deletion-preview").json()
    wrong = client.request("DELETE", "/api/datasets/example", json={"preview_sha256": fresh["preview_sha256"], "confirm_dataset_id": "other"})
    assert wrong.status_code == 409
    assert delete(client, "example", fresh).status_code == 200
    assert client.get("/api/datasets/example").status_code == 404


def test_inflight_export_blocks_deletion_without_holding_supervisor_lock(store, monkeypatch):
    from local_platform.generation import exports
    service, client = store
    dataset(service)
    original = exports.write_hdf5
    entered, release = threading.Event(), threading.Event()
    def slow(*args):
        entered.set()
        assert release.wait(timeout=10)
        return original(*args)
    monkeypatch.setattr(exports, "write_hdf5", slow)
    errors = []
    def run():
        try:
            service.export_training_dataset("example", {"format": "native_hdf5"})
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert entered.wait(timeout=5)
        assert service.lock.acquire(timeout=1), "export must not block generation bookkeeping"
        service.lock.release()
        preview = client.get("/api/datasets/example/deletion-preview").json()
        assert not preview["can_delete"]
        assert preview["references"] == [{"kind": "active_export", "id": "example"}]
        assert delete(client, "example", preview).status_code == 409
    finally:
        release.set()
        thread.join(timeout=10)
    assert not errors and not thread.is_alive()
    assert service.dataset_deletion_preview("example")["can_delete"]


def test_deletion_rejects_symlinks_without_touching_targets(store, tmp_path):
    service, client = store
    dataset(service)
    target = tmp_path / "outside.txt"
    target.write_text("preserve")
    (service.dataset_directory("example") / "escape").symlink_to(target)
    preview = client.get("/api/datasets/example/deletion-preview").json()
    assert not preview["can_delete"]
    assert delete(client, "example", preview).status_code == 409
    assert target.read_text() == "preserve"


def test_deletion_failure_keeps_auditable_recovery_location(store, monkeypatch):
    service, client = store
    dataset(service)
    def fail(path):
        raise OSError("simulated failure")
    monkeypatch.setattr("local_platform.generation_control.dataset_lifecycle.shutil.rmtree", fail)
    response = delete(client, "example")
    assert response.status_code == 500
    record = json.loads((service.root / "dataset-deletions/example.json").read_text())
    assert record["status"] == "cleanup_failed"
    assert (Path(record["recovery_directory"]) / "manifest.json").exists()


def test_deleted_source_cannot_be_reimported_into_another_split(store, tmp_path):
    service, client = store
    _, arrays, metadata = dataset(service)
    fingerprint = source_fingerprint(metadata, arrays)
    atomic_json(service.root / "source-families.json", {"unit-family": "TRAIN", "source-" + fingerprint: "TRAIN"})
    atomic_json(service.root / "source-family-aliases.json", {fingerprint: "unit-family"})
    dataset(service, "changed-split", split="DEV")
    archive = export_dataset(service.dataset_directory("changed-split"), tmp_path / "changed.zip")
    assert delete(client, "changed-split").status_code == 200
    assert delete(client, "example").status_code == 200
    assert service._families()["unit-family"] == "TRAIN"
    assert service._family_aliases()[fingerprint] == "unit-family"
    with pytest.raises(HTTPException, match="source family"):
        service.import_archive(archive)


def test_retention_is_readonly_and_preserves_recent_pinned_test_and_latest(store):
    service, client = store
    dataset(service, "oldest", created="2025-01-01T00:00:00+00:00")
    dataset(service, "pinned", created="2025-02-01T00:00:00+00:00")
    dataset(service, "latest")
    dataset(service, "test-old", split="TEST", created="2025-01-01T00:00:00+00:00")
    dataset(service, "test-new", split="TEST")
    client.put("/api/datasets/pinned/pin", json={"pinned": True})
    before = sorted(str(path) for path in service.datasets.rglob("*"))
    result = client.post("/api/dataset-retention/preview", json={"older_than_days": 30}).json()
    assert result["automatic_deletion"] is False
    assert [item["dataset_id"] for item in result["items"] if item["candidate"]] == ["oldest"]
    assert result["candidate_count"] == 1 and result["candidate_bytes"] > 0
    assert sorted(str(path) for path in service.datasets.rglob("*")) == before
    assert client.post("/api/dataset-retention/preview", json={"keep_latest_per_task_split": 0}).status_code == 422


def test_retention_compares_timezone_aware_instants(store):
    service, client = store
    dataset(service, "earlier", created="2025-01-01T23:00:00+14:00")
    dataset(service, "later", created="2025-01-01T11:00:00+00:00")
    result = client.post("/api/dataset-retention/preview", json={"older_than_days": 0}).json()
    assert [item["dataset_id"] for item in result["items"] if item["candidate"]] == ["earlier"]


@pytest.mark.parametrize('legacy', [False, True])
def test_export_options_read_only_metadata_but_export_checks_bytes(store, monkeypatch, legacy):
    service, client = store
    manifest, _, _ = dataset(service)
    directory = service.dataset_directory('example')
    if legacy:
        manifest.pop('export_summary')
        manifest.pop('sha256')
        from local_platform.native.content import digest
        manifest['sha256'] = digest(manifest)
        atomic_json(directory/'manifest.json', manifest)
    original = Path.open
    opened = []
    def tracked(path, *args, **kwargs):
        if path.suffix == '.npz': opened.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', tracked)
    for _ in range(3):
        response = client.get('/api/datasets/example/export-options')
        assert response.status_code == 200
        assert response.json()['verification_scope'] == ('METADATA_ONLY' if legacy else 'PUBLICATION_SUMMARY')
        assert response.json()['robomimic_hdf5']['supported']
    assert opened == []
    (directory/'episodes/candidate-0.npz').write_bytes(b'corrupt')
    assert client.post('/api/datasets/example/exports', json={'format': 'native_hdf5'}).status_code == 422


def test_portable_export_worker_verifies_frozen_code_and_preserves_dense_arrays(store, tmp_path):
    from local_platform.generation.export_worker import code_identity, export
    service, _ = store
    manifest, arrays, _ = dataset(service, dense=True)
    destination = tmp_path / 'remote.hdf5'
    request = {'directory': str(service.dataset_directory(manifest['id'])), 'destination': str(destination),
               'request': {'format': 'native_hdf5'}, 'implementation_sha256': code_identity(), 'lerobot_code_sha256': None}
    result = export(request)
    assert result == {'dataset_sha256': manifest['sha256'], 'report': None}
    with h5py.File(destination) as output:
        for key, expected in arrays.items():
            np.testing.assert_array_equal(output['data/demo_0'][key][:], expected)
            assert output['data/demo_0'][key].dtype == expected.dtype
    with pytest.raises(ValueError, match='implementation'):
        export({**request, 'implementation_sha256': '0' * 64, 'destination': str(tmp_path / 'not-written.hdf5')})
    assert not (tmp_path / 'not-written.hdf5').exists()
