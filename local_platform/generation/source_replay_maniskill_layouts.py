"""Explicit, data-only command layouts for pinned ManiSkill source replay.

The source stores requested normalized commands, including RL outputs outside
[-1, 1]. Layout handling never clips, pads, reorders or casts those commands.
"""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import xml.etree.ElementTree as ET

import numpy as np

PANDA_JOINTS = [f"panda_joint{index}" for index in range(1, 8)]
ANYMAL_JOINTS = ["LF_HAA", "RF_HAA", "LH_HAA", "RH_HAA", "LF_HFE", "RF_HFE",
                 "LH_HFE", "RH_HFE", "LF_KFE", "RF_KFE", "LH_KFE", "RH_KFE"]
DUAL_KEYS = ["panda_wristcam-0", "panda_wristcam-1"]


def source_layout(source):
    """Resolve only reviewed embodiment/controller combinations, never job kwargs."""
    mode, robot = source["control_mode"], source["robot_id"]
    name = source.get("action_layout")
    layout = {"robot_uids": robot, "agent_keys": [], "joint_delta_rad": .1,
              "gripper": True, "articulations": {"panda": 31}}
    if name is None and robot == "panda" and mode in {"pd_ee_delta_pos", "pd_joint_delta_pos"}:
        layout.update(id="panda-" + mode + ".v1", order=(PANDA_JOINTS if mode == "pd_joint_delta_pos"
                      else ["delta_tcp_x", "delta_tcp_y", "delta_tcp_z"]) + ["gripper_mimic"])
    elif name == "panda-stick-joint-delta.v1" and robot == "panda_stick" and mode == "pd_joint_delta_pos":
        if source["task_id"] != "PushT-v1":
            raise ValueError("Source layout task binding differs")
        layout.update(id=name, order=PANDA_JOINTS, gripper=False, articulations={"panda_stick": 27})
    elif name == "anymal-c-joint-delta.v1" and robot == "anymal_c" and mode == "pd_joint_delta_pos":
        if source["task_id"] != "AnymalC-Reach-v1":
            raise ValueError("Source layout task binding differs")
        layout.update(id=name, order=ANYMAL_JOINTS, gripper=False, joint_delta_rad=.225,
                      articulations={"anymal_c": 37})
    elif name == "dual-panda-wristcam-joint-delta.v1" and robot == "dual_panda_wristcam" and mode == "pd_joint_delta_pos":
        if source["task_id"] not in {"TwoRobotPickCube-v1", "TwoRobotStackCube-v1"}:
            raise ValueError("Source layout task binding differs")
        layout.update(id=name, robot_uids=["panda_wristcam", "panda_wristcam"], agent_keys=DUAL_KEYS,
                      order=[key + "/" + joint for key in DUAL_KEYS for joint in PANDA_JOINTS + ["gripper_mimic"]],
                      articulations={"panda_wristcam-agent-0": 31, "panda_wristcam-agent-1": 31})
    else:
        raise ValueError("Unsupported source replay embodiment/controller/layout")
    layout["dimension"] = len(layout["order"])
    layout["episode_control_mode"] = {key: mode for key in layout["agent_keys"]} if layout["agent_keys"] else mode
    return deepcopy(layout)


def native_robots(source):
    robots = source_layout(source)["robot_uids"]
    return robots if isinstance(robots, list) else [robots]


def robot_asset_identity(source, asset_root, package_asset_root, *, fresh=False):
    """Freeze complete bound robot trees, including meshes/material dependencies.

    Only the reviewed robot roots below are admitted. Hashing the whole robot
    tree also covers indirect texture references without executing mesh loaders.
    """
    from .source_replay import _cached_hash, file_hash
    from .source_replay_assets import validate_asset_references
    paths, urdfs = {}, {}
    for robot in native_robots(source):
        base = Path(asset_root if robot == "anymal_c" else package_asset_root).resolve()
        root = base / ("data/robots/anymal_c" if robot == "anymal_c" else "robots/panda")
        if root.is_symlink() or not root.is_dir() or not root.resolve().is_relative_to(base):
            raise ValueError("Missing or linked source replay robot asset root")
        root = root.resolve()
        relative = {"anymal_c": "urdf/anymal.urdf", "panda": "panda_v2.urdf",
                    "panda_stick": "panda_stick.urdf", "panda_wristcam": "panda_v3.urdf"}[robot]
        urdf = root / relative
        if urdf.is_symlink() or not urdf.is_file():
            raise ValueError("Missing or linked source replay robot URDF")
        urdfs[robot] = str(urdf)
        if urdf.stat().st_size > 4 * 1024**2:
            raise ValueError("Source replay robot URDF exceeds the parsing budget")
        try:
            model = ET.parse(urdf)
        except ET.ParseError as exc:
            raise ValueError("Invalid source replay robot URDF") from exc
        references = []
        for node in model.iter():
            if node.tag not in {"mesh", "texture"} or not node.get("filename"):
                continue
            reference = (urdf.parent / node.get("filename")).resolve()
            if not reference.is_relative_to(root) or not reference.is_file():
                raise ValueError("Source replay robot URDF asset reference escapes or is missing")
            references.append(reference)
        validate_asset_references(references, root)
        if str(root) in paths:
            continue
        files = {}
        for path in sorted(root.rglob("*")):
            if path.is_symlink():
                raise ValueError("Source replay robot assets must not contain symbolic links")
            if path.is_file():
                before = path.stat()
                stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                digest = file_hash(path) if fresh else _cached_hash(str(path), stamp)
                after = path.stat()
                if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                    raise ValueError("Source replay robot asset changed during verification")
                files[path.relative_to(root).as_posix()] = {"size_bytes": before.st_size, "sha256": digest}
        if not files:
            raise ValueError("Missing source replay robot asset files")
        paths[str(root)] = files
    return {"robot_uids": source_layout(source)["robot_uids"], "asset_root": str(Path(asset_root).resolve()),
            "package_asset_root": str(Path(package_asset_root).resolve()), "urdf_paths": urdfs, "trees": paths}


