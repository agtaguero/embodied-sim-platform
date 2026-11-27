"""Exercise bounded training summaries using real API-role ledger and S3 versions."""
from copy import deepcopy
from unittest.mock import Mock

import pytest

from local_platform.cluster_execution.models import AttemptFenced
from local_platform.cluster_execution.ledger.task_repository import TaskRepository
from local_platform.execution_errors import VersionReadUnavailable
from local_platform.training.api import TrainingService
from local_platform.training.results import PublishedTrainingResult
from tests.control_plane import test_postgres_worker_objects as lifecycle

objects = lifecycle.objects
api_db = lifecycle.api_db
base_rig = lifecycle.base_rig


@pytest.mark.parametrize("failed", [False, True])
def test_only_bounded_report_is_read_from_current_verified_publication(
    objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch, failed
):
    def check(runner, detail):
        attempt = runner.executor.store.get(detail["current_attempt_id"])
        storage = runner.executor.artifacts.objects
        original = storage.exact
        calls = []
        def read(key, version, size, checksum, **kw):
            calls.append((key, version, size))
            return original(key, version, size, checksum, **kw)
        with monkeypatch.context() as scope:
            scope.setattr(storage, "exact", read)
            scope.setattr(runner, "verify", Mock(side_effect=AssertionError("poll must not verify every file")))
            with PublishedTrainingResult(runner, detail, attempt, failure=failed) as summary:
                assert summary.json("model/report.json", 1024**2) == {"steps": 3}
                report = next(row for row in summary.manifest["files"] if row["path"] == "model/report.json")
                checkpoint = next(row for row in summary.manifest["files"] if row["path"] == "model/checkpoint.pt")
                assert calls == [(report["object_key"], report["version_id"], report["size_bytes"])]
                with pytest.raises(ValueError, match="budget"):
                    summary.json("model/checkpoint.pt", 8 * 1024**2)
                assert len(calls) == 1 and checkpoint["size_bytes"] > 1024**2

            # No partially published files or reports may escape after a late version-read error.
            service = TrainingService(None)
            spec = {"payload": {"invocation": {"request": {"training": {}, "input_identity": {}}}},
                    "requirements": {}, "image_digest": "image", "profile_sha256": "profile"}
            scope.setattr(service, "_task", lambda _: (runner, detail, spec))
            good = service.get(detail["task_id"])
            assert "result_error" not in good
            assert {row["name"] for row in good["files"]} == ({"worker.log"} if failed else {
                "worker.log", "checkpoint.pt", "report.json"})
            if not failed:
                scope.setattr(storage, "exact", Mock(side_effect=VersionReadUnavailable("private storage endpoint")))
                bad = service.get(detail["task_id"])
                assert bad["status"] == "SUCCEEDED" and bad["revision"] == detail["revision"]
                assert bad["result_error"] and "private" not in bad["result_error"]
                assert not {"files", "report", "artifact_ref"} & bad.keys()

            stale = deepcopy(detail)
            stale["revision"] -= 1
            with pytest.raises(AttemptFenced):
                PublishedTrainingResult(runner, stale, attempt, failure=failed)
            other = deepcopy(attempt)
            other["fencing_token"] += 1
            with pytest.raises(AttemptFenced):
                PublishedTrainingResult(runner, detail, other, failure=failed)
            # Cancellation/retry can arrive after the bounded report read. The final
            # check must suppress all links even if the completion snapshot looked valid.
            with monkeypatch.context() as changed:
                original_get = TaskRepository.get
                def cancelled_task(repository, *args, **kw):
                    return {**original_get(repository, *args, **kw), "desired_state": "CANCEL"}
                summary = PublishedTrainingResult(runner, detail, attempt, failure=failed)
                changed.setattr(TaskRepository, "get", cancelled_task)
                with pytest.raises(AttemptFenced):
                    summary.__exit__(None, None, None)
                assert "files" not in service.get(detail["task_id"])
            with monkeypatch.context() as changed:
                original_get = runner.executor.store.get
                changed.setattr(runner.executor.store, "get", lambda *a, **kw: {
                    **original_get(*a, **kw), "cancelled_at": "cancelled-after-completion"})
                with pytest.raises(AttemptFenced):
                    PublishedTrainingResult(runner, detail, attempt, failure=failed)
            original_resolve = runner.executor.artifacts.resolve
            def wrong_manifest(*args, **kw):
                return {**original_resolve(*args, **kw), "sha256": "0" * 64}
            scope.setattr(runner.executor.artifacts, "resolve", wrong_manifest)
            with pytest.raises(ValueError, match="发布"):
                PublishedTrainingResult(runner, detail, attempt, failure=failed)

    lifecycle.exercise_object_worker(objects, postgres_credentials, api_db, base_rig, tmp_path, monkeypatch,
        cancel=False, failed=failed, large=False, check_reader=check,
        extra_outputs={"model/report.json": b'{"steps":3}', "model/checkpoint.pt": b"x" * (1024**2 + 1),
                       "worker.log": b"training finished"})
