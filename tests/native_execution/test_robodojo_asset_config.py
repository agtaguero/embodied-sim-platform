"""Derived native robot files are required, bound to roots, and never repaired silently."""
import hashlib
from pathlib import Path

import pytest

from local_platform.robodojo.asset_config import robot_configurations


@pytest.fixture
def asset(tmp_path):
    relative = "Assets/Robots/x5/curobo_tmp.yml"
    template = tmp_path / relative
    template.parent.mkdir(parents=True)
    template.write_text("robot_cfg:\n  urdf_path: ${ASSETS_PATH}/Assets/Robots/x5/X5A.urdf\nplanner:\n  frame_bias: [0, 0, 0]\n")
    files = [{"path": relative, "sha256": hashlib.sha256(template.read_bytes()).hexdigest()}]
    return tmp_path, files, template.with_name("curobo.yml")


def test_missing_config_fails_read_only_preflight_and_setup_is_idempotent(asset):
    root, files, target = asset
    with pytest.raises(ValueError, match="--initialize-native"):
        robot_configurations(root, files)
    assert not target.exists()
    initialized = robot_configurations(root, files, initialize=True)
    before = target.stat()
    assert robot_configurations(root, files) == initialized
    assert robot_configurations(root, files, initialize=True) == initialized
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    assert str(root) in target.read_text() and "${ASSETS_PATH}" not in target.read_text()


def test_modified_config_is_not_overwritten_or_admitted(asset):
    root, files, target = asset
    robot_configurations(root, files, initialize=True)
    target.write_text("foreign planner configuration")
    for initialize in (False, True):
        with pytest.raises(ValueError, match="differs from its verified template"):
            robot_configurations(root, files, initialize=initialize)
    assert target.read_text() == "foreign planner configuration"


def test_template_mutation_and_unverified_templates_are_rejected(asset):
    root, files, _ = asset
    Path(root / files[0]["path"]).write_text("changed")
    with pytest.raises(ValueError, match="template changed"):
        robot_configurations(root, files, initialize=True)
    with pytest.raises(ValueError, match="lacks the native x5"):
        robot_configurations(root, [])


def test_symlink_to_another_environment_cannot_supply_generated_config(asset):
    root, files, target = asset
    other = root / "other-environment.yml"
    other.write_text("foreign")
    target.symlink_to(other)
    with pytest.raises(ValueError, match="symlink"):
        robot_configurations(root, files, initialize=True)
    assert other.read_text() == "foreign"
