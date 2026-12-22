"""Identity/freeze boundary tests. No simulator or model qualification."""
from copy import deepcopy
import hashlib
import json
import sys

import pytest

from local_platform.robodojo import preflight
from local_platform.robodojo.contracts import ASSET_REVISION, verify_seal
from local_platform.native.runtime_identity import runtime_identity


def test_metadata_probe_runs_in_selected_interpreter_without_ml_imports():
    result = runtime_identity(sys.executable)
    assert result["python"] == sys.executable
    assert len(result["executable_sha256"]) == 64
    assert "pytest" in result["versions"] and result["metadata_files"]


@pytest.fixture
def runtimes(tmp_path, monkeypatch):
    monkeypatch.setattr(preflight, "native_tools", lambda _: {"ffmpeg": {"fixture": True}})
    for name, field in (("robodojo", "runtime_packages"), ("policy-robodojo-pi05", "core_dependencies")):
        spec = tmp_path / "config/runtime-specs" / name / "source.json"
        spec.parent.mkdir(parents=True)
        spec.write_text(json.dumps({field: {"numpy": "1.26.0"}}))
        env = tmp_path / ".runtimes/envs" / name
        env.mkdir(parents=True)
        (env / "pyvenv.cfg").write_text("include-system-site-packages = false\n")
    metadata = tmp_path / "METADATA"
    metadata.write_text("Name: numpy\nVersion: 1.26.0\n")
    version = {"python_version": "3.11.16", "versions": {"numpy": "1.26.0"},
               "metadata_files": [str(metadata)], "executable_sha256": "0" * 64}
    monkeypatch.setattr(preflight, "runtime_identity", lambda python: {**deepcopy(version), "python": str(python)})
    return tmp_path, version, metadata


def test_runtime_metadata_content_changes_identity(runtimes):
    root, _, metadata = runtimes
    before = preflight.inspect_runtimes(root)
    metadata.write_text(metadata.read_text() + "Changed: true\n")
    after = preflight.inspect_runtimes(root)
    assert before != after
    assert set(after) == {"robodojo", "policy-robodojo-pi05"}


def test_runtime_spec_mismatch_is_rejected(runtimes):
    root, version, _ = runtimes
    version["versions"]["numpy"] = "2.0.0"
    with pytest.raises(ValueError, match="fixed interpreter/package"):
        preflight.inspect_runtimes(root)


@pytest.mark.parametrize("configs, seed, component", [(["stack_bowls"], 3, "assets"),
                                                    (["align_blocks"], 0, "assets-stack-bowls-seed0"),
                                                    (["stack_bowls"], 1, "assets-stack-bowls-seed0"),
                                                    (["stack_bowls"] * 2, 0, "assets")])
def test_unsupported_scope_is_rejected_before_expensive_preflight(tmp_path, monkeypatch, configs, seed, component):
    monkeypatch.setattr(preflight, "verify_sources", lambda *_: pytest.fail("Scope must be checked first"))
    with pytest.raises(ValueError):
        preflight.freeze(tmp_path, configurations=configs, seeds=[seed], asset_component=component)


