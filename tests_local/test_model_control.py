import copy
import hashlib
import json
from pathlib import Path

import pytest

from local_platform import model_control as module
from local_platform.model_control import ModelControl, validate_training_artifacts
from local_platform.server import Manager


CONFIG = dict(name="native training regression", iterations=6, population=12,
              episodes_per_candidate=1, seed=42, max_wall_seconds=30, max_env_steps=50000)


def control_at(path):
    path.mkdir()
    return ModelControl(path, Manager.terminate)


@pytest.fixture(scope="module")
def trained_job(tmp_path_factory):
    """One real environment + optimizer + validator run supplies all integrity cases."""
    directory = tmp_path_factory.mktemp("registered-native-training")
    control = ModelControl(directory, Manager.terminate)
    job = control.submit_training(CONFIG)
    try:
        control.execute(job["id"])
        completed = control.training(job["id"])
        assert completed["status"] == "succeeded"
        yield control, completed, directory / "training" / job["id"]
    finally:
        control.close()


def test_native_training_publishes_exact_reported_weights_and_runtime(trained_job):
    control, job, folder = trained_job
    model = control.model(job["model_id"])
    assert model["status"] == "READY"
    assert model["weights_sha256"] == job["report"]["weights_sha256"]
    assert model["training"]["report_sha256"] == module.digest(job["report"])
    assert model["training"]["execution_binding"] == job["execution_binding"]
    assert job["execution_binding"]["runtime"]["versions"]["mujoco"]
    assert job["report"]["actual_transitions"] > 0
    assert job["report"]["parameter_updates"] > 0
    ready = json.loads((folder / "ready-private.json").read_text())
    assert ready["pid"] != job["report"]["trainer_pid"]
    assert job["report"]["shard"]["session_id"] == job["id"]
    assert not control.processes


@pytest.mark.parametrize("cancel_boundary", ["validation_complete", "publication_complete"])
def test_cancellation_and_checkpoint_publication_have_one_commit_boundary(tmp_path, monkeypatch, cancel_boundary):
    control = control_at(tmp_path / "control")
    job = control.submit_training(CONFIG)
    if cancel_boundary == "validation_complete":
        original = module.bounded_json

        def cancel_after_validation(path, *args, **kwargs):
            report = original(path, *args, **kwargs)
            if Path(path).name == "validation.json":
                # This is the former gap: a valid checkpoint exists, publication has not committed.
                assert control.cancel(job["id"])["status"] == "cancelled"
            return report

        monkeypatch.setattr(module, "bounded_json", cancel_after_validation)
    else:
        original = control.register

        def cancel_after_register(*args, **kwargs):
            model = original(*args, **kwargs)
            # Formerly this returned cancelled while leaving a usable READY model.
            assert control.cancel(job["id"])["status"] == "succeeded"
            return model

        monkeypatch.setattr(control, "register", cancel_after_register)
    try:
        if cancel_boundary == "validation_complete":
            with pytest.raises(RuntimeError, match="训练已停止"):
                control.execute(job["id"])
            assert control.training(job["id"])["status"] == "cancelled"
            assert [model["status"] for model in control.list()] == ["REJECTED"]
        else:
            control.execute(job["id"])
            completed = control.training(job["id"])
            assert completed["status"] == "succeeded"
            assert control.model(completed["model_id"])["status"] == "READY"
        assert not control.processes
    finally:
        control.close()


@pytest.mark.parametrize("corruption", ["weights", "configuration", "task", "job", "seeds", "no_transitions"])
def test_corrupt_native_training_artifacts_are_rejected(trained_job, corruption):
    _, job, folder = trained_job
    report = copy.deepcopy(job["report"])
    weights = (folder / "weights.safetensors").read_bytes()
    if corruption == "weights":
        # Still a valid safetensors checkpoint, but unrelated to this native training run.
        import numpy as np
        from safetensors.numpy import save
        weights = save({"W": np.zeros((1, 4), dtype=np.float32), "b": np.zeros(1, dtype=np.float32)})
        assert hashlib.sha256(weights).hexdigest() != report["weights_sha256"]
    elif corruption == "configuration":
        report["population"] += 1
    elif corruption == "task":
        report["task_id"] = "HalfCheetah-v5"
    elif corruption == "job":
        report["shard"]["session_id"] = "another-training-job"
    elif corruption == "seeds":
        report["training_seeds"][0] = 100000
    else:
        report["actual_transitions"] = 0
    with pytest.raises(RuntimeError):
        validate_training_artifacts(job, report, weights, folder)


@pytest.mark.parametrize("change", ["code", "package", "configuration"])
def test_queued_training_rejects_changed_binding_before_start(tmp_path, monkeypatch, change):
    control = control_at(tmp_path / "control")
    job = control.submit_training(CONFIG)
    fixed = copy.deepcopy(job["execution_binding"])
    if change == "configuration":
        job["seed"] += 1
        control._save("training_jobs", job)
    else:
        identity = copy.deepcopy(fixed["runtime"])
        if change == "code":
            identity["code_sha256"] = "changed"
        else:
            identity["versions"]["mujoco"] = "changed"
        monkeypatch.setattr(module, "training_runtime_identity", lambda python: identity)
    monkeypatch.setattr(module.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("changed binding started a child"))
    try:
        with pytest.raises(RuntimeError, match="冻结训练"):
            control.execute(job["id"])
        assert control.training(job["id"])["execution_binding"] == fixed
        assert not control.processes
    finally:
        control.close()
