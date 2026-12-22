"""Small synthetic installations test binding guards, never model acceptance."""
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from local_platform.cluster_execution.qualification_capture import paired_binding
from local_platform.robotwin_execution import installation, policy


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """Fake bytes and explicit patched metadata pins, not official model data."""
    source = tmp_path / "source"
    source_files = {}
    for relative in ("src/openpi/policies/policy.py", "packages/openpi-client/src/openpi_client/__init__.py"):
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# explicit synthetic fixture; no inference implementation\n")
        source_files[relative] = sha(path)
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "add", "src", "packages"], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                    "commit", "-qm", "Synthetic source fixture"], check=True)
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.setattr(policy, "SOURCE_REVISION", revision)
    monkeypatch.setattr(policy, "POLICY_SHA256", source_files["src/openpi/policies/policy.py"])
    specification = tmp_path / "specifications"
    write_json(specification / "config/runtime-specs/policy-pi05/source.json",
               {"revision": revision, "files_sha256": source_files})
    monkeypatch.setattr(installation, "ROOT", specification)
    model = tmp_path / "model"
    checkpoint = model / policy.CHECKPOINT_PREFIX
    metadata = {}
    for relative in installation.OFFICIAL_METADATA:
        path = checkpoint / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic metadata for " + relative)
        metadata[relative] = sha(path)
    monkeypatch.setattr(installation, "OFFICIAL_METADATA", metadata)
    weight = checkpoint / "params/d/synthetic-shard"
    weight.parent.mkdir(parents=True)
    weight.write_bytes(b"tiny synthetic weight fixture, not a usable checkpoint")
    norm = checkpoint / "assets/explicit_synthetic_asset/norm_stats.json"
    write_json(norm, {"norm_stats": {key: {field: [1.0] * 14 for field in ("mean", "std", "q01", "q99")}
                                    for key in ("state", "actions")}})
    manifest = model / "installation.json"
    write_json(manifest, {"schema": "robotwin-pi05-installation.v1", "revision": installation.ARCHIVE_REVISION,
                         "source_url": installation.ARCHIVE_URL, "archive_size": installation.ARCHIVE_SIZE,
                         "archive_sha256": policy.ARCHIVE_SHA256, "model_ready": False, "validation": "not_run",
                         "files": [{"path": str(p.relative_to(model)), "sha256": sha(p), "size": p.stat().st_size}
                                   for p in sorted(checkpoint.rglob("*")) if p.is_file()]})
    tokenizer = tmp_path / "tokenizer.model"
    tokenizer.write_bytes(b"explicit synthetic tokenizer")
    monkeypatch.setattr(installation, "TOKENIZER_SIZE", tokenizer.stat().st_size)
    monkeypatch.setattr(installation, "TOKENIZER_SHA256", sha(tokenizer))
    python = Path(sys.executable).parent.resolve() / Path(sys.executable).name
    runtime = {"python": str(python), "python_version": sys.version.split()[0],
               "runtime_packages": {name: "synthetic-version" for name in policy.RUNTIME_PACKAGES}}
    monkeypatch.setattr(installation, "_runtime_metadata", lambda _: runtime)
    monkeypatch.setattr(installation, "_validate_model_binding", lambda _, binding: policy.validate_pi05_binding(binding))
    native = tmp_path / "native-source"
    native.mkdir()
    inputs = {"model_root": model, "source_root": source, "model_python": python,
              "tokenizer_path": tokenizer, "asset_id": "explicit_synthetic_asset"}
    outputs = {"binding_path": tmp_path / "private-binding.json",
               "settings_fragment_path": tmp_path / "private-settings-fragment.json",
               "native_python": python, "native_source": native}
    return {"inputs": inputs, "outputs": outputs, "manifest": manifest, "weight": weight, "norm": norm,
            "runtime": runtime, "specification": specification}


def refresh_entry(installed, path):
    manifest = json.loads(installed["manifest"].read_text())
    relative = str(path.relative_to(installed["inputs"]["model_root"]))
    for item in manifest["files"]:
        if item["path"] == relative:
            item.update(size=path.stat().st_size, sha256=sha(path))
    write_json(installed["manifest"], manifest)