@pytest.mark.parametrize("seeds", [[0], [0, 1, 2], [2]])
def test_shared_installation_is_verified_once_for_multiple_task_layouts(tmp_path, monkeypatch, seeds):
    source = tmp_path / ".runtimes/sources/robodojo-source"
    source.mkdir(parents=True)
    assets = tmp_path / ".runtimes/assets/robodojo" / ASSET_REVISION / "Assets"
    assets.mkdir(parents=True)
    (source / "Assets").symlink_to(assets)
    tokenizer = tmp_path / ".models/robodojo-pi05-tokenizer/openpi/big_vision/paligemma_tokenizer.model"
    tokenizer.parent.mkdir(parents=True)
    tokenizer.write_bytes(b"fixture-tokenizer")
    policy = {"source_revisions": {".": "fixed"}, "files_sha256": {},
              "tokenizer": {"sha256": hashlib.sha256(tokenizer.read_bytes()).hexdigest()},
              "checkpoints": {str(seed): {"path": f"ckpt/pinned-{seed}", "revision": ASSET_REVISION,
                  "repository": "fixture", "train_config_name": f"native-seed-{seed}"} for seed in range(3)}}
    for name, value in (("policy-robodojo-pi05/source.json", policy),
                        ("robodojo/asset-source.json", {"components": {f"pi05-seed{seed}": {"prefix": f"ckpt/pinned-{seed}"} for seed in range(3)}})):
        path = tmp_path / "config/runtime-specs" / name
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(value))
    monkeypatch.setattr(preflight, "verify_sources", lambda _: {"revisions": {".": "fixed"}})
    monkeypatch.setattr(preflight, "inspect_runtimes", lambda _: {"fixture": True})
    monkeypatch.setattr(preflight, "_implementation", lambda _: {"fixture": "0" * 64})
    monkeypatch.setattr(preflight, "robot_configurations", lambda *_: {"fixture": "1" * 64})
    verified = []

    def installation(root, component, *, verify_bytes):
        assert verify_bytes
        verified.append(component)
        return {"files": [{"path": preflight.camera_materials.STAND, "sha256": "0" * 64}], "sha256": "1" * 64,
                "revision": ASSET_REVISION, "repository": "fixture"}

    monkeypatch.setattr(preflight, "verify_installation", installation)
    queues = []

    def layout(root, task, seed, *, expected_files):
        queues.append((task, seed, expected_files))
        return {"fixture_task": task}

    monkeypatch.setattr(preflight, "freeze_layout_inventory", layout)
    result = preflight.freeze(tmp_path, configurations=["align_blocks", "stack_bowls"], seeds=seeds)
    verify_seal(result)
    assert verified == ["assets", *[f"pi05-seed{seed}" for seed in seeds]]
    assert len(queues) == 2 * len(seeds) and all(row[2] is queues[0][2] for row in queues)
    assert [(task, seed) for task, seed, _ in queues] == [
        (task, seed) for seed in seeds for task in ("align_blocks", "stack_bowls")]
    assert not result["native_execution_validated"] and not result["official_score_available"]
    assert result["seeds"] == seeds
    for seed in seeds:
        checkpoint = result["checkpoints"][str(seed)]
        assert checkpoint["path"].endswith(f".models/robodojo-pi05-seed{seed}/{ASSET_REVISION}/ckpt/pinned-{seed}")
        assert checkpoint["train_config_name"] == f"native-seed-{seed}"
        assert result["layouts"][str(seed)]["stack_bowls"] == {"fixture_task": "stack_bowls"}
    assert result["robot_configs"] == {"fixture": "1" * 64}
    verified.clear()
    selected = preflight.freeze(tmp_path, configurations=["stack_bowls"], seeds=seeds,
                                model_id="robodojo-pi05-seed2")
    assert verified == ["assets", "pi05-seed2"]
    assert set(selected["checkpoints"]) == {str(seed) for seed in seeds}
    assert all(c["train_config_name"] == "native-seed-2" for c in selected["checkpoints"].values())
    assert "kit" not in selected
    from types import SimpleNamespace
    from unittest.mock import Mock
    peer = SimpleNamespace(rpc=Mock())
    peer.rpc.call.return_value = {"runtimes": {"policy": True}, "tokenizer_sha256": policy["tokenizer"]["sha256"],
                                  "checkpoint": selected["checkpoints"][str(seeds[0])]}
    monkeypatch.setattr(preflight, "inspect_runtimes", lambda *args, **kwargs: {"native": True})
    check = Mock(return_value={"lock_sha256": "1" * 64})
    monkeypatch.setattr(preflight.kit, "verify_extensions", check)
    materials = Mock(return_value={"lock_sha256": "2" * 64, "object_sha256": "0" * 64, "files": 9})
    monkeypatch.setattr(preflight.camera_materials, "verify", materials)
    args = dict(configurations=["stack_bowls"], seeds=seeds, model_id="robodojo-pi05-seed2", peer=peer)
    paired = preflight.freeze(tmp_path, **args)
    verify_seal(paired)
    assert paired["kit"] == check.return_value
    assert paired["camera_materials"] == materials.return_value
    materials.assert_called_once_with(tmp_path, tmp_path)
    check.assert_called_once_with(tmp_path, tmp_path)
    peer.rpc.call.assert_called_once_with("inspect", "robodojo-pi05-seed2")
    check.side_effect = ValueError("Kit changed")
    with pytest.raises(ValueError, match="Kit changed"):
        preflight.freeze(tmp_path, **args)
    assert peer.rpc.call.call_count == 1
    check.side_effect = None
    materials.side_effect = ValueError("Material changed")
    with pytest.raises(ValueError, match="Material changed"):
        preflight.freeze(tmp_path, **args)
    assert peer.rpc.call.call_count == 1
    materials.side_effect = None
    materials.return_value = dict(materials.return_value, object_sha256="a" * 64)
    with pytest.raises(ValueError, match="native stand"):
        preflight.freeze(tmp_path, **args)
