"""Admission budgets and unavailable outputs must not obstruct task lifecycle reads."""
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import HTTPException
import pytest

from local_platform.cluster_execution.api import TaskCommand, invoke
from local_platform.cluster_execution.artifacts import file_identity
from local_platform.generation.exports import DatasetExportMixin
from local_platform.training.api import TrainingService
from local_platform.training.archive import MAX_ARCHIVE_BYTES, inventory
from local_platform.training.contracts import TrainingRequest
from tests.models.test_training_contracts import archive, request


def source_fixture(tmp_path):
    path = archive(tmp_path)
    identity = file_identity(path)
    metadata = {"dataset_id": "dataset-test", "dataset_sha256": "a" * 64,
                "format": "lerobot_v3", "size_bytes": identity["size_bytes"]}
    row = {**identity, "artifact_id": "00000000-0000-0000-0000-000000000001", "revision": 1, "file_path": "dataset.zip"}
    entry = {**identity, "path": "dataset.zip", "version_id": "fixed-version"}
    files = SimpleNamespace(name=lambda p: str(p), lookup=Mock(return_value=[row]),
                            store=SimpleNamespace(resolve=Mock(return_value={"files": [entry]})),
                            hydrate=Mock(return_value=[path]))
    generation = SimpleNamespace(training_export_metadata=Mock(return_value=(path, metadata)), domain_files=files)
    return TrainingService(generation), metadata, row, entry, files


@pytest.mark.parametrize("change", ["format", "dataset", "huge", "missing", "sha", "size", "binding"])
def test_invalid_export_rejected_before_archive_download(tmp_path, change):
    service, metadata, row, entry, files = source_fixture(tmp_path)
    if change == "format":
        metadata["format"] = "robomimic_hdf5"
    elif change == "dataset":
        metadata["dataset_id"] = "dataset-other"
    elif change == "huge":
        metadata["size_bytes"] = 400 * 1024**2
    elif change == "missing":
        files.store.resolve.return_value["files"] = []
    elif change == "sha":
        entry["sha256"] = "b" * 64
    elif change == "size":
        entry["size_bytes"] += 1
    else:
        row["size_bytes"] += 1
    with pytest.raises(HTTPException) as error:
        invoke(service.source, "dataset-test", "export-" + "a" * 32)
    assert error.value.status_code == 422
    files.hydrate.assert_not_called()


def test_valid_export_hydrates_only_after_exact_metadata_match(tmp_path):
    service, _, _, _, files = source_fixture(tmp_path)
    path, info, fixed = service.source("dataset-test", "export-" + "a" * 32)
    files.hydrate.assert_called_once_with(path, max_bytes=MAX_ARCHIVE_BYTES)
    assert fixed["version_id"] == "fixed-version" and fixed["sha256"] == file_identity(path)["sha256"]
    assert info["observation_keys"] == ["observation.joints"]


def test_export_metadata_reader_never_hydrates_archive(tmp_path):
    exports = tmp_path / "exports"
    exports.mkdir()
    metadata = {"format": "lerobot_v3", "size_bytes": 400 * 1024**2}
    files = SimpleNamespace(hydrate=Mock(side_effect=AssertionError("archive hydration forbidden")))
    service = SimpleNamespace(root=tmp_path, domain_files=files,
                              records=SimpleNamespace(exists=lambda p: True, read=lambda p: metadata))
    path, actual = DatasetExportMixin.training_export_metadata(service, "export-" + "a" * 32)
    assert path.suffix == ".zip" and actual == metadata and not path.exists()
    files.hydrate.assert_not_called()


