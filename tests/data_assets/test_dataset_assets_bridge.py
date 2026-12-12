"""Actual published bytes, immutable identity and cross-module lifecycle rules."""
from concurrent.futures import ThreadPoolExecutor
import json
import threading

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import numpy as np
import pytest

from local_platform.data_assets.service import DataAssetService
from local_platform.data_assets.api import mount_data_assets_api
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.data_assets.dataset import publish_dataset, read_manifest, write_episode
from local_platform.native.content import file_digest
from local_platform.generation_control.service import GenerationService


@pytest.fixture
def services(tmp_path, execution_capacity):
    class Manager:
        directory = tmp_path / "data"
        compute_lock = execution_capacity
    generation = GenerationService(Manager(), lambda: [])
    assets = DataAssetService(tmp_path / "assets")
    bridge = PublishedDatasetAssets(assets, generation)
    bridge.start()
    yield generation, assets, bridge
    generation.close()
    assets.close()


def published(generation, identifier="dataset-old", *, split="TRAIN", family="source-family-legacy", imported=False):
    arrays = {"obs__qpos": np.zeros((3, 2), dtype=np.float32),
              "command__joint": np.ones((2, 2), dtype=np.float32), "rewards": np.array([0., 1.]),
              "terminated": np.array([False, True]), "truncated": np.array([False, False]),
              "sim_time_ns": np.array([0, 10, 20], dtype=np.int64)}
    metadata = {"task_id": "custom-task", "profile": {"robot_id": "panda", "control_mode": "joint_position"},
                "provenance": {"provider": "unit"}, "quality": {"accepted": True, "native_success": True},
                "split": split, "source_family_id": family}
    staging = generation.root / "fixture" / identifier
    path = write_episode(staging, "episode-one", arrays, metadata)
    return publish_dataset(staging, generation.datasets, {
        "id": identifier, "created_at": "2026-01-01T00:00:00+00:00", "status": "READY", "task_id": "custom-task",
        "split": split, "generation_id": None if imported else "job-" + identifier, "recipe_id": "provider-test",
        "native_success_verified": not imported,
        "resource_binding": {"identity_sha256": "b" * 64, "instances": [{"task": {"id": "task-1", "version_id": "version-1", "descriptor_sha256": "c" * 64},
            "source_family_id": family, "snapshot_sha256": "d" * 64}], "runtime_path": "/private/runtime"},
    }, [path])


def linked(services, **kwargs):
    generation, assets, bridge = services
    manifest = published(generation, **kwargs)
    result = bridge.ensure_published(manifest)
    return manifest, assets.version(result["version_id"])


def test_readonly_old_dataset_binding_verifies_bytes_idempotently(services):
    generation, assets, bridge = services
    manifest = published(generation)
    directory = generation.dataset_directory(manifest["id"])
    before = {path.relative_to(directory).as_posix(): file_digest(path) for path in directory.rglob("*") if path.is_file()}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: bridge.ensure_published(manifest), range(8)))
    assert all(result == results[0] for result in results)
    version = assets.version(results[0]["version_id"])
    assert version["availability"] == "AVAILABLE"
    assert version["integrity"] == version["readability"] == "PASSED"
    assert version["task_result"] == "NOT_CHECKED"
    descriptor = version["descriptor"]
    assert descriptor["publication"]["kind"] == "PLATFORM_DERIVED"
    assert descriptor["scope"]["kind"] == "CUSTOM"
    assert descriptor["lineage"]["family_ids"] == ["source-family-legacy"]
    assert descriptor["lineage"]["episode_sha256"] == [manifest["episodes"][0]["sha256"]]
    assert descriptor["process"]["source_refs"]["manifest_sha256"] == manifest["sha256"]
    assert descriptor["process"]["resource_refs"]["instances"][0]["task"]["version_id"] == "version-1"
    assert "/private/" not in json.dumps(version)
    assert len(descriptor["files"]) == 3
    assert {path.relative_to(directory).as_posix(): file_digest(path) for path in directory.rglob("*") if path.is_file()} == before
    assert assets.list_assets()["total"] == 1
    assert read_manifest(directory) == manifest