def verify_robot_assets(source, expected):
    current = robot_asset_identity(source, expected["asset_root"], expected["package_asset_root"], fresh=True)
    if current != expected:
        raise ValueError("Source replay robot assets differ from the frozen execution identity")
    return current


def validate_metadata(source, metadata, layout):
    env = metadata["env_info"]
    if env["env_id"] != source["task_id"] or env["env_kwargs"]["control_mode"] != source["control_mode"]:
        raise ValueError("Source task/controller binding differs")
    binding = source.get("source_metadata_binding")
    if binding is not None and any(metadata.get(key) != value for key, value in binding.items()):
        raise ValueError("Source collection metadata differs from its fixed binding")
    for item in metadata["episodes"]:
        if item["control_mode"] != layout["episode_control_mode"] or item["reset_kwargs"]:
            raise ValueError("Unsupported source controller or reset options")


def validate_trajectory(group, item, source, layout):
    actions = group["actions"]
    steps = item["elapsed_steps"]
    if (not isinstance(steps, int) or isinstance(steps, bool) or steps <= 0 or
            actions.shape != (steps, layout["dimension"]) or actions.dtype != np.dtype("float32") or
            "env_states" not in group):
        raise ValueError("Incomplete native ManiSkill source trajectory/action layout")
    if not np.isfinite(actions[:]).all():
        raise ValueError("Nonfinite official source action")
    states = group["env_states"]
    count = [0]

    def visit(_, value):
        if hasattr(value, "shape"):
            count[0] += 1
            if (len(value.shape) != 2 or value.shape[0] != steps + 1 or not value.shape[1] or
                    value.dtype.kind not in "fiu" or not np.isfinite(value[0]).all()):
                raise ValueError("Source state requires finite complete T+1 native state")

    states.visititems(visit)
    if not count[0]:
        raise ValueError("Source state requires complete T+1 native state")
    if source.get("action_layout"):
        articulations = states.get("articulations")
        if articulations is None or set(articulations) != set(layout["articulations"]):
            raise ValueError("Source articulation binding differs")
        for key, width in layout["articulations"].items():
            if articulations[key].shape != (steps + 1, width):
                raise ValueError("Source articulation state shape differs")


def validate_native_space(space, layout):
    """Before using upstream flattening, require its exact agent order and sizes."""
    if layout["agent_keys"]:
        spaces = getattr(space, "spaces", {})
        if list(spaces) != layout["agent_keys"]:
            raise ValueError("Native multi-agent action order differs from the frozen source layout")
        selected = list(spaces.values())
        widths = [8, 8]
    else:
        selected, widths = [space], [layout["dimension"]]
    for item, width in zip(selected, widths):
        if tuple(item.shape) != (width,) or not np.all(np.asarray(item.low) == -1) or not np.all(np.asarray(item.high) == 1):
            raise ValueError("Native normalized action shape/bounds differ from the frozen source layout")


def command_profile(source, layout):
    joint = source["control_mode"] == "pd_joint_delta_pos"
    processing = (f"joint deltas [-{layout['joint_delta_rad']},{layout['joint_delta_rad']}] rad"
                  if joint else "xyz deltas [-0.1,0.1] m in root translation frame")
    if layout["gripper"]:
        processing += "; gripper mimic target [-0.01,0.04] m per arm"
    return {"order": layout["order"], "units": ["normalized_requested"] * layout["dimension"],
            "mode": "native " + source["control_mode"] + "; exact source command submitted",
            "native_processing": "controller clips coordinates to [-1,1] then scales to " + processing,
            "native_action_layout": layout["id"],
            "native_agent_order": layout["agent_keys"],
            "applied_at": "one native env.step per transition"}
