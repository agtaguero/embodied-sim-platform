import fcntl
import hashlib
import json
from pathlib import Path

import pytest

from local_platform.simpler_execution import preflight

ROOT = Path(__file__).resolve().parents[2]


def test_dependency_locks_are_strict_and_conflicting_pins_are_rejected(tmp_path):
    assert len(preflight.required_packages(ROOT, "simpler")) == 50
    assert len(preflight.required_packages(ROOT, "policy-octo")) == 100
    for name in preflight.LOCKS["simpler"]:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("numpy==1.24.4\n")
    (tmp_path / preflight.LOCKS["simpler"][1]).write_text("numpy==2.0\n")
    with pytest.raises(ValueError, match="Conflicting"):
        preflight.required_packages(tmp_path, "simpler")
    (tmp_path / preflight.LOCKS["simpler"][1]).write_text("numpy>=1\n")
    with pytest.raises(ValueError, match="unpinned"):
        preflight.required_packages(tmp_path, "simpler")


@pytest.fixture
def model_project(tmp_path):
    body = b"fixed model bytes"
    record = {"path": "checkpoint", "size_bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}
    token = b"fixed tokenizer"
    tokenizer = {"id": "t5-base", "revision": "token-revision", "files": [{"path": "tokenizer.json", "size_bytes": len(token),
        "git_blob_sha1": hashlib.sha1(f"blob {len(token)}\0".encode()+token).hexdigest()}]}
    checkpoint = {"id": "octo-small", "revision": "weight-revision", "files": [record]}
    model = tmp_path / ".models/octo/octo-small/weight-revision"
    model.mkdir(parents=True); (model / ".install.lock").touch(); (model / "checkpoint").write_bytes(body)
    cache = tmp_path / ".models/octo/tokenizer-runtime"
    snapshot = cache / "models--t5-base/snapshots/token-revision"
    snapshot.mkdir(parents=True); (snapshot / "tokenizer.json").write_bytes(token)
    (cache / ".install.lock").touch()
    reference = cache / "models--t5-base/refs/main"
    reference.parent.mkdir(); reference.write_text("token-revision")
    return tmp_path, {"checkpoints": [checkpoint], "tokenizer": tokenizer}, model, cache


def test_models_verify_current_bytes_and_reject_active_installation(model_project):
    project, spec, model, _ = model_project
    value = preflight.model_inputs(project, spec, {"octo-small"})
    assert value["checkpoints"]["octo-small"]["files"][0]["sha256"] == spec["checkpoints"][0]["files"][0]["sha256"]
    with (model / ".install.lock").open("r") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            preflight.model_inputs(project, spec, {"octo-small"})
    (model / "checkpoint").write_bytes(b"other model bytes")
    with pytest.raises(ValueError, match="digest"):
        preflight.model_inputs(project, spec, {"octo-small"})


def test_tokenizer_revision_and_bytes_cannot_silently_change(model_project):
    project, spec, _, cache = model_project
    reference = cache / "models--t5-base/refs/main"
    reference.write_text("new-main")
    with pytest.raises(ValueError, match="revision"):
        preflight.model_inputs(project, spec, {"octo-small"})
    reference.write_text("token-revision")
    (cache / "models--t5-base/snapshots/token-revision/tokenizer.json").write_bytes(b"other tokenizer")
    with pytest.raises(ValueError, match="digest"):
        preflight.model_inputs(project, spec, {"octo-small"})


@pytest.fixture
def native_project(tmp_path, monkeypatch):
    # Preserve real platform/spec bytes; tiny native/model fixtures are explicitly synthetic.
    for path in [*ROOT.glob("local_platform/simpler_execution/*.py"),
                 *ROOT.glob("local_platform/vla/octo*.py"),
                 *ROOT.glob("local_platform/native/*.py"),
                 ROOT / "local_platform/native/runtime_identity.py", ROOT / "local_platform/runtime_paths.py",
                 ROOT / "local_platform/robodojo/artifacts.py", ROOT / "scripts/lib/runtime_paths.sh",
                 ROOT / "config/runtime-specs/simpler/source.json", ROOT / "config/runtime-specs/policy-octo/source.json",
                 *(ROOT / name for names in preflight.LOCKS.values() for name in names)]:
        dest = tmp_path / path.relative_to(ROOT)
        dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(path.read_bytes())
    source = tmp_path / ".runtimes/sources/simpler-source"
    native = source / "ManiSkill2_real2sim"
    octo = tmp_path / ".runtimes/sources/policy-octo-source"
    for folder in (native / "data", native / "mani_skill2_real2sim/assets/descriptions/widowx_description",
                   source / "simpler_env", native / "mani_skill2_real2sim/agents", native / "mani_skill2_real2sim/envs",
                   native / "mani_skill2_real2sim/utils", octo / "octo",
                   tmp_path / ".runtimes/envs/simpler/lib/python3.10/site-packages/sapien"):
        folder.mkdir(parents=True, exist_ok=True); (folder / "fixture").write_bytes(b"native input")
    monkeypatch.setattr(preflight, "verify_source", lambda *a: None)
    monkeypatch.setattr(preflight, "inspect_sources", lambda *a, **k: {"all_listed_files_match": True})
    monkeypatch.setattr(preflight, "inspect_interpreter", lambda *a: {"fixture": True})
    monkeypatch.setattr(preflight, "model_inputs", lambda *a: {"fixture": True})
    monkeypatch.setattr(preflight, "native_tools", lambda *a: {"fixture": True})
    monkeypatch.setattr(preflight, "driver_identity", lambda: {"fixture": True})
    return tmp_path


def test_asset_and_execution_changes_invalidate_identity(native_project):
    configurations = [preflight.get_protocol(preflight.PROTOCOL_ID)["configurations"][0]["id"]]
    first = preflight.freeze(native_project, configurations=configurations)
    assert not first["native_execution_validated"] and not first["official_score_available"]
    asset = native_project / ".runtimes/sources/simpler-source/ManiSkill2_real2sim/data/fixture"
    asset.write_bytes(b"changed native input")
    second = preflight.freeze(native_project, configurations=configurations)
    assert first["sha256"] != second["sha256"] and first["bindings"] == second["bindings"]
    implementation = native_project / "local_platform/simpler_execution/worker.py"
    implementation.write_text(implementation.read_text()+"\n# changed worker\n")
    assert preflight.freeze(native_project, configurations=configurations)["sha256"] != second["sha256"]


def test_source_mismatch_and_unknown_configuration_block_preflight(native_project, monkeypatch):
    with pytest.raises(ValueError, match="distinct"):
        preflight.freeze(native_project, configurations=["unknown"])
    monkeypatch.setattr(preflight, "inspect_sources", lambda *a, **k: {"all_listed_files_match": False})
    configurations = [preflight.get_protocol(preflight.PROTOCOL_ID)["configurations"][0]["id"]]
    with pytest.raises(ValueError, match="sources differ"):
        preflight.freeze(native_project, configurations=configurations)


@pytest.mark.parametrize("mode", ["own", "equivalent_version", "foreign_sys_path", "foreign_editable", "foreign_metadata", "wrong_pin"])
def test_runtime_identity_rejects_cross_environment_references(tmp_path, monkeypatch, mode):
    from types import SimpleNamespace
    runtime = tmp_path / ".runtimes/envs/policy-octo"
    source = tmp_path / ".runtimes/sources/policy-octo-source"
    base = tmp_path / ".runtimes/python/cpython-3.10.12"
    for path in (runtime, source, base): path.mkdir(parents=True)
    (runtime / "pyvenv.cfg").write_text("fixture")
    metadata = runtime / "METADATA"; metadata.write_text("fixture")
    value = {"python": str(runtime / "bin/python"), "python_version": "3.10.12",
             "versions": {"numpy": "1.24.3"}, "metadata_files": [str(metadata)]}
    paths = {"prefix": str(runtime), "base_prefix": str(base), "path": [str(runtime), str(base)],
             "sources": {"octo": [str(source / "octo")]}}
    if mode == "foreign_sys_path": paths["path"].append(str(tmp_path / ".runtimes/envs/other"))
    if mode == "foreign_editable": paths["sources"]["octo"] = [str(tmp_path / "other-source/octo")]
    if mode == "foreign_metadata":
        other = tmp_path / "other-METADATA"; other.write_text("other"); value["metadata_files"] = [str(other)]
    if mode == "wrong_pin": value["versions"]["numpy"] = "2.0"
    if mode == "equivalent_version": value['versions']['numpy'] = '1.24.3.0'
    from local_platform.native import runtime_identity as runtime_module
    monkeypatch.setattr(runtime_module, "runtime_identity", lambda _: value)
    monkeypatch.setattr(preflight, "required_packages", lambda *a: {"numpy": "1.24.3"})
    monkeypatch.setattr(preflight.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=json.dumps(paths)))
    if mode in {"own", "equivalent_version"}:
        assert preflight.inspect_interpreter(tmp_path, "policy-octo", (source,))["metadata_sha256"]
    else:
        with pytest.raises(ValueError): preflight.inspect_interpreter(tmp_path, "policy-octo", (source,))


def test_source_directory_link_cannot_bypass_canonical_layout(native_project):
    source = native_project / ".runtimes/sources/simpler-source"
    relocated = native_project / "unbound-source"
    source.rename(relocated)
    source.symlink_to(relocated, target_is_directory=True)
    configurations = [preflight.get_protocol(preflight.PROTOCOL_ID)["configurations"][0]["id"]]
    with pytest.raises(ValueError, match="symlink"):
        preflight.freeze(native_project, configurations=configurations)