def test_width_budget_precedes_reservation_and_freezing(tmp_path, monkeypatch):
    service = TrainingService(None)
    path = archive(tmp_path)
    source = inventory(path)
    source["observation_keys"] = ["observation.a", "observation.b", "observation.c"]
    source["report"]["features"] = {key: {"shape": [256]} for key in source["observation_keys"]}
    profile = SimpleNamespace(resources=SimpleNamespace(gpu_count=0, to_dict=lambda: {}), image="image", sha256="profile")
    store = SimpleNamespace(unit_of_work=lambda **kw: nullcontext(),
                            db=SimpleNamespace(execute=Mock(return_value=SimpleNamespace(fetchone=lambda: None))))
    runner = SimpleNamespace(executor=SimpleNamespace(store=store, resolve_profile=lambda *_: profile),
                             freeze_object_request=Mock(side_effect=AssertionError("must not freeze")))
    monkeypatch.setattr(service, "runner", lambda: runner)
    monkeypatch.setattr(service, "source", lambda *_: (path, source, {}))
    options = service.options("dataset-test", request()["export_id"])
    assert options["max_observation_width"] == 512 and options["observation_widths"] == {
        "observation.a": 256, "observation.b": 256, "observation.c": 256}
    with pytest.raises(HTTPException) as error:
        invoke(service.submit, TrainingRequest.model_validate(request() | {"observation_keys": source["observation_keys"]}), "wide")
    assert error.value.status_code == 422 and "512" in error.value.detail
    runner.freeze_object_request.assert_not_called()
    assert store.db.execute.call_count == 1  # Replay lookup only; no reservation or accepted task.


@pytest.mark.parametrize("split", [False, True])
def test_cancel_uses_actual_controller_topology(monkeypatch, split):
    store = SimpleNamespace(request_cancel=Mock(return_value={"status": "CANCELLING"}))
    runner = SimpleNamespace(executor=SimpleNamespace(store=store, reads_published_only=split))
    service = TrainingService(None)
    monkeypatch.setattr(service, "_task", lambda _: (runner, {}, {}))
    assert service.cancel("task", TaskCommand(expected_revision=3), "cancel")["status"] == "CANCELLING"
    assert store.request_cancel.call_args.kwargs == {
        "project": "default", "actor": "team", "key": "cancel", "expected_revision": 3, "orchestrated_stop": split}


def test_broken_artifact_keeps_other_tasks_and_cancel_revision(monkeypatch):
    store = SimpleNamespace(unit_of_work=lambda **kw: nullcontext(), db=SimpleNamespace(
        execute=lambda *_: SimpleNamespace(fetchall=lambda: [{"id": "done"}, {"id": "running"}]),
    ), request_cancel=Mock(return_value={"status": "CANCELLING"}))
    runner = SimpleNamespace(executor=SimpleNamespace(store=store, reads_published_only=True))
    service = TrainingService(None)
    spec = {"payload": {"invocation": {"request": {"training": request(), "input_identity": {}}}},
            "requirements": {}, "image_digest": "image", "profile_sha256": "profile"}
    def task(task_id):
        return runner, {"task_id": task_id, "revision": 7, "status": "SUCCEEDED" if task_id == "done" else "RUNNING"}, spec
    monkeypatch.setattr(service, "_task", task)
    monkeypatch.setattr(service, "runner", lambda: runner)
    monkeypatch.setattr(service, "_result", Mock(side_effect=OSError("private credential/path must stay private")))
    rows = service.recent("dataset-test")["items"]
    assert rows[0]["status"] == "SUCCEEDED" and rows[0]["revision"] == 7 and rows[0]["result_error"]
    assert "private" not in rows[0]["result_error"] and "files" not in rows[0] and "report" not in rows[0]
    assert rows[1]["status"] == "RUNNING" and "result_error" not in rows[1]
    service.cancel("running", TaskCommand(expected_revision=rows[1]["revision"]), "cancel")
    assert store.request_cancel.call_args.kwargs["expected_revision"] == 7


def test_download_still_requires_complete_verification(monkeypatch):
    attempt = {"attempt_id": "attempt", "fencing_token": 1}
    runner = SimpleNamespace(configuration=SimpleNamespace(), executor=SimpleNamespace(
        store=SimpleNamespace(get=lambda _: attempt)), verify=Mock(side_effect=ValueError("checkpoint corrupt")))
    service = TrainingService(None)
    detail = {"status": "SUCCEEDED", "desired_state": "RUN", "current_attempt_id": "attempt"}
    monkeypatch.setattr(service, "_task", lambda _: (runner, detail, {}))
    with pytest.raises(ValueError, match="checkpoint corrupt"):
        service.download("task", "checkpoint.pt")
    runner.verify.assert_called_once()