def test_builds_private_binding_and_settings_without_granting_ready(installed):
    manifest_before = installed["manifest"].read_bytes()
    result = installation.create_binding(**installed["inputs"], **installed["outputs"])
    binding = json.loads(installed["outputs"]["binding_path"].read_text())
    fragment = json.loads(installed["outputs"]["settings_fragment_path"].read_text())
    assert result["status"] == "binding_prepared"
    assert result["model_ready"] is result["real_model_forward"] is result["native_control_verified"] is False
    assert binding["config"] == {"base": "pi05_aloha", "adapt_to_pi": False,
                                  "use_delta_joint_actions": True, "asset_id": "explicit_synthetic_asset"}
    assert binding["checkpoint_manifest_sha256"] == sha(installed["manifest"])
    assert binding["python"] == str(installed["inputs"]["model_python"])
    assert binding["python_executable_sha256"] == sha(installed["inputs"]["model_python"].resolve())
    assert binding["runtime_packages"] == installed["runtime"]["runtime_packages"]
    assert set(fragment) == {"robotwin_execution"}
    assert fragment["robotwin_execution"] == {
        "binding_path": str(installed["outputs"]["binding_path"]), "model_python": binding["python"],
        "native_python": str(installed["outputs"]["native_python"]),
        "native_source": str(installed["outputs"]["native_source"])}
    assert "READY" not in json.dumps((binding, fragment, result))
    for key in ("binding_path", "settings_fragment_path"):
        assert stat.S_IMODE(installed["outputs"][key].stat().st_mode) == 0o600
    assert installed["manifest"].read_bytes() == manifest_before
    policy.validate_pi05_binding(binding)


@pytest.mark.parametrize("field,value", [("revision", "wrong"), ("archive_size", 1),
    ("archive_sha256", "0" * 64), ("source_url", "https://unrelated.invalid"),
    ("schema", "partial.v1"), ("model_ready", True), ("validation", "pending")])
def test_rejects_other_or_incomplete_archive_identity(installed, field, value):
    data = json.loads(installed["manifest"].read_text())
    data[field] = value
    write_json(installed["manifest"], data)
    with pytest.raises(ValueError, match="official RoboTwin archive"):
        installation.build_binding(**installed["inputs"])


def test_missing_installation_is_blocked_without_writes(tmp_path, capsys):
    assert installation.main(["--model-root", str(tmp_path / "absent-model"), "--list-assets"]) == 2
    report = json.loads(capsys.readouterr().err)
    assert report["status"] == "blocked"
    assert "installation.json is missing" in report["reason"]
    assert report["model_ready"] is False
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("change", ["missing", "partial", "changed", "unlisted", "duplicate", "no-data", "symlink"])
def test_rejects_incomplete_or_drifting_parameter_inventory(installed, change):
    weight = installed["weight"]
    if change == "missing":
        weight.unlink()
    elif change == "partial":
        weight.write_bytes(b"partial")
    elif change == "changed":
        weight.write_bytes(b"x" * weight.stat().st_size)
    elif change == "unlisted":
        weight.with_name("hidden-shard").write_bytes(b"unlisted")
    elif change in ("duplicate", "no-data"):
        data = json.loads(installed["manifest"].read_text())
        if change == "duplicate":
            data["files"].append(data["files"][0])
        else:
            data["files"] = [item for item in data["files"] if "/d/" not in item["path"]]
            weight.unlink()
        write_json(installed["manifest"], data)
    else:
        content = weight.read_bytes()
        weight.unlink()
        target = weight.parent.parent.parent / "alias-target"
        target.write_bytes(content)
        weight.symlink_to(target)
    with pytest.raises(ValueError):
        installation.build_binding(**installed["inputs"])


def test_rejects_wrong_official_model_metadata_even_with_consistent_inventory(installed):
    path = installed["inputs"]["model_root"] / policy.CHECKPOINT_PREFIX / "params/_METADATA"
    path.write_text("a different model")
    refresh_entry(installed, path)
    with pytest.raises(ValueError, match="Official Orbax model metadata"):
        installation.build_binding(**installed["inputs"])


