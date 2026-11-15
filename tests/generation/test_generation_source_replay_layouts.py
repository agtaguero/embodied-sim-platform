import copy
from collections import OrderedDict
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.generation import source_replay
from local_platform.generation import source_replay_maniskill_layouts as layouts


EXPANSION = [source for source in source_replay.definitions() if source.get("action_layout")]


def make_source(tmp_path, source):
    layout = layouts.source_layout(source)
    meta = copy.deepcopy(source["source_metadata_binding"])
    meta["episodes"] = [{"episode_id": 0, "episode_seed": 123, "elapsed_steps": 2,
                         "control_mode": layout["episode_control_mode"], "reset_kwargs": {},
                         "success": True, "fail": True}]
    (tmp_path / "trajectory.json").write_text(json.dumps(meta))
    with h5py.File(tmp_path / "trajectory.h5", "w") as data:
        group = data.create_group("traj_0")
        group.create_dataset("actions", data=np.arange(2 * layout["dimension"], dtype=np.float32).reshape(2, -1))
        articulations = group.create_group("env_states/articulations")
        for key, width in layout["articulations"].items():
            articulations.create_dataset(key, data=np.zeros((3, width), np.float32))
    return layout, meta


@pytest.mark.parametrize("source", EXPANSION, ids=lambda source: source["task_id"])
def test_explicit_source_dimensions_and_initial_state_contract(tmp_path, source):
    layout, _ = make_source(tmp_path, source)
    assert layout["dimension"] == {"anymal_c": 12, "panda_stick": 7, "dual_panda_wristcam": 16}[source["robot_id"]]
    assert source_replay.inspect_source(source, tmp_path) == [
        {"key": "traj_0", "seed": 123, "steps": 2, "source_success": True}]
    # A success label (even contradictory fail=True) is provenance, not admission.
    with h5py.File(tmp_path / "trajectory.h5", "a") as data:
        key = next(iter(layout["articulations"]))
        group = data["traj_0/env_states/articulations"]
        del group[key]
        group.create_dataset(key, data=np.zeros((2, layout["articulations"][key]), np.float32))
    with pytest.raises(ValueError, match="T\\+1"):
        source_replay.inspect_source(source, tmp_path)


@pytest.mark.parametrize("mutation", ["dimension", "dtype", "nonfinite_action", "nonfinite_initial", "articulation"])
def test_source_layout_refuses_malformed_actions_or_initial_state(tmp_path, mutation):
    source = next(source for source in EXPANSION if source["robot_id"] == "panda_stick")
    make_source(tmp_path, source)
    with h5py.File(tmp_path / "trajectory.h5", "a") as data:
        group = data["traj_0"]
        if mutation in {"dimension", "dtype"}:
            del group["actions"]
            group.create_dataset("actions", data=np.zeros((2, 8 if mutation == "dimension" else 7),
                                  np.float32 if mutation == "dimension" else np.float64))
        elif mutation == "nonfinite_action":
            group["actions"][1, 0] = np.nan
        elif mutation == "nonfinite_initial":
            group["env_states/articulations/panda_stick"][0, 0] = np.inf
        else:
            group["env_states/articulations"].move("panda_stick", "panda")
    with pytest.raises(ValueError):
        source_replay.inspect_source(source, tmp_path)


