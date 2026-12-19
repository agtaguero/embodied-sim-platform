"""Supported checkpoints retain frozen identities across registration and execution."""
import copy
import json

import pytest
from fastapi import HTTPException

from local_platform.models.control import ModelControl
from local_platform.native.serde import atomic_json, atomic_private_json, digest
from local_platform.vla import artifacts, catalog, control as vla
from local_platform.vla.catalog import MODELS


@pytest.fixture(params=tuple(MODELS))
def registered(tmp_path, monkeypatch, request, execution_capacity):
    """Tiny registry evidence isolates control checks from checkpoint loading."""
    models = ModelControl(tmp_path, lambda _: pytest.fail("No worker expected"), execution_capacity)
    installation = {"algorithm": request.param, "files": [{"sha256": "a" * 64}]}
    runtime = {"python": "unit-fixture", "code_sha256": "b" * 64, "versions": {"numpy": "fixture"}}
    manifest = {"id": "registered", "name": "control fixture", "algorithm": request.param,
                "model_kind": "vision_language_action", "runtime": runtime,
                "weights_sha256": "c" * 64, "installation_sha256": digest(installation)}
    folder = tmp_path / "models" / manifest["id"]
    folder.mkdir(parents=True)
    atomic_json(folder / "manifest.json", manifest)
    model = dict(manifest, manifest_sha256=digest(manifest), status="READY")
    models._save("models", model)
    monkeypatch.setattr(vla, "runtime_identity", lambda _: copy.deepcopy(runtime))
    monkeypatch.setattr(catalog, "paths", lambda _: {"checkpoint_dir": tmp_path / "checkpoint"})
    monkeypatch.setattr(artifacts, "validate_installation", lambda *_, **__: (copy.deepcopy(installation), "c" * 64))
    try:
        yield models, model, manifest, installation, runtime
    finally:
        models.close()
        models.db.close()


def run_for(models, model):
    return {"id": "run", "_policy_epoch": "epoch", "execution_binding": {
        "policy": models.evaluation_binding(model["id"])}}


def test_native_checkpoint_admission_does_not_construct_a_legacy_rollout(registered, monkeypatch):
    models, model, _, installation, _ = registered
    calls = []
    def verify(*args, verify_bytes=False):
        calls.append(verify_bytes)
        return installation, 'c' * 64
    monkeypatch.setattr(artifacts, 'validate_installation', verify)
    monkeypatch.setattr(vla, 'evaluation_protocol', lambda *args: pytest.fail('Native admission must not create a legacy protocol'))
    binding = models.pretrained_binding(model['id'], verify_weights=True)
    assert binding['model_id'] == model['id'] and 'protocol' not in binding
    assert calls == [True]
    assert models.list()[0]["status"] == models.current_checkpoint_view(models.model(model['id']))["status"] == "READY"


def test_supported_checkpoint_retains_exact_identity_in_policy_config(registered):
    models, model, manifest, _, runtime = registered
    run = run_for(models, model)
    fixed = run["execution_binding"]["policy"]
    config = models.policy_config(run)
    assert fixed["model_manifest_sha256"] == digest(manifest)
    assert fixed["weights_sha256"] == model["weights_sha256"]
    assert fixed["runtime"] == runtime
    assert fixed["protocol"]["benchmark_id"] == "libero"
    assert config["vla_key"] == model["algorithm"]
    assert config["binding"]["policy_adapter_release_id"] == model["algorithm"]
    assert config["binding"]["model_manifest_sha256"] == fixed["model_manifest_sha256"]
    assert config["manifest_path"].endswith("/models/registered/manifest.json")
    assert config["max_contexts"] == 1


@pytest.mark.parametrize("change", ["manifest", "code", "package", "python", "missing", "installation", "weights"])
def test_changed_identity_cannot_create_evaluation_binding(registered, monkeypatch, change):
    models, model, manifest, installation, runtime = registered
    historical = models._get("models", model["id"])
    if change == "manifest":
        manifest["name"] = "changed"
        atomic_json(models.directory / "models" / model["id"] / "manifest.json", manifest)
    elif change == "code":
        runtime["code_sha256"] = "changed"
    elif change == "package":
        runtime["versions"]["numpy"] = "changed"
    elif change == "python":
        runtime["python"] = "/moved/env/bin/python"
    elif change == "missing":
        def missing(_):
            raise FileNotFoundError("policy interpreter missing")
        monkeypatch.setattr(vla, "runtime_identity", missing)
    elif change == "installation":
        installation["files"].append({"sha256": "changed"})
    else:
        monkeypatch.setattr(artifacts, "validate_installation", lambda *_, **__: (installation, "changed"))
    with pytest.raises(HTTPException) as caught:
        models.evaluation_binding(model["id"])
    assert caught.value.status_code == 409
    displayed = models.current_checkpoint_view(models.model(model["id"]))
    assert models.list() == [displayed]
    assert displayed["status"] == "BLOCKED" and displayed["qualified_status"] == "READY"
    assert displayed["error"] == caught.value.detail
    assert models._get("models", model["id"]) == historical