@pytest.mark.parametrize("value", [[0] * 7, [0] * 32, [float("nan")] * 14, [True] * 14, None])
def test_rejects_invalid_norm_dimensions_or_values(installed, value):
    data = json.loads(installed["norm"].read_text())
    data["norm_stats"]["actions"]["q99"] = value
    write_json(installed["norm"], data)
    refresh_entry(installed, installed["norm"])
    with pytest.raises(ValueError):
        installation.build_binding(**installed["inputs"])


def test_rejects_nonobject_norm_statistics(installed):
    write_json(installed["norm"], {"norm_stats": []})
    refresh_entry(installed, installed["norm"])
    with pytest.raises(ValueError, match="normalization"):
        installation.build_binding(**installed["inputs"])


def test_selected_norm_digest_cannot_drift(installed):
    data = json.loads(installed["norm"].read_text())
    data["norm_stats"]["state"]["mean"][0] = 2.0
    write_json(installed["norm"], data)
    with pytest.raises(ValueError, match="normalization changed"):
        installation.build_binding(**installed["inputs"])


def test_tokenizer_must_be_the_frozen_official_file(installed):
    tokenizer = installed["inputs"]["tokenizer_path"]
    tokenizer.write_bytes(b"x" * tokenizer.stat().st_size)
    with pytest.raises(ValueError, match="official tokenizer"):
        installation.build_binding(**installed["inputs"])


@pytest.mark.parametrize("asset_id", [None, "", "..", "../outside", "/absolute", "not-installed"])
def test_never_infers_a_norm_asset(installed, asset_id):
    with pytest.raises(ValueError, match="asset"):
        installation.build_binding(**{**installed["inputs"], "asset_id": asset_id})


def test_list_assets_is_read_only_and_does_not_probe_runtime(installed, monkeypatch):
    monkeypatch.setattr(installation, "_runtime_metadata", lambda _: pytest.fail("runtime probe while listing"))
    before = {str(path): sha(path) for path in installed["inputs"]["model_root"].rglob("*") if path.is_file()}
    assert installation.list_asset_ids(installed["inputs"]["model_root"]) == ["explicit_synthetic_asset"]
    assert before == {str(path): sha(path) for path in installed["inputs"]["model_root"].rglob("*") if path.is_file()}


@pytest.mark.parametrize("field", ["model_root", "source_root", "tokenizer_path"])
def test_rejects_alias_paths(installed, field, tmp_path):
    alias = tmp_path / (field + "-alias")
    alias.symlink_to(installed["inputs"][field])
    with pytest.raises(ValueError, match="canonical"):
        installation.build_binding(**{**installed["inputs"], field: alias})


def test_preserves_python_venv_entry_and_hashes_resolved_binary(installed, tmp_path):
    python = tmp_path / "venv/bin/python"
    python.parent.mkdir(parents=True)
    python.symlink_to(installed["inputs"]["model_python"].resolve())
    assert installation._path(python, "model Python", executable=True) == python
    assert python.resolve() != python


