"""Native commands preserve the official loop and isolate writable outputs."""
import hashlib
import json
from pathlib import Path

import pytest

from local_platform.maniskill_execution.native import CATALOG, invocation, prepare_workspace

ROOT = Path(__file__).resolve().parents[2]
PUSH = "maniskill-ppo.PushCube-v1.pd_joint_delta_pos"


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
