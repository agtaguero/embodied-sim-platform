"""Small integrity fixtures exercise guards; none are actual VLA models or scores."""
from local_platform.vla.installation_catalog import catalog as installation_catalog
import hashlib
import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.vla import artifacts, control, policy
from local_platform.vla.artifacts import digest, file_sha256
from local_platform.integration.native_profile import OBSERVATIONS


@pytest.fixture
def fixture_policy(tmp_path, monkeypatch):
    directory = tmp_path / ".local-data/vla-fixtures"
    directory.mkdir(parents=True)
    fixture = directory / "libero10-task0-init0.npz"
    observation = {name: np.zeros(shape, dtype=dtype) for name, (dtype, shape) in OBSERVATIONS.items()}
    observation["robot0_eef_quat"][-1] = 1.
    np.savez(fixture, **observation)
    metadata_path = fixture.with_suffix(".json")
    metadata = {"instruction": "original frozen instruction", "task_id": "frozen-native-task", "sha256": file_sha256(fixture)}
    metadata_path.write_text(json.dumps(metadata))
    monkeypatch.setattr(policy, "ROOT", tmp_path)
    forwards, resets = [], []
    # Bypass checkpoint construction deliberately: these guards must reject
    # changes before calling any adapter. This stand-in is never registered.
    instance = policy.VLAPolicy.__new__(policy.VLAPolicy)
    instance.manifest = {"fixture_metadata_sha256": file_sha256(metadata_path),
                         "observation_fixture_sha256": file_sha256(fixture)}
    instance.manifest_sha256 = "a" * 64
    instance.weights_sha256 = "b" * 64
    instance.prediction_horizon = instance.execution_horizon = 1
    def predict(obs, instruction):
        forwards.append(instruction)
        return np.zeros((1, 7), dtype=np.float32)
    instance.native = SimpleNamespace(metadata={"test_only": True}, reset=resets.append, predict_chunk=predict)
    return instance, metadata_path, forwards, resets


@pytest.mark.parametrize("field,new_value", [("instruction", "changed instruction"), ("task_id", "another-native-task")])
def test_changed_language_or_task_metadata_is_rejected_before_forward(fixture_policy, field, new_value):
    instance, path, forwards, resets = fixture_policy
    baseline = instance.validation_report()
    assert baseline["fixture_metadata_sha256"] == instance.manifest["fixture_metadata_sha256"]
    assert forwards == ["original frozen instruction"] and resets == [42]
    unchanged_npz_sha = file_sha256(path.with_suffix(".npz"))
    metadata = json.loads(path.read_text())
    metadata[field] = new_value
    path.write_text(json.dumps(metadata))
    assert file_sha256(path.with_suffix(".npz")) == unchanged_npz_sha
    with pytest.raises(ValueError, match="language/task metadata changed"):
        instance.validation_report()
    assert forwards == ["original frozen instruction"] and resets == [42]


def test_npz_identity_must_match_frozen_manifest_even_with_consistent_sidecar(fixture_policy):
    instance, path, forwards, resets = fixture_policy
    instance.manifest["observation_fixture_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="observation changed"):
        instance.validation_report()
    assert forwards == resets == []


@pytest.mark.parametrize("damage", ["truncate_weight", "delete_weight", "delete_manifest"])
def test_historical_ready_cannot_hide_broken_current_installation(tmp_path, monkeypatch, damage):
    folder = tmp_path / "checkpoint"
    folder.mkdir()
    contents = b"small transport fixture; never loaded as model weights"
    weight = folder / "part.bin"
    weight.write_bytes(contents)
    installation = {"algorithm": "pi05-libero", "revision": "test-fixed-objects", "source_revision": "a" * 40,
        "files": [{"path": "part.bin", "size_bytes": len(contents), "sha256": hashlib.sha256(contents).hexdigest()}]}
    installation_path = folder / "installation.json"
    installation_path.write_text(json.dumps(installation))
    monkeypatch.setattr(artifacts, "expected_installation", lambda key: {
        "repository": None, "revision": "test-fixed-objects", "source_revision": "a" * 40,
        "files": {"part.bin"}})
    # Historical registrations already include model_kind; execution_profile
    # remains omitted here to cover records created before explicit profiles.
    historical = {"id": "historical-validation", "algorithm": "pi05-libero", "status": "READY", "error": None,
                  "model_kind": "vision_language_action", "installation_sha256": digest(installation),
                  "weights_sha256": digest(installation["files"])}
    models = SimpleNamespace(list=lambda: [historical])
    registry = control.PretrainedControl(models, threading.Lock())
    monkeypatch.setattr(control, "MODELS", {"pi05-libero": {"name": "unit fixture", "repository": "test-only", "access_note": "not a model"}})
    monkeypatch.setattr(control, "paths", lambda key: {"checkpoint_dir": folder})
    assert installation_catalog(registry)[0]["status"] == "READY"
    if damage == "truncate_weight": weight.write_bytes(b"x")
    elif damage == "delete_weight": weight.unlink()
    else: installation_path.unlink()
    row = installation_catalog(registry)[0]
    assert row["status"] == "REJECTED" and row["error"]
    assert row["installation_status"] == ("NOT_INSTALLED" if damage == "delete_manifest" else "INVALID")
    assert row["validated_installation_matches"] is None
    assert row["model_id"] == "historical-validation"
    assert historical["status"] == "READY"  # Read-only status does not rewrite historical evidence.


@pytest.mark.parametrize("key", ["pi05-libero", "oft-libero10", "groot17-libero10"])
def test_every_native_inference_file_must_remain_in_the_release_manifest(key):
    expected = artifacts.expected_installation(key)
    installation = {name: value for name, value in expected.items() if name != "files"}
    installation["files"] = [{"path": path} for path in sorted(expected["files"])]
    artifacts.validate_release_contract(installation, key)
    for index in range(len(installation["files"])):
        changed = dict(installation, files=installation["files"][:index] + installation["files"][index + 1:])
        with pytest.raises(ValueError, match="all inference assets"):
            artifacts.validate_release_contract(changed, key)
    with pytest.raises(ValueError, match="release identity"):
        artifacts.validate_release_contract(dict(installation, revision="another-checkpoint"), key)


def test_public_groot_files_without_cosmos_are_not_a_complete_installation():
    expected = artifacts.expected_installation("groot17-libero10")
    installation = {name: value for name, value in expected.items() if name != "files"}
    installation["files"] = [{"path": p} for p in expected["files"] if not p.startswith("dependencies/")]
    with pytest.raises(ValueError, match="all inference assets"):
        artifacts.validate_release_contract(installation, "groot17-libero10")