@pytest.mark.parametrize("change", ["missing", "tamper", "manifest", "manifest_array", "symlink"])
def test_query_retains_history_and_explicit_check_detects_damage(services, change):
    generation, assets, bridge = services
    manifest, original = linked(services)
    directory = generation.dataset_directory(manifest["id"])
    target = directory / "episodes/episode-one.npz"
    if change == "missing":
        target.unlink()
    elif change == "symlink":
        payload = target.read_bytes()
        target.unlink()
        other = generation.root / "outside.npz"
        other.write_bytes(payload)
        target.symlink_to(other)
    elif change == "tamper":
        target.write_bytes(b"changed")
    else:
        (directory / "manifest.json").write_text("[]" if change == "manifest_array" else "{}")
    current = assets.version(original["id"])
    assert current["verification_scope"] == "LAST_RECORDED_CHECK"
    assert current["current_availability"] == "UNKNOWN"
    assert current["integrity"] == current["readability"] == "PASSED"
    assert current["last_integrity_check"] == original["last_integrity_check"]
    assert current["last_integrity_check"]["integrity"] == "PASSED"
    assert current["descriptor"] == original["descriptor"]
    if change in {"manifest", "manifest_array"}:
        assert current["resolved_scope"]["status"] == "unresolved"
    report = bridge.check(original["id"])
    assert report["integrity"] == "FAILED"
    assert assets.version(original["id"])["last_integrity_check"]["integrity"] == "FAILED"
    with pytest.raises(HTTPException):
        bridge.read_file(original["id"], "episodes/episode-one.npz")
    with pytest.raises(HTTPException):
        assets.add_reference(original["id"], {"owner_kind": "EXTERNAL_CONSUMER", "owner_id": "training"})


def test_metadata_declaration_and_import_never_claim_official_or_execution(services):
    generation, assets, bridge = services
    manifest, version = linked(services, imported=True)
    assert version["descriptor"]["publication"]["kind"] == "CUSTOM_SOURCE"
    declaration = assets.register({"name": "Declaration", "custom_source": {"claimed_official": True,
        "files": [{"path": "same.npz", "sha256": version["descriptor"]["files"][2]["sha256"]}]}})
    claimed = declaration["latest_version"]
    assert claimed["integrity"] == claimed["readability"] == "NOT_CHECKED"
    assert "managed_binding" not in claimed
    with pytest.raises(HTTPException):
        bridge.check(claimed["id"])


def test_shared_source_family_ledger_blocks_cross_module_split(services):
    generation, assets, bridge = services
    manifest, version = linked(services)
    with pytest.raises(HTTPException, match="划分"):
        assets.derive(version["asset_id"], {"parent_version_ids": [version["id"]], "process_kind": "CONVERSION", "split": "TEST"})
    checksum = version["descriptor"]["files"][2]["sha256"]
    with pytest.raises(HTTPException, match="划分"):
        assets.register({"name": "Leak", "split": "TEST", "custom_source": {"files": [{"path": "duplicate.npz", "sha256": checksum}]}})
    assert generation._families()["source-family-legacy"] == "TRAIN"
    assert not list(assets.repository.db.execute("SELECT * FROM family_splits"))
    with pytest.raises(HTTPException, match="source family"):
        bridge.reserve_families({"source-family-legacy": "DEV"})
    dev = published(generation, "dataset-dev", split="DEV")
    with pytest.raises(HTTPException):
        bridge.ensure_published(dev)
    assert assets.list_assets()["total"] == 1


def test_pins_consumers_archival_and_delete_keep_history(services):
    generation, assets, bridge = services
    from types import SimpleNamespace
    released = []
    from contextlib import nullcontext
    bridge.resources = SimpleNamespace(repository=SimpleNamespace(transaction=nullcontext,
        unpin=lambda kind, owner: released.append((kind, owner))))
    manifest, version = linked(services)
    identifier = manifest["id"]
    generation.pin_dataset(identifier, True)
    assert not generation.dataset_deletion_preview(identifier)["can_delete"]
    generation.pin_dataset(identifier, False)
    first = generation.dataset_deletion_preview(identifier)
    reference = {"owner_kind": "EXTERNAL_CONSUMER", "owner_id": "training-job"}
    assets.add_reference(version["id"], reference)
    assert not generation.dataset_deletion_preview(identifier)["can_delete"]
    with pytest.raises(HTTPException):
        generation.delete_dataset(identifier, {"confirm_dataset_id": identifier, "preview_sha256": first["preview_sha256"]})
    assets.remove_reference(version["id"], reference)
    child = assets.derive(version["asset_id"], {"parent_version_ids": [version["id"]], "process_kind": "CONVERSION"})
    assert child["integrity"] == "NOT_CHECKED"
    assert not generation.dataset_deletion_preview(identifier)["can_delete"]
    assets.archive(child["id"], {"archived": True})
    preview = generation.dataset_deletion_preview(identifier)
    assert preview["can_delete"]
    generation.delete_dataset(identifier, {"confirm_dataset_id": identifier, "preview_sha256": preview["preview_sha256"]})
    assert released == [("generation_dataset", identifier)]
    retained = assets.version(version["id"])
    assert retained["availability"] == "MISSING"
    assert retained["last_integrity_check"]["integrity"] == "PASSED"
    assert retained["descriptor"] == version["descriptor"]
    assert generation._families()["source-family-legacy"] == "TRAIN"
    with pytest.raises(HTTPException):
        assets.archive(child["id"], {"archived": False})


