"""Training scratch must stay outside publishable attempt outputs, even after SIGKILL."""
import multiprocessing
import os
from pathlib import Path
import signal
import sys
import tempfile
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.artifacts import seal_outputs
from local_platform.data_assets.dataset import file_digest
from local_platform.training import worker
from tests.models.test_training_contracts import archive, request


def invocation(tmp_path):
    path = archive(tmp_path)
    return {"archive": str(path), "output": str(tmp_path / "attempt/model"), "training": request(),
            "input_identity": {"dataset_id": request()["dataset_id"], "export_id": request()["export_id"],
                               "dataset_sha256": "a" * 64, "sha256": file_digest(path), "size_bytes": path.stat().st_size}}


def scratch_root(tmp_path, monkeypatch):
    root = tmp_path / "pod-scratch"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    (tmp_path / "attempt").mkdir()
    return root


def test_partial_extract_failure_leaves_no_publishable_input(tmp_path, monkeypatch):
    root = scratch_root(tmp_path, monkeypatch)
    spec = invocation(tmp_path)
    def fail_extract(_archive, destination):
        destination.mkdir()
        (destination / "partial-input").write_bytes(b"x" * 8192)
        raise OSError("extract failed halfway")
    monkeypatch.setattr(worker, "extract", fail_extract)
    with pytest.raises(OSError, match="halfway"):
        worker.train(spec)
    assert not list(Path(spec["output"]).rglob("*"))
    assert not list(root.iterdir())


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGKILL])
@pytest.mark.parametrize("phase", ["extract", "reader"])
def test_killed_training_does_not_seal_dataset_or_cache(tmp_path, monkeypatch, signum, phase):
    root = scratch_root(tmp_path, monkeypatch)
    spec = invocation(tmp_path)
    context = multiprocessing.get_context("fork")
    receive, send = context.Pipe(duplex=False)
    def blocked_extract(_archive, destination):
        destination.mkdir()
        (destination / "partial-input").write_bytes(b"x" * 8192)
        send.send(str(destination))
        signal.pause()
    if phase == "extract":
        monkeypatch.setattr(worker, "extract", blocked_extract)
    else:
        from local_platform.generation import lerobot_export
        def blocked_reader():
            cache = Path(os.environ["HF_DATASETS_CACHE"])
            cache.mkdir(parents=True)
            (cache / "reader-intermediate").write_bytes(b"x" * 8192)
            send.send(str(cache))
            signal.pause()
        monkeypatch.setattr(lerobot_export, "official_reader", blocked_reader)
        monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(
            nn=SimpleNamespace(), set_num_threads=lambda _: None, manual_seed=lambda _: None))
    process = context.Process(target=worker.train, args=(spec,))
    process.start()
    try:
        assert receive.poll(10), "training did not start extraction"
        unpacked = Path(receive.recv())
        os.kill(process.pid, signum)
        process.join(10)
        assert process.exitcode == -signum
        assert unpacked.is_relative_to(root)
        assert not unpacked.is_relative_to(tmp_path / "attempt")
        attempt = tmp_path / "attempt"
        (attempt / "worker.log").write_text("cancelled or terminated during extraction\n")
        manifest = seal_outputs(attempt, {"scope": "training", "run_id": "test", "attempt_id": "attempt", "pod_uid": "pod", "fencing_token": 1}, max_bytes=4096)
        assert [row["path"] for row in manifest["files"]] == ["worker.log"]
    finally:
        if process.is_alive():
            process.kill()
            process.join(10)
        receive.close()
        send.close()


@pytest.mark.parametrize("failure", [OSError, InterruptedError])
def test_reader_failure_cleans_scratch_and_restores_environment(tmp_path, monkeypatch, failure):
    root = scratch_root(tmp_path, monkeypatch)
    path = archive(tmp_path)
    output = tmp_path / "attempt/model"
    output.mkdir()
    monkeypatch.setenv("HF_HOME", "previous-hf-home")
    monkeypatch.delenv("HF_DATASETS_CACHE", raising=False)
    with pytest.raises(failure, match="reader stopped"):
        with worker._training_scratch(path, output) as unpacked:
            assert (unpacked / "meta/info.json").is_file()
            cache = Path(os.environ["HF_DATASETS_CACHE"])
            assert cache.is_relative_to(root)
            cache.mkdir(parents=True)
            (cache / "intermediate").write_bytes(b"x" * 8192)
            raise failure("reader stopped")
    assert not list(root.iterdir())
    assert not list(output.rglob("*"))
    assert os.environ["HF_HOME"] == "previous-hf-home"
    assert "HF_DATASETS_CACHE" not in os.environ


def test_misconfigured_temporary_root_inside_attempt_is_rejected(tmp_path, monkeypatch):
    attempt = tmp_path / "attempt"
    attempt.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(attempt))
    spec = invocation(tmp_path)
    with pytest.raises(ValueError, match="outside the attempt"):
        worker.train(spec)
    assert list(attempt.iterdir()) == [Path(spec["output"])]
    assert not list(Path(spec["output"]).iterdir())