@pytest.mark.parametrize("mutation", ["controller", "agent_order", "reset", "source_commit", "sim_backend", "robot_binding"])
def test_source_metadata_binding_rejects_incompatible_replay(tmp_path, mutation):
    source = copy.deepcopy(next(source for source in EXPANSION if source["task_id"] == "TwoRobotPickCube-v1"))
    _, meta = make_source(tmp_path, source)
    if mutation == "controller":
        meta["episodes"][0]["control_mode"] = "pd_joint_delta_pos"
    elif mutation == "agent_order":
        meta["episodes"][0]["control_mode"] = {"panda_wristcam-1": "pd_joint_delta_pos", "panda_wristcam-2": "pd_joint_delta_pos"}
    elif mutation == "reset":
        meta["episodes"][0]["reset_kwargs"] = {"options": {"model_ids": ["another"]}}
    elif mutation == "source_commit":
        meta["commit_info"]["commit_id"] = "changed"
    elif mutation == "sim_backend":
        meta["env_info"]["env_kwargs"]["sim_backend"] = "physx_cpu"
    else:
        source["robot_id"] = "panda"
    (tmp_path / "trajectory.json").write_text(json.dumps(meta))
    with pytest.raises(ValueError):
        source_replay.inspect_source(source, tmp_path)


def box(size):
    return SimpleNamespace(shape=(size,), low=-np.ones(size), high=np.ones(size))


def test_native_multi_agent_order_shape_and_bounds_are_frozen():
    source = next(source for source in EXPANSION if source["robot_id"] == "dual_panda_wristcam")
    layout = layouts.source_layout(source)
    valid = SimpleNamespace(spaces=OrderedDict((key, box(8)) for key in layouts.DUAL_KEYS))
    layouts.validate_native_space(valid, layout)
    reversed_space = SimpleNamespace(spaces=OrderedDict(reversed(list(valid.spaces.items()))))
    with pytest.raises(ValueError, match="order differs"):
        layouts.validate_native_space(reversed_space, layout)
    valid.spaces[layouts.DUAL_KEYS[0]] = box(7)
    with pytest.raises(ValueError, match="shape/bounds"):
        layouts.validate_native_space(valid, layout)
    valid.spaces[layouts.DUAL_KEYS[0]] = box(8)
    valid.spaces[layouts.DUAL_KEYS[0]].high[0] = 2
    with pytest.raises(ValueError, match="shape/bounds"):
        layouts.validate_native_space(valid, layout)


def test_profiles_distinguish_joint_units_and_absent_grippers():
    for source in EXPANSION:
        layout = layouts.source_layout(source)
        profile = layouts.command_profile(source, layout)
        assert len(profile["order"]) == layout["dimension"]
        assert profile["units"] == ["normalized_requested"] * layout["dimension"]
        if source["robot_id"] in {"anymal_c", "panda_stick"}:
            assert not any("gripper" in name for name in profile["order"])
        if source["robot_id"] == "anymal_c":
            assert "[-0.225,0.225]" in profile["native_processing"]


@pytest.mark.parametrize("mutation", ["content", "added", "removed", "symlink"])
def test_robot_asset_identity_detects_mutation_and_rejects_links(tmp_path, mutation):
    source = next(source for source in EXPANSION if source["robot_id"] == "anymal_c")
    root = tmp_path / "assets/data/robots/anymal_c"
    root.mkdir(parents=True)
    mesh = root / "body.dae"
    mesh.write_text('<COLLADA/>')
    (root / "urdf").mkdir()
    (root / "urdf/anymal.urdf").write_text('<robot><mesh filename="../body.dae"/></robot>')
    fixed = layouts.robot_asset_identity(source, tmp_path / "assets", tmp_path / "package")
    assert layouts.verify_robot_assets(source, fixed) == fixed
    if mutation == "content":
        mesh.write_text('<COLLADA>changed</COLLADA>')
    elif mutation == "added":
        (root / "extra.urdf").write_bytes(b"unexpected")
    elif mutation == "removed":
        mesh.unlink()
    else:
        mesh.unlink()
        outside = tmp_path / "outside.dae"
        outside.write_text('<COLLADA/>')
        mesh.symlink_to(outside)
    with pytest.raises(ValueError):
        layouts.verify_robot_assets(source, fixed)