def test_publication_registration_failure_retries_without_rewriting_dataset(services, monkeypatch):
    generation, assets, bridge = services
    manifest = published(generation)
    original = assets._insert_version
    def failure(*args, **kwargs):
        raise RuntimeError("temporary registration fault")
    monkeypatch.setattr(assets, "_insert_version", failure)
    with pytest.raises(RuntimeError):
        bridge.ensure_published(manifest)
    assert assets.list_assets()["total"] == 0
    assert read_manifest(generation.dataset_directory(manifest["id"])) == manifest
    monkeypatch.setattr(assets, "_insert_version", original)
    result = bridge.ensure_published(manifest)
    assert bridge.ensure_published(manifest) == result
    assert assets.list_assets()["total"] == 1


def test_http_link_checks_and_verified_download_only(services):
    generation, assets, bridge = services
    manifest = published(generation)
    app = FastAPI()
    mount_data_assets_api(app, assets)
    with TestClient(app) as client:
        spec = {"dataset_id": manifest["id"], "manifest_sha256": manifest["sha256"], "name": "Legacy output"}
        assert client.post("/api/data-assets/from-dataset", json=dict(spec, integrity="PASSED")).status_code == 422
        assert client.post("/api/data-assets/from-dataset", json=dict(spec, manifest_sha256="0" * 64)).status_code == 409
        response = client.post("/api/data-assets/from-dataset", json=spec)
        assert response.status_code == 201, response.text
        asset = response.json()
        assert asset["name"] == "Legacy output"
        assert client.post("/api/data-assets/from-dataset", json=spec).json()["id"] == asset["id"]
        version = asset["latest_version"]
        url = "/api/data-asset-versions/" + version["id"]
        assert client.post(url + "/check-managed").json()["integrity"] == "PASSED"
        response = client.get(url + "/managed-files/episodes/episode-one.npz")
        assert response.status_code == 200
        assert response.content == (generation.dataset_directory(manifest["id"]) / "episodes/episode-one.npz").read_bytes()
        assert client.get(url + "/managed-files/unknown").status_code == 404
        (generation.dataset_directory(manifest["id"]) / "episodes/episode-one.npz").write_bytes(b"broken")
        assert client.get(url + "/managed-files/episodes/episode-one.npz").status_code == 409


def test_active_check_and_consumer_delete_race_are_serialized(services, monkeypatch):
    generation, assets, bridge = services
    manifest, version = linked(services)
    identifier = manifest["id"]
    preview = generation.dataset_deletion_preview(identifier)
    with bridge._checking(identifier):
        assert any(item["kind"] == "active_data_asset_check"
                   for item in generation.dataset_deletion_preview(identifier)["references"])
    original = bridge._inspect
    entered, release, delete_started = threading.Event(), threading.Event(), threading.Event()
    def blocked(*args, **kwargs):
        entered.set()
        assert release.wait(timeout=5)
        return original(*args, **kwargs)
    monkeypatch.setattr(bridge, "_inspect", blocked)
    def remove():
        delete_started.set()
        return generation.delete_dataset(identifier, {"confirm_dataset_id": identifier, "preview_sha256": preview["preview_sha256"]})
    with ThreadPoolExecutor(max_workers=2) as pool:
        checking = pool.submit(bridge.check, version["id"])
        assert entered.wait(timeout=5)
        deletion = pool.submit(remove)
        assert delete_started.wait(timeout=5)
        try:
            # The long scan does not hold generation.lock; deletion promptly
            # rejects the active lease instead of waiting behind array IO.
            with pytest.raises(HTTPException) as refused:
                deletion.result(timeout=1)
            assert refused.value.status_code == 409
            assert (generation.datasets / identifier / "manifest.json").exists()
        finally:
            release.set()
        assert checking.result(timeout=5)["integrity"] == "PASSED"
        assert remove()["status"] == "deleted"
    assert assets.version(version["id"])["current_availability"] == "UNKNOWN"
    assert bridge.check(version["id"])["availability"] == "MISSING"


