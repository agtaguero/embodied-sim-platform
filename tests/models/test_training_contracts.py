"""Reject unsafe or semantically incompatible training inputs before optimization."""
from contextlib import nullcontext
import json
from zipfile import ZipFile, ZipInfo

import pytest
from pydantic import ValidationError

from local_platform.training.archive import extract, inventory
from local_platform.training.contracts import TrainingRequest
from local_platform.training.parameters import parameters


def request():
    return {"dataset_id": "dataset-test", "export_id": "export-" + "a" * 32,
            "observation_keys": ["observation.joints"]}


def archive(tmp_path, *, split="TRAIN", extra=None):
    report = {"schema_version": "local-lerobot-export.v1", "verified": True, "lerobot_version": "0.4.4",
              "codebase_version": "v3.0", "action_conversion": "none", "episodes": 1, "frames": 2,
              "dataset_sha256": "a" * 64,
              "episode_provenance": [{"metadata": {"split": split, "profile": {
                  "robot_id": "Panda", "control_mode": "joint", "command_fields": {"position": {"units": "rad"}}}}}],
              "features": {"observation.joints": {"dtype": "float32", "shape": [2]},
                           "observation.images.rgb": {"dtype": "image", "shape": [8, 8, 3]},
                           "privileged_state.sim": {"dtype": "float64", "shape": [4]},
                           "next.observation.joints": {"dtype": "float32", "shape": [2]},
                           "action": {"dtype": "float32", "shape": [2]}},
              "mapping": {"action": {"key": "command__joint", "offset": 0, "source_dtype": "float32"}}}
    path = tmp_path / "dataset.zip"
    with ZipFile(path, "w") as zipped:
        zipped.writestr("provenance/export.json", json.dumps(report))
        zipped.writestr("meta/info.json", json.dumps({"codebase_version": "v3.0"}))
        if extra:
            zipped.writestr(*extra)
    return path


@pytest.mark.parametrize("changes", [
    {"steps": 0}, {"steps": True}, {"steps": 1001}, {"seed": -1}, {"learning_rate": float("nan")},
    {"learning_rate": .2}, {"observation_keys": ["privileged_state.sim"]},
    {"observation_keys": ["next.observation.joints"]}, {"observation_keys": ["observation.images.rgb"]},
    {"observation_keys": ["observation.joints", "observation.joints"]}, {"action_key": "native.rewards"},
    {"gpu": 0}, {"export_id": "../../private"},
])
def test_api_and_worker_both_reject_invalid_training_parameters(changes):
    with pytest.raises((ValueError, ValidationError)):
        TrainingRequest.model_validate(request() | changes)
    with pytest.raises(ValueError):
        parameters(request() | changes)


def test_valid_defaults_are_identical_at_api_and_worker():
    assert TrainingRequest.model_validate(request()).model_dump() == parameters(request())


def test_archive_selects_only_current_numeric_policy_fields(tmp_path):
    path = archive(tmp_path)
    result = inventory(path)
    assert result["observation_keys"] == ["observation.joints"]
    assert result["action_keys"] == ["action"]
    extract(path, tmp_path / "output")
    assert (tmp_path / "output/meta/info.json").is_file()


@pytest.mark.parametrize("split", ["VALIDATION", "TEST", "train"])
def test_evaluation_splits_cannot_train(tmp_path, split):
    with pytest.raises(ValueError, match="TRAIN"):
        inventory(archive(tmp_path, split=split))


@pytest.mark.parametrize("name", ["../escape", "/absolute", "x\\escape", "provenance/export.json"])
def test_archive_rejects_unsafe_or_duplicate_paths_before_extract(tmp_path, name):
    with pytest.warns(UserWarning) if name == "provenance/export.json" else nullcontext():
        path = archive(tmp_path, extra=(name, "bad"))
    with pytest.raises(ValueError):
        extract(path, tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_archive_rejects_symbolic_link(tmp_path):
    link = ZipInfo("alias")
    link.external_attr = 0o120777 << 16
    with pytest.raises(ValueError):
        inventory(archive(tmp_path, extra=(link, "target")))


def test_training_result_only_exposes_named_published_files(monkeypatch):
    from types import SimpleNamespace
    from local_platform.training.api import TrainingService
    spec = {"payload": {"invocation": {"request": {"training": request(), "input_identity": {"sha256": "input"}}}},
            "requirements": {}, "image_digest": "image", "profile_sha256": "profile"}
    rows = [{"path": name, "sha256": "sha-" + name, "size_bytes": 4, "version_id": "version-" + name}
            for name in ["model/checkpoint.pt", "model/report.json", "worker.log", "response.json"]]
    calls = []
    def resolve(project, ref, *, candidate):
        calls.append((project, ref, candidate))
        return {"files": rows}
    runner = SimpleNamespace(executor=SimpleNamespace(artifacts=SimpleNamespace(resolve=resolve)))
    verified = SimpleNamespace(attempt={"result": {"artifact_ref": "fixed-ref"}}, json=lambda *_: {"steps": 1})
    service = TrainingService(None)
    detail = {"task_id": "id", "status": "SUCCEEDED", "current_attempt_id": "attempt"}
    monkeypatch.setattr(service, "_task", lambda _: (runner, detail, spec))
    monkeypatch.setattr(service, "_result", lambda *_, **kw: nullcontext(verified))
    result = service.get("id")
    assert {row["name"] for row in result["files"]} == {"checkpoint.pt", "report.json", "worker.log"}
    assert result["report"] == {"steps": 1} and calls == [("default", "fixed-ref", None)]
    detail.update(status="FAILED", failure_diagnostic={"artifact_ref": "fixed-ref"})
    result = service.get("id")
    assert "report" not in result and [row["name"] for row in result["files"]] == ["worker.log"]
    assert calls[-1] == ("default", "fixed-ref", "attempt")