@pytest.mark.parametrize("change", ["runtime", "status", "manifest"])
def test_frozen_policy_rejects_changed_registration_or_runtime(registered, change):
    models, model, _, _, runtime = registered
    run = run_for(models, model)
    if change == "runtime":
        runtime["code_sha256"] = "changed"
    elif change == "status":
        model["status"] = "REJECTED"
        models._save("models", model)
    else:
        model["manifest_sha256"] = "changed"
        models._save("models", model)
    with pytest.raises(RuntimeError, match="冻结"):
        models.policy_config(run)


@pytest.mark.parametrize("algorithm,kind", [
    ("linear-tanh-v1", "continuous_control_baseline"),
    ("removed-vla", "vision_language_action"),
    ("pi05-libero", "continuous_control_baseline"),
])
def test_unsupported_registration_has_no_protocol_or_execution_fallback(tmp_path, algorithm, kind, execution_capacity):
    models = ModelControl(tmp_path, lambda _: pytest.fail("Unsupported model launched a worker"), execution_capacity)
    model = {"id": "unsupported", "algorithm": algorithm, "model_kind": kind, "status": "READY"}
    models._save("models", model)
    try:
        with pytest.raises(ValueError, match="VLA"):
            vla.evaluation_protocol(model)
        with pytest.raises(HTTPException) as caught:
            models.evaluation_binding(model["id"])
        assert caught.value.status_code == 409
        with pytest.raises(RuntimeError, match="VLA"):
            models.policy_config({"execution_binding": {"policy": {"model_id": model["id"]}}})
    finally:
        models.close()
        models.db.close()


def test_retired_case_binding_cannot_enter_generic_policy_channel(registered, monkeypatch):
    models, model, *_ = registered
    run = run_for(models, model)
    run['execution_binding']['policy']['protocol']['protocol_execution'] = {'profile_id': 'libero-benchmark-default.v1'}
    monkeypatch.setattr(models, 'model', lambda *_: pytest.fail('Retired binding inspected a model'))
    with pytest.raises(RuntimeError, match='已退役'):
        models.policy_config(run)


def test_private_json_replaces_readable_file_owner_only_without_leftovers(tmp_path, monkeypatch):
    path = tmp_path / "policy-private.json"
    path.write_text("{}")
    path.chmod(0o644)
    atomic_private_json(path, {"token": "t" * 32})
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_text()) == {"token": "t" * 32}
    monkeypatch.setattr("local_platform.native.serde.os.replace", lambda *_: (_ for _ in ()).throw(OSError("full")))
    with pytest.raises(OSError, match="full"):
        atomic_private_json(path, {"token": "u" * 32})
    assert sorted(item.name for item in tmp_path.iterdir()) == ["policy-private.json"]
    assert json.loads(path.read_text()) == {"token": "t" * 32}


def test_migrated_local_checkpoint_requires_current_cluster_metadata_without_changing_history(
        registered, monkeypatch):
    from types import SimpleNamespace
    from local_platform.libero_execution.versions import model_versions
    from local_platform.models import control

    models, original, *_ = registered
    profile = SimpleNamespace(id="worker", image="image@sha256:" + "a" * 64, sha256="b" * 64)
    configuration = SimpleNamespace(profiles={profile.id: profile})
    cluster = SimpleNamespace(executor=SimpleNamespace(configuration=configuration))
    manager = SimpleNamespace(cluster_execution=cluster, models=models)
    service = SimpleNamespace(manager=manager, profile="libero")
    ready = dict(original, cluster_profile_id=profile.id, cluster_image_digest=profile.image,
                 cluster_profile_sha256=profile.sha256, cluster_qualification_sha256="c" * 64, cluster_model_kind="vla")
    with monkeypatch.context() as patch:
        patch.setattr(models, "compute_lock", SimpleNamespace(cluster_execution=cluster))
        patch.setattr(control, "_checkpoint_binding", lambda *a, **kw: pytest.fail("host installation check"))
        cases = [original, dict(ready, cluster_profile_id="retired"), dict(ready, cluster_image_digest="old"),
                 dict(ready, cluster_profile_sha256="old"), dict(ready, cluster_qualification_sha256=None)]
        for saved in [*cases, ready, dict(original, status="VALIDATING"), original]:
            models._save("models", saved)
            current = models.current_checkpoint_view(models.model(saved["id"]))
            status = "BLOCKED" if saved in cases else saved["status"]
            assert current["status"] == models.list()[0]["status"] == status
            assert models.libero_checkpoints()[0]["status"] == model_versions(service)[0]["status"] == status
            assert models._get("models", saved["id"]) == saved
            if status == "BLOCKED":
                assert current["qualified_status"] == "READY" and not current["model_ready"] and "集群" in current["error"]
    assert models.list()[0]["status"] == "READY"