def test_legacy_registration_reservations_are_adopted_by_shared_ledger(tmp_path, execution_capacity):
    assets = DataAssetService(tmp_path / "assets")
    checksum = "a" * 64
    assets.register({"name": "legacy", "split": "DEV", "custom_source": {"files": [{"path": "data.npz", "sha256": checksum}]}})
    class Manager:
        directory = tmp_path / "generation"
        compute_lock = execution_capacity
    generation = GenerationService(Manager(), lambda: [])
    bridge = PublishedDatasetAssets(assets, generation)
    bridge.start()
    assert generation._families()["file-sha256-" + checksum] == "DEV"
    with pytest.raises(HTTPException):
        bridge.reserve_families({"file-sha256-" + checksum: "TRAIN"})
    assets.close()


def test_disconnected_storage_preserves_evidence_and_blocks_new_consumers(services):
    generation, assets, bridge = services
    _, original = linked(services)
    _, other = linked(services, identifier='other')
    child = assets.derive(original['asset_id'], {'parent_version_ids': [original['id']], 'process_kind': 'CONVERSION'})
    reference = {'owner_kind': 'EXTERNAL_CONSUMER', 'owner_id': 'training'}
    assets.dataset_assets = None
    try:
        unknown = assets.version(original["id"])
        assert unknown["current_availability"] == "UNKNOWN"
        assert unknown["verification_scope"] == "LAST_RECORDED_CHECK"
        assert unknown["integrity"] == unknown["readability"] == "PASSED"
        assert unknown["last_integrity_check"]["integrity"] == "PASSED"
        previous_other = assets.version(other['id'])
        assets.archive(child['id'], {'archived': True})
        assert assets.version(other['id']) == previous_other
        for operation in (
            lambda: assets.add_reference(original['id'], reference),
            lambda: assets.derive(original['asset_id'], {'parent_version_ids': [original['id']], 'process_kind': 'CONVERSION'}),
            lambda: assets.archive(child['id'], {'archived': False}),
        ):
            with pytest.raises(HTTPException, match='存储服务') as unavailable:
                operation()
            assert unavailable.value.status_code == 503
        assert assets.version(child['id'])['archived']
        assert not assets.references(original['id'])['items']
        assert len(assets.asset(original['asset_id'])['versions']) == 2
        assert assets.version(original['id'])['last_integrity_check'] == original['last_integrity_check']
    finally:
        assets.dataset_assets = bridge
    assert assets.version(original["id"])["availability"] == "AVAILABLE"


def test_failed_dataset_cleanup_keeps_legacy_resource_pins(services, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace
    from local_platform.generation_control import dataset_lifecycle as lifecycle
    generation, _, bridge = services
    released = []
    bridge.resources = SimpleNamespace(repository=SimpleNamespace(transaction=nullcontext,
        unpin=lambda *value: released.append(value)))
    manifest, _ = linked(services)
    preview = generation.dataset_deletion_preview(manifest['id'])
    def fail_cleanup(path):
        raise OSError('injected cleanup failure')
    monkeypatch.setattr(lifecycle.shutil, 'rmtree', fail_cleanup)
    with pytest.raises(HTTPException, match='删除未完成'):
        generation.delete_dataset(manifest['id'], {'confirm_dataset_id': manifest['id'],
            'preview_sha256': preview['preview_sha256']})
    assert released == []


@pytest.mark.parametrize('phase', ['asset_sync', 'reference_cleanup'])
def test_dataset_deletion_hook_failure_records_precise_remaining_scope(services, monkeypatch, phase):
    from pathlib import Path
    generation, assets, bridge = services
    manifest, version = linked(services)
    identifier = manifest['id']
    preview = generation.dataset_deletion_preview(identifier)
    released = []
    def failure(*args):
        raise RuntimeError('injected ' + phase + ' failure')
    monkeypatch.setattr(bridge, 'release_deleted_references', lambda key: released.append(key))
    monkeypatch.setattr(bridge, 'after_deleted' if phase == 'asset_sync' else 'release_deleted_references', failure)
    message = '数据仍保留' if phase == 'asset_sync' else '数据文件已删除'
    with pytest.raises(HTTPException, match=message):
        generation.delete_dataset(identifier, {'confirm_dataset_id':identifier, 'preview_sha256':preview['preview_sha256']})
    record = json.loads((generation.root/'dataset-deletions'/f'{identifier}.json').read_text())
    assert record['status'] == phase + '_failed' and record['phase'] == phase
    assert record['data_removed'] is (phase == 'reference_cleanup')
    recovery = Path(record['recovery_directory'])
    assert recovery.parent == generation.datasets
    assert recovery.exists() is (phase == 'asset_sync')
    if phase == 'asset_sync':
        assert read_manifest(recovery)['sha256'] == manifest['sha256']
    assert released == []
    assert generation._families()['source-family-legacy'] == 'TRAIN'
    assert assets.version(version['id'])['descriptor'] == version['descriptor']