def test_source_replay_runtime_asset_check_does_not_freeze_unbound_robots(tmp_path):
    source = next(source for source in EXPANSION if source["robot_id"] == "panda_stick")
    panda = tmp_path / "package/robots/panda"
    panda.mkdir(parents=True)
    (panda / "panda_stick.urdf").write_text('<robot/>')
    other = tmp_path / "package/robots/other"
    other.mkdir()
    (other / "other.urdf").write_bytes(b"unbound")
    fixed = layouts.robot_asset_identity(source, tmp_path / "assets", tmp_path / "package")
    (other / "other.urdf").write_bytes(b"unrelated edit")
    assert layouts.verify_robot_assets(source, fixed) == fixed
    assert list(fixed["trees"]) == [str(panda)]


def test_robot_asset_roots_and_urdf_references_cannot_escape(tmp_path):
    source = next(source for source in EXPANSION if source["robot_id"] == "panda_stick")
    package = tmp_path / "package"
    root = package / "robots/panda"
    root.mkdir(parents=True)
    outside = tmp_path / "outside.obj"
    outside.write_bytes(b"external")
    (root / "panda_stick.urdf").write_text('malformed URDF')
    with pytest.raises(ValueError, match="Invalid.*URDF"):
        layouts.robot_asset_identity(source, tmp_path / "assets", package)
    (root / "panda_stick.urdf").write_text(f'<robot><mesh filename="{outside}"/></robot>')
    with pytest.raises(ValueError, match="reference escapes"):
        layouts.robot_asset_identity(source, tmp_path / "assets", package)
    (root / "panda_stick.urdf").write_text('<robot/>')
    (package / "robots").rename(tmp_path / "outside-robots")
    (package / "robots").symlink_to(tmp_path / "outside-robots")
    with pytest.raises(ValueError, match="asset root"):
        layouts.robot_asset_identity(source, tmp_path / "assets", package)


@pytest.mark.native
def test_pinned_upstream_flatten_wrapper_preserves_all_16_commands(tmp_path):
    runtime = Path(__file__).resolve().parents[2] / ".runtimes/envs/generation-maniskill/bin/python"
    if not runtime.is_file():
        pytest.skip("Pinned ManiSkill runtime is not installed")
    # This imports the installed wrapper but never constructs a simulator/GPU scene.
    script = '''
import numpy as np
import gymnasium as gym
from mani_skill.utils.wrappers.flatten import FlattenActionSpaceWrapper
class NativeSpaceOnly(gym.Env):
    num_envs = 1
    single_action_space = gym.spaces.Dict({key: gym.spaces.Box(-1, 1, (8,), np.float32) for key in ["panda_wristcam-0", "panda_wristcam-1"]})
    action_space = single_action_space
wrapped = FlattenActionSpaceWrapper(NativeSpaceOnly())
commands = np.array([-2., -.5, 0., .25, .5, .75, 1., 2., -3., -1., -.25, 0., .25, .5, 1., 3.], np.float32)
before = commands.copy()
result = wrapped.action(commands)
assert list(result) == ["panda_wristcam-0", "panda_wristcam-1"]
for i, value in enumerate(result.values()):
    assert value.dtype == commands.dtype and value.shape == (1, 8)
    assert np.array_equal(value[0], before[8*i:8*i+8])
assert np.array_equal(commands, before)
print("exact native 16-to-8+8 wrapper passed")
'''
    home = tmp_path / "runtime-home"
    home.mkdir()
    env = dict(os.environ, HOME=str(home), XDG_CACHE_HOME=str(home / "cache"),
               XDG_CONFIG_HOME=str(home / "config"), MS_ASSET_DIR=str(home / "assets"),
               CUDA_VISIBLE_DEVICES="", PYTHONDONTWRITEBYTECODE="1")
    # A fresh isolated HOME rebuilds Matplotlib's font cache while importing the
    # pinned wrapper. This checks action preservation, not cold-start latency.
    result = subprocess.run([str(runtime), "-B", "-c", script], env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    assert "exact native 16-to-8+8 wrapper passed" in result.stdout
