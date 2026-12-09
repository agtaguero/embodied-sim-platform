"""Native commands preserve the official loop and isolate writable outputs."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from local_platform.maniskill_execution.native import CATALOG, invocation, prepare_workspace

ROOT = Path(__file__).resolve().parents[2]
PUSH = "maniskill-ppo.PushCube-v1.pd_joint_delta_pos"


def test_native_bootstrap_distinguishes_an_unset_and_empty_frozen_root(tmp_path, monkeypatch):
    from local_platform.maniskill_execution.native import BOOTSTRAP
    from local_platform.native.model_mount import frozen_model_root

    setup = tmp_path / "runtime.sh"
    setup.write_text("sim_platform_runtime_environment() { :; }\n")
    command = ["bash", "-c", BOOTSTRAP, "bootstrap", str(setup), str(tmp_path), str(tmp_path),
               str(tmp_path), str(tmp_path), "bash", "-c", 'printf "%s" "$MS_ASSET_DIR"']
    monkeypatch.delenv("SIM_PLATFORM_FROZEN_MODEL_ROOT", raising=False)
    assert frozen_model_root() is None
    selected = subprocess.run(command, capture_output=True, text=True, check=True)
    assert selected.stdout == str(tmp_path / ".runtimes/assets/maniskill")

    monkeypatch.setenv("SIM_PLATFORM_FROZEN_MODEL_ROOT", "")
    with pytest.raises(ValueError, match="canonical read-only"):
        frozen_model_root()
    refused = subprocess.run(command, capture_output=True, text=True)
    assert refused.returncode and not refused.stdout


def test_budget_uses_each_native_horizon_and_does_not_claim_official_scores():
    catalog = json.loads((ROOT / CATALOG).read_text())
    assert len(catalog["checkpoints"]) == 26
    for binding in catalog["checkpoints"]:
        spec = invocation(ROOT, ROOT / ".local-data/invocation-test", checkpoint_id=binding["id"])
        assert spec["num_eval_steps"] == 20 * binding["max_episode_steps"]
        argv = spec["argv"]
        assert argv[argv.index("--control-mode") + 1] == binding["control_mode"]
        assert argv[argv.index("--num-eval-envs") + 1] == "1"
        assert "--max-episode-steps" not in argv and "--eval-partial-reset" not in argv
        assert not spec["official_score_available"] and not spec["native_execution_validated"]
        assert spec["matches_readme_example"] is (binding["id"] == PUSH)
    custom = invocation(ROOT, ROOT / ".local-data/invocation-test", checkpoint_id=PUSH, episodes=1)
    assert custom["num_eval_steps"] == 50 and not custom["matches_readme_example"]


@pytest.mark.parametrize("kwargs", [dict(episodes=True), dict(episodes=0), dict(episodes=1001),
                                   dict(seed=-1), dict(checkpoint_id="unknown")])
def test_invalid_native_requests_are_rejected(kwargs):
    with pytest.raises(ValueError):
        invocation(ROOT, ROOT / ".local-data/invocation-test", **{"checkpoint_id": PUSH, **kwargs})


@pytest.fixture
def private_inputs(tmp_path):
    catalog = json.loads((ROOT / CATALOG).read_text())
    catalog["checkpoints"] = [next(e for e in catalog["checkpoints"] if e["id"] == PUSH)]
    binding = catalog["checkpoints"][0]
    for i, item in enumerate([catalog["native_evaluator"], catalog["physx_library"],
                              binding["checkpoint"], binding["metadata"]]):
        path = tmp_path / item["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        body = f"native input {i}".encode()
        path.write_bytes(body)
        item.update(sha256=hashlib.sha256(body).hexdigest(), size_bytes=len(body))
    destination = tmp_path / CATALOG
    destination.parent.mkdir(parents=True)
    destination.write_text(json.dumps(catalog))
    return invocation(tmp_path, tmp_path / ".local-data/attempt", checkpoint_id=PUSH)


def test_native_writes_are_separate_from_original_models_and_source(private_inputs):
    spec = private_inputs
    root, output = Path(spec["project"]), Path(spec["cwd"])
    original = root / spec["binding"]["checkpoint"]["path"]
    prepare_workspace(spec)
    copy = output / "checkpoint.pt"
    assert copy.read_bytes() == original.read_bytes()
    assert copy.stat().st_ino != original.stat().st_ino and not copy.is_symlink()
    assert (output / "home/.sapien/physx").resolve() == root / ".runtimes/assets/maniskill/physx"
    copy.write_bytes(b"changed private output")
    assert original.read_bytes() != copy.read_bytes()
    with pytest.raises(FileExistsError):
        prepare_workspace(spec)


@pytest.mark.parametrize("changed", ["source", "physx_library", "checkpoint", "metadata", "catalog"])
def test_changed_inputs_fail_before_creating_output(private_inputs, changed):
    spec = private_inputs
    if changed == "catalog":
        path = Path(spec["project"]) / CATALOG
    else:
        item = spec[changed] if changed in spec else spec["binding"][changed]
        path = Path(spec["project"]) / item["path"]
    path.write_bytes(b"changed")
    with pytest.raises(ValueError):
        prepare_workspace(spec)
    assert not Path(spec["cwd"]).exists()


def test_outputs_cannot_target_models_or_data_root():
    for output in (ROOT / ".models/native-test", ROOT / ".local-data"):
        with pytest.raises(ValueError, match="private"):
            invocation(ROOT, output, checkpoint_id=PUSH)


def test_native_command_has_no_physical_device_override():
    with pytest.raises(TypeError, match="device"):
        invocation(ROOT, ROOT / ".local-data/invocation-test", checkpoint_id=PUSH, device=0)
    spec = invocation(ROOT, ROOT / ".local-data/invocation-test", checkpoint_id=PUSH)
    assert "CUDA_VISIBLE_DEVICES=" not in spec["argv"][2]
    assert "local_platform.native.allocated_entry" in spec["argv"]


def test_native_output_uses_configured_external_data_root_and_rejects_escape(tmp_path):
    data = tmp_path / 'mounted-data'
    data.mkdir()
    output = data / 'attempt'
    spec = invocation(ROOT, output, checkpoint_id=PUSH, data_root=data)
    assert spec['cwd'] == str(output)
    (data / 'escape').symlink_to(tmp_path, target_is_directory=True)
    for invalid in (data, tmp_path / 'outside', data / 'escape' / 'attempt'):
        with pytest.raises(ValueError, match='private data root'):
            invocation(ROOT, invalid, checkpoint_id=PUSH, data_root=data)


def test_external_runtime_root_keeps_code_and_writable_workspace_separate(private_inputs, tmp_path, monkeypatch):
    project = Path(private_inputs["project"])
    installation = tmp_path / "installation"
    installation.mkdir()
    for name in (".runtimes", ".models"):
        (project / name).rename(installation / name)
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(installation))
    spec = invocation(project, project / ".local-data/attempt", checkpoint_id=PUSH)
    assert spec["project"] == str(project)
    assert spec["runtime_root"] == str(installation)
    argv = spec["argv"]
    assert argv[4:9] == [str(project / "scripts/lib/runtime_paths.sh"), str(installation),
                         spec["cwd"], str(installation / ".runtimes/envs/maniskill"), str(project)]
    assert str(installation / spec["source"]["path"]) in argv
    prepare_workspace(spec)
    assert (Path(spec["cwd"]) / "checkpoint.pt").read_bytes() == (
        installation / spec["binding"]["checkpoint"]["path"]).read_bytes()
    assert (Path(spec["cwd"]) / "home/.sapien/physx").resolve() == (
        installation / ".runtimes/assets/maniskill/physx")
    script = project / "scripts/lib/runtime_paths.sh"
    script.parent.mkdir(parents=True)
    script.write_bytes((ROOT / "scripts/lib/runtime_paths.sh").read_bytes())
    (project / "frozen_project_identity.py").write_text("ROOT_KIND = 'code'\n")
    (installation / "frozen_project_identity.py").write_text("ROOT_KIND = 'installation'\n")
    probe = subprocess.run([*argv[:9], sys.executable, "-c",
        "import os,json,frozen_project_identity as p; "
        "print(json.dumps([p.ROOT_KIND,p.__file__,os.environ['MS_ASSET_DIR']]))"],
        cwd=spec["cwd"], text=True, capture_output=True, check=True)
    assert json.loads(probe.stdout) == ["code", str(project / "frozen_project_identity.py"),
                                        str(installation / ".runtimes/assets/maniskill")]


def test_runtime_root_change_after_invocation_blocks_before_workspace(private_inputs, tmp_path, monkeypatch):
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(replacement))
    with pytest.raises(ValueError, match="installation changed"):
        prepare_workspace(private_inputs)
    assert not Path(private_inputs["cwd"]).exists()


def test_worker_uses_the_frozen_checkpoint_and_simulator_assets(private_inputs, tmp_path, monkeypatch):
    from types import SimpleNamespace
    spec = private_inputs
    project = Path(spec["project"])
    mount = tmp_path / "staged-model"
    mount.mkdir()
    (project / ".models").rename(mount / "checkpoints")
    (project / ".runtimes/assets").rename(mount / "assets")
    monkeypatch.setenv("SIM_PLATFORM_FROZEN_MODEL_ROOT", str(mount))
    with pytest.raises(ValueError, match="read-only"):
        prepare_workspace(spec)
    monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_flag=os.ST_RDONLY))
    prepare_workspace(spec)
    output = Path(spec["cwd"])
    original = mount / "checkpoints" / Path(spec["binding"]["checkpoint"]["path"]).relative_to(".models")
    assert (output / "checkpoint.pt").read_bytes() == original.read_bytes()
    assert (output / "home/.sapien/physx").resolve() == mount / "assets/maniskill/physx"
    assert (project / spec["source"]["path"]).is_file()


def test_frozen_visual_registry_uses_only_weights_inside_its_revision(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from local_platform.maniskill_execution.visual import installed
    checkpoints = tmp_path / "checkpoints"
    checkpoints.mkdir()
    registry = checkpoints / "maniskill-visual.json"
    weight = checkpoints / "policy.pt"
    weight.write_bytes(b"fixture")
    monkeypatch.setenv("SIM_PLATFORM_FROZEN_MODEL_ROOT", str(tmp_path))
    monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_flag=os.ST_RDONLY))
    registry.write_text(json.dumps({"selected": {"path": "policy.pt"}}))
    assert installed(tmp_path)["selected"]["path"] == str(weight)
    registry.write_text(json.dumps({"selected": {"path": "../outside.pt"}}))
    with pytest.raises(ValueError, match="checkpoint"):
        installed(tmp_path)
    (checkpoints / "alias.pt").symlink_to(weight)
    registry.write_text(json.dumps({"selected": {"path": "alias.pt"}}))
    with pytest.raises(ValueError, match="checkpoint"):
        installed(tmp_path)


def test_external_runtime_root_does_not_allow_linked_model_escape(private_inputs, tmp_path, monkeypatch):
    installation = Path(private_inputs["project"])
    checkpoint = installation / private_inputs["binding"]["checkpoint"]["path"]
    outside = tmp_path / "outside-checkpoint.pt"
    checkpoint.rename(outside)
    checkpoint.symlink_to(outside)
    monkeypatch.setenv("SIM_PLATFORM_RUNTIME_ROOT", str(installation))
    with pytest.raises(ValueError, match="regular project file"):
        prepare_workspace(private_inputs)
    assert not Path(private_inputs["cwd"]).exists()

def test_local_visual_registry_path_follows_checkpoint_directory(tmp_path, monkeypatch):
    from local_platform.maniskill_execution import visual

    monkeypatch.delenv("SIM_PLATFORM_RUNTIME_ROOT", raising=False)
    monkeypatch.setattr(visual, "frozen_model_root", lambda: None)
    project = tmp_path / "old"
    folder = project / ".models"
    folder.mkdir(parents=True)
    checkpoint = folder / "actor.pt"
    checkpoint.write_bytes(b"fixture")
    (folder / "maniskill-visual.json").write_text('{"rgb": {"path": "actor.pt"}}')
    monkeypatch.chdir(tmp_path)
    moved = tmp_path / "new"
    project.rename(moved)
    assert visual.installed(moved)["rgb"]["path"] == str(moved / ".models/actor.pt")
