"""Task preflight freezes metadata, never claims to qualify a native environment."""
from pathlib import Path
import subprocess
import sys

import pytest

from local_platform.robocasa_execution import io, probe, runner


def test_probe_freezes_requested_order_and_code_without_constructing(monkeypatch, tmp_path):
    calls = []

    def inspect(source, task, split):
        calls.append((source, task, split))
        return source, {}, {"task_id": task, "profile": io.PROFILE, "split": split, "horizon": 450}

    monkeypatch.setattr(probe, "inspect_runtime", inspect)
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    value = probe.probe_runtime(tmp_path, ["CloseToasterOvenDoor", "NavigateKitchen"], "pretrain")
    assert value["identity_scope"] == "preconstruction"
    assert list(value["identities"]) == ["CloseToasterOvenDoor", "NavigateKitchen"]
    assert [task for _, task, _ in calls] == list(value["identities"])
    assert "probe.py" in value["platform_source_sha256"]
    runner._validate_runtime(value, value["sha256"], [
        {"task_id": task, "max_steps": 450} for task in value["identities"]], "pretrain")


@pytest.mark.parametrize("tasks", [[], ["same", "same"], [None], [""], [str(x) for x in range(51)]])
def test_probe_rejects_invalid_task_sets_before_inspection(monkeypatch, tmp_path, tasks):
    monkeypatch.setattr(probe, "inspect_runtime", lambda *_: pytest.fail("Must not inspect"))
    with pytest.raises(ValueError):
        probe.probe_runtime(tmp_path, tasks, "pretrain")


def test_probe_rejects_source_alias(monkeypatch, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(source, target_is_directory=True)
    monkeypatch.setattr(probe, "inspect_runtime", lambda *_: pytest.fail("Must not inspect"))
    with pytest.raises(ValueError, match="canonical"):
        probe.probe_runtime(alias, ["CloseToasterOvenDoor"], "pretrain")


def test_probe_import_does_not_load_native_or_model_libraries():
    result = subprocess.run([sys.executable, "-c", "import sys; "
                             "import local_platform.robocasa_execution.probe; "
                             "assert not {'robocasa','robosuite','mujoco','gymnasium','jax','torch','sapien'} & set(sys.modules)"],
                            cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