@pytest.mark.parametrize("change", ["tracked", "untracked", "revision"])
def test_rejects_openpi_source_drift(installed, monkeypatch, change):
    source = installed["inputs"]["source_root"]
    if change == "tracked":
        (source / "src/openpi/policies/policy.py").write_text("changed implementation")
    elif change == "untracked":
        (source / "src/openpi/unregistered.py").write_text("# unregistered import")
    else:
        subprocess.run(["git", "-C", str(source), "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "--allow-empty", "-qm", "A different revision"], check=True)
    with pytest.raises(ValueError, match="OpenPI"):
        installation.build_binding(**installed["inputs"])


@pytest.mark.parametrize("field", ["binding_path", "settings_fragment_path"])
def test_never_overwrites_existing_output(installed, monkeypatch, field):
    path = installed["outputs"][field]
    path.write_text("existing private configuration")
    monkeypatch.setattr(installation, "build_binding", lambda **_: pytest.fail("unnecessary model hashing"))
    with pytest.raises(ValueError, match="overwrite"):
        installation.create_binding(**installed["inputs"], **installed["outputs"])
    assert path.read_text() == "existing private configuration"


@pytest.mark.parametrize("kind", ["relative", "identical", "source", "symlink"])
def test_rejects_unsafe_output_paths(installed, kind):
    outputs = dict(installed["outputs"])
    if kind == "relative":
        outputs["binding_path"] = Path("relative-binding.json")
    elif kind == "identical":
        outputs["settings_fragment_path"] = outputs["binding_path"]
    elif kind == "source":
        outputs["binding_path"] = installed["inputs"]["source_root"] / "binding.json"
    else:
        outputs["binding_path"].symlink_to(outputs["binding_path"].with_name("absent"))
    with pytest.raises(ValueError):
        installation.create_binding(**installed["inputs"], **outputs)


def test_output_conflict_rolls_back_only_new_binding(installed, monkeypatch):
    original_open = os.open
    fragment = installed["outputs"]["settings_fragment_path"]
    def race(path, flags, mode=0o777):
        if Path(path) == fragment:
            fragment.write_text("concurrent writer")
        return original_open(path, flags, mode)
    monkeypatch.setattr(installation.os, "open", race)
    with pytest.raises(FileExistsError):
        installation.create_binding(**installed["inputs"], **installed["outputs"])
    assert not installed["outputs"]["binding_path"].exists()
    assert fragment.read_text() == "concurrent writer"


def test_runtime_probe_is_metadata_only_and_refuses_versions(tmp_path, monkeypatch):
    python = Path(sys.executable).parent.resolve() / Path(sys.executable).name
    packages = {name: "frozen-test-version" for name in policy.RUNTIME_PACKAGES}
    expected = {"python_version": sys.version.split()[0], "packages": [{"name": n, "version": v} for n, v in packages.items()]}
    write_json(tmp_path / "config/runtime-specs/policy-pi05/installed-packages.json", expected)
    monkeypatch.setattr(installation, "ROOT", tmp_path)
    value = {"python": str(python), "python_version": expected["python_version"], "runtime_packages": dict(packages)}
    def run(argv, **kwargs):
        assert argv[:4] == [str(python), "-I", "-B", "-c"]
        assert "import importlib.metadata" in argv[4]
        assert "import jax" not in argv[4] and "import torch" not in argv[4]
        assert kwargs["env"]["CUDA_VISIBLE_DEVICES"] == ""
        assert kwargs["env"]["JAX_PLATFORMS"] == "cpu"
        assert kwargs["env"]["HF_HUB_OFFLINE"] == "1"
        return subprocess.CompletedProcess(argv, 0, json.dumps(value), "")
    monkeypatch.setattr(installation.subprocess, "run", run)
    assert installation._runtime_metadata(python) == value
    value["runtime_packages"]["jax"] = "changed"
    with pytest.raises(ValueError, match="frozen runtime"):
        installation._runtime_metadata(python)


def test_real_metadata_subprocess_preserves_venv_identity_without_ml_imports(tmp_path, monkeypatch):
    python = Path(sys.executable).parent.resolve() / Path(sys.executable).name
    names = ("numpy", "pillow")
    monkeypatch.setattr(policy, "RUNTIME_PACKAGES", names)
    monkeypatch.setattr(installation, "ROOT", tmp_path)
    write_json(tmp_path / "config/runtime-specs/policy-pi05/installed-packages.json", {
        "python_version": sys.version.split()[0],
        "packages": [{"name": name, "version": importlib.metadata.version(name)} for name in names]})
    result = installation._runtime_metadata(python)
    assert result["python"] == str(python)
    assert set(result["runtime_packages"]) == set(names)


def cli_args(**values):
    return [arg for key, value in values.items() for arg in ("--" + key.replace("_", "-"), str(value))]


@pytest.mark.parametrize("policy_only", [False, True])
def test_cli_requires_explicit_asset_id(installed, capsys, policy_only):
    inputs = dict(installed["inputs"])
    del inputs["asset_id"]
    outputs = installed["outputs"]
    args = (["--policy-only", *cli_args(**inputs, binding_path=outputs["binding_path"])]
            if policy_only else cli_args(**inputs, **outputs))
    with pytest.raises(SystemExit) as exc:
        installation.main(args)
    assert exc.value.code == 2
    assert "--asset-id is required" in capsys.readouterr().err


def test_cli_creates_only_private_outputs_and_reports_unqualified(installed, capsys):
    assert installation.main(cli_args(**installed["inputs"], **installed["outputs"])) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "binding_prepared"
    assert result["model_ready"] is False
    assert Path(result["settings_fragment_path"]).is_file()


def test_cli_does_not_infer_policy_only_from_missing_simulator_settings(installed, capsys):
    path = installed["outputs"]["binding_path"]
    with pytest.raises(SystemExit) as exc:
        installation.main(cli_args(**installed["inputs"], binding_path=path))
    assert exc.value.code == 2
    assert "--native-python is required" in capsys.readouterr().err
    assert not path.exists()


def test_cli_policy_only_binds_mounted_inputs_for_paired_qualification(installed, tmp_path, capsys):
    installed["outputs"]["native_source"].rmdir()
    inputs = installed["inputs"]
    source = inputs["source_root"].rename(installation.ROOT / "openpi-source")
    mount = tmp_path / "custom-inputs/model"
    mount.mkdir(parents=True)
    model = inputs["model_root"].rename(mount / "checkpoint")
    tokenizer = inputs["tokenizer_path"].rename(mount / "tokenizer.model")
    output = tmp_path / "private/binding.json"
    output.parent.mkdir()
    args = cli_args(model_root=model, source_root=source.name, model_python=inputs["model_python"],
                    tokenizer_path=tokenizer, asset_id=inputs["asset_id"], binding_path=output)
    assert installation.main(["--policy-only", *args]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "binding_prepared"
    assert report["model_ready"] is report["real_model_forward"] is report["native_control_verified"] is False
    assert "settings_fragment_path" not in report
    assert list(output.parent.iterdir()) == [output]
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    saved = json.loads(output.read_text())
    assert saved["source_root"] == source.name
    context = SimpleNamespace(runtime_root=installation.ROOT, model_mount={"mount_root": str(mount)})
    binding = paired_binding(context, {"model_python": str(inputs["model_python"])}, saved)
    assert policy.binding_identity(binding) == report["identity_sha256"]
    assert policy.validate_pi05_binding(binding)["checkpoint"] == model / policy.CHECKPOINT_PREFIX


def test_cli_policy_only_does_not_publish_after_weight_drift(installed, capsys):
    weight = installed["weight"]
    weight.write_bytes(b"x" * weight.stat().st_size)
    path = installed["outputs"]["binding_path"]
    assert installation.main(["--policy-only", *cli_args(**installed["inputs"], binding_path=path)]) == 2
    report = json.loads(capsys.readouterr().err)
    assert report["status"] == "blocked" and weight.name in report["reason"]
    assert not path.exists()


@pytest.mark.parametrize("option", ["native_python", "native_source", "settings_fragment_path", "list_assets"])
def test_cli_rejects_mixed_policy_only_modes(installed, option, capsys):
    outputs = installed["outputs"]
    args = cli_args(**installed["inputs"], binding_path=outputs["binding_path"])
    extra = ["--list-assets"] if option == "list_assets" else cli_args(**{option: outputs[option]})
    with pytest.raises(SystemExit) as exc:
        installation.main(["--policy-only", *args, *extra])
    assert exc.value.code == 2
    error = capsys.readouterr().err.split("error: ")[-1]
    assert "--" + option.replace("_", "-") in error and "--policy-only" in error
    assert not outputs["binding_path"].exists()


@pytest.mark.parametrize("kind", ["model_root", "source_root", "existing", "symlink"])
def test_cli_policy_only_rejects_unsafe_outputs_before_hashing(installed, kind, monkeypatch, capsys):
    output = installed["outputs"]["binding_path"]
    if kind in ("model_root", "source_root"):
        output = installed["inputs"][kind] / "binding.json"
    elif kind == "existing":
        output.write_text("private")
    else:
        output.symlink_to(output.with_name("absent"))
    monkeypatch.setattr(installation, "build_binding", lambda **_: pytest.fail("unnecessary model hashing"))
    assert installation.main(["--policy-only", *cli_args(**installed["inputs"], binding_path=output)]) == 2
    assert json.loads(capsys.readouterr().err)["status"] == "blocked"
    if kind == "existing":
        assert output.read_text() == "private"
    else:
        assert not output.exists()
