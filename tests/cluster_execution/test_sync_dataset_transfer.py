"""Synchronous API callers must publish the inspection from their own import."""

from contextlib import nullcontext
from copy import deepcopy
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.cluster_execution import runner
from local_platform.data_assets.dataset import export_dataset
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.generation_control.api import mount_generation_api
from local_platform.generation_control.service import GenerationService
from .cpu_dataset_transfer import sample_dataset, worker
from .test_dataset_transfer import cpu_profile, import_attempt


@pytest.mark.parametrize(("key", "fault"), [
    (None, None), ("repeat", None), ("repeat", "before_publish"), ("repeat", "wrong_run"),
    ("repeat", "wrong_logical"), ("repeat", "wrong_dataset"), ("repeat", "lost_receipt"),
])
def test_synchronous_import_uses_own_inspection(tmp_path, monkeypatch, key, fault):
    profile = cpu_profile()
    cluster = SimpleNamespace(profile_for=lambda *args, **kwargs: profile)
    service = GenerationService(SimpleNamespace(directory=tmp_path / "api", cluster_execution=cluster), list)
    assets = PublishedDatasetAssets(SimpleNamespace(), service)
    assets.reserve_families = Mock()
    assets.ensure_published = Mock(side_effect=lambda manifest, *, receipt: receipt)
    logical = "import-" + sha256(("sync-import:" + key).encode()).hexdigest() if key else None
    runs = []

    def run(scope, run_id, handler, invocation, *, inputs, profile, cancelled):
        assert scope == "dataset_import" and handler == "dataset.import_inspected"
        request = invocation["request"]
        assert request["import_id"] == run_id and run_id not in runs
        assert request.get("logical_import_id") == logical
        runs.append(run_id)
        output, result, sealed = worker(tmp_path / run_id, handler, invocation, inputs)
        assert result["value"]["manifest"]["id"] == service._import_dataset_id(logical or run_id)
        attempt = import_attempt(profile, run_id, handler, deepcopy(invocation), result)
        if len(runs) == 1:
            if fault == "before_publish":
                raise ValueError("interrupted before publication")
            if fault == "wrong_run":
                attempt["run_id"] = "import-" + "e" * 20
            if fault == "wrong_logical":
                attempt["envelope"]["payload"]["invocation"]["request"]["logical_import_id"] = "import-" + "c" * 64
            if fault == "wrong_dataset":
                result["value"]["manifest"]["id"] = "dataset-other"
        handle = Mock(spec=runner.RemoteHandle)
        handle.ownership_guard.side_effect = nullcontext
        handle.executor = SimpleNamespace(artifacts=SimpleNamespace(domain_files=None))
        return runner.VerifiedRemoteResult(handle, attempt, result, output, sealed)

    dispatch = Mock(side_effect=run)
    monkeypatch.setattr(runner, "RemoteWorkerRunner", lambda _: SimpleNamespace(run=dispatch))
    archive = tmp_path / "test.zip"
    export_dataset(sample_dataset(tmp_path), archive)
    app = FastAPI()
    mount_generation_api(app, service)
    headers = {"Content-Type": "application/zip"}
    if key:
        headers["Idempotency-Key"] = key
    with TestClient(app) as client:
        url = "/api/datasets/import"
        if fault:
            with monkeypatch.context() as interrupted:
                if fault == "lost_receipt":
                    write = service.records.write

                    def lose_receipt(path, record):
                        if Path(path).parent.name == "keys":
                            raise OSError("interrupted after publication")
                        return write(path, record)

                    interrupted.setattr(service.records, "write", lose_receipt)
                rejected = client.post(url, content=archive.read_bytes(), headers=headers)
                assert rejected.status_code == 422
                published = fault == "lost_receipt"
                assert assets.ensure_published.call_count == int(published)
                assert len(list(service.datasets.iterdir())) == int(published)
        response = client.post(url, content=archive.read_bytes(), headers=headers)
        assert response.status_code == 201, response.text
        dataset = response.json()
        assert dataset["id"] == service._import_dataset_id(logical or runs[-1])
        assert dataset["data_asset_binding"]["profile_sha256"] == profile.sha256
        assert service.dataset(dataset["id"])["sha256"] == dataset["sha256"]
        if key:
            repeated = client.post(url, content=archive.read_bytes(), headers=headers)
            assert repeated.status_code == 201 and repeated.json()["id"] == dataset["id"]
            assert client.post(url, content=b"changed", headers=headers).status_code == 409
    assert dispatch.call_count == (1 if fault in (None, "lost_receipt") else 2)
    assert set(service.datasets.iterdir()) == {service.datasets / dataset["id"]}
    assets.ensure_published.assert_called_once()


@pytest.mark.parametrize("override", [
    {"logical_import_id": "import-bad"}, {"logical_import_id": 1},
    {"import_id": "import-" + "a" * 64}, {"initial_preview": True},
    {"operation": "import"}, {"logical_import_id": "import-" + "A" * 64},
])
def test_invalid_retry_identity_cannot_reach_the_zip_reader(tmp_path, override):
    from local_platform.cluster_pod.dataset_transfer import transfer

    request = dict(operation="import_inspected", output=str(tmp_path / "out"), archive="absent",
                   import_id="import-" + "b" * 20, logical_import_id="import-" + "a" * 64,
                   families={}, aliases={}, inspection_sha256="e" * 64)
    request.update(override)
    if request["operation"] == "import":
        del request["inspection_sha256"]
    with pytest.raises(ValueError, match="Invalid dataset import contract|Invalid keyed inspection identity"):
        transfer(request)
    assert not (tmp_path / "out").exists()


def test_inspection_readback_rejects_a_changed_logical_dataset(tmp_path):
    from local_platform.data_assets.dataset_inspection import code_identity

    profile = cpu_profile()
    cluster = SimpleNamespace(profile_for=lambda *args, **kwargs: profile)
    service = GenerationService(SimpleNamespace(directory=tmp_path / "api", cluster_execution=cluster), list)
    assets = PublishedDatasetAssets(SimpleNamespace(), service)
    logical, physical = "import-" + "1" * 64, "import-" + "a" * 20
    manifest = {"id": service._import_dataset_id(logical)}
    request = dict(operation="import_inspected", logical_import_id=logical, import_id=physical,
                   inspection_sha256=code_identity())
    result = {"value": {"manifest": manifest, "inspection_sha256": "e" * 64}}
    attempt = import_attempt(profile, physical, "dataset.import_inspected", {"request": request}, result)
    verified = SimpleNamespace(attempt=attempt, result=result, assert_current=Mock(),
                               file_row=lambda _: {"sha256": "e" * 64})
    assert assets.import_inspection_receipt(verified, manifest)["attempt_id"] == attempt["attempt_id"]
    request["logical_import_id"] = "import-" + "2" * 64
    with pytest.raises(ValueError, match="logical dataset"):
        assets.import_inspection_receipt(verified, manifest)
    request.update(logical_import_id=logical, import_id="import-" + "b" * 20)
    with pytest.raises(ValueError, match="frozen work"):
        assets.import_inspection_receipt(verified, manifest)
