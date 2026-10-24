"""Robot IO contracts shared by policy and benchmark processes.

These contracts describe physical quantities, not checkpoint tensor layouts.
Only NumPy is required: importing them must never import a model or simulator.
"""
from __future__ import annotations

import json
import re

import numpy as np

OBSERVATION_SCHEMA = "robot-observation.v1"
ACTION_SCHEMA = "robot-action.v1"
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}\Z")


def _name(value, label):
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise ValueError(f"Invalid {label}")
    return value


def _vector(value, size=None, label="values"):
    try:
        raw = np.asarray(value)
        if raw.dtype.kind not in "fiu":
            raise ValueError("Physical values must be real numbers, not strings or booleans")
        result = np.asarray(value, dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid {label}") from exc
    if result.ndim != 1 or not 1 <= result.size <= 256 or not np.isfinite(result).all():
        raise ValueError(f"{label} must be a bounded finite vector")
    if size is not None and result.shape != (size,):
        raise ValueError(f"{label} must have {size} values")
    return result


def _pose(value):
    value = _vector(value, 7, "xyz/xyzw pose")
    if abs(np.linalg.norm(value[3:]) - 1.) > 1e-4:
        raise ValueError("Pose quaternion must be unit xyzw")
    return value


def jsonable(value):
    """Convert numerical metadata to JSON without coercing arbitrary objects."""
    if isinstance(value, np.ndarray):
        return value.tolist()
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, dict):
        if any(not isinstance(k, str) for k in value):
            raise ValueError("Metadata keys must be strings")
        return {k: jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise ValueError(f"Unsupported metadata value: {type(value).__name__}")


def canonical_json(value):
    return json.dumps(jsonable(value), sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _frame(group, frames=None):
    frame = _name(group.get("frame"), "reference frame")
    _name(group.get("reference_point"), "end-effector reference point")
    if frames is not None and frame != "world" and "world_from_" + frame not in frames:
        raise ValueError(f"No measured transform for frame {frame}")


def validate_observation(observation):
    """Validate named images, state groups and measured frame transforms."""
    if not isinstance(observation, dict) or observation.get("schema_version") != OBSERVATION_SCHEMA:
        raise ValueError("Unknown robot observation schema")
    images, state, frames = (observation.get(k) for k in ("images", "state", "frames"))
    if not isinstance(images, dict) or not 1 <= len(images) <= 16:
        raise ValueError("Observation requires 1..16 named real cameras")
    roles = []
    total_pixels = 0
    for name, camera in images.items():
        _name(name, "camera name")
        if not isinstance(camera, dict):
            raise ValueError("Camera must describe its pixels and convention")
        roles.append(_name(camera.get("role"), "camera role"))
        pixels = camera.get("data")
        if (not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8 or pixels.ndim != 3
                or pixels.shape[2] != 3 or not all(1 <= d <= 8192 for d in pixels.shape[:2])):
            raise ValueError("Camera pixels must be uint8 HWC RGB")
        total_pixels += pixels.nbytes
        if camera.get("orientation") not in {"upright", "libero_raw"}:
            raise ValueError("Camera orientation must be explicit")
    if len(roles) != len(set(roles)):
        raise ValueError("Camera roles must identify one camera unambiguously")
    if total_pixels > 30 * 1024 * 1024:
        raise ValueError("Observation camera payload exceeds the bounded transport")
    if not isinstance(frames, dict) or len(frames) > 32:
        raise ValueError("Observation requires a measured frame registry")
    for name, transform in frames.items():
        if not name.startswith("world_from_"):
            raise ValueError("Frame transforms must be named world_from_<frame>")
        _name(name[len("world_from_"):], "frame name")
        matrix = np.asarray(transform, dtype=np.float64)
        if (matrix.shape != (4, 4) or not np.isfinite(matrix).all()
                or not np.allclose(matrix[3], [0, 0, 0, 1], atol=1e-6, rtol=0)
                or not np.allclose(matrix[:3, :3].T @ matrix[:3, :3], np.eye(3), atol=1e-4, rtol=0)
                or not np.isclose(np.linalg.det(matrix[:3, :3]), 1., atol=1e-4)):
            raise ValueError("Frame transform must be a finite rigid world-from-frame matrix")
    if not isinstance(state, dict) or not 1 <= len(state) <= 64:
        raise ValueError("Observation requires named physical state groups")
    for name, group in state.items():
        _name(name, "state group")
        if not isinstance(group, dict):
            raise ValueError("State group must declare its kind and units")
        kind, units = group.get("kind"), group.get("units")
        if kind == "ee_pose":
            _pose(group.get("values"))
            _frame(group, frames)
            if units != "m,xyzw":
                raise ValueError("Pose units must be m,xyzw")
        elif kind == "gripper_opening":
            value = _vector(group.get("values"), 1)[0]
            if units != "fraction" or not 0 <= value <= 1:
                raise ValueError("Gripper opening must be a fraction: 0 closed, 1 open")
        elif kind in {"joint_position", "joint_velocity", "joint_effort"}:
            values = _vector(group.get("values"))
            names = group.get("joint_names")
            if (not isinstance(names, list) or len(names) != len(values) or len(set(names)) != len(names)
                    or any(not isinstance(n, str) or not _NAME.fullmatch(n) for n in names)):
                raise ValueError("Joint states require unique ordered joint names")
            allowed = {"joint_position": {"m", "rad"}, "joint_velocity": {"m/s", "rad/s"},
                       "joint_effort": {"N", "Nm"}}[kind]
            if units not in allowed:
                raise ValueError("Joint state units differ from their kind")
        else:
            raise ValueError(f"Unsupported physical state kind: {kind}")
    instruction = observation.get("instruction")
    if not isinstance(instruction, str) or not instruction.strip() or len(instruction.encode()) > 65536:
        raise ValueError("Observation requires a bounded nonempty instruction")
    provenance = observation.get("provenance")
    if not isinstance(provenance, dict) or not isinstance(provenance.get("benchmark"), str):
        raise ValueError("Observation must identify its native source")
    metadata = {**observation, "images": {k: {f: v for f, v in c.items() if f != "data"} for k, c in images.items()}}
    if len(canonical_json(metadata)) > 1024 * 1024:
        raise ValueError("Observation metadata exceeds 1 MiB")
    return observation


def validate_action(action):
    """Validate semantic commands. Execution support is checked by each adapter.

    Keeping joint/pose/delta/direction distinct prevents a dimension match from
    silently changing command meaning. Unsupported actuator kinds fail closed.
    """
    if not isinstance(action, dict) or action.get("schema_version") != ACTION_SCHEMA:
        raise ValueError("Unknown robot action schema")
    groups = action.get("groups")
    if not isinstance(groups, list) or not 1 <= len(groups) <= 32:
        raise ValueError("Action requires named actuator groups")
    names = []
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("Action group must declare semantics")
        names.append(_name(group.get("name"), "actuator group"))
        kind, units = group.get("kind"), group.get("units")
        values = _vector(group.get("values"))
        if kind in {"ee_delta_pose", "ee_pose"}:
            _frame(group)
            if kind == "ee_delta_pose":
                _vector(values, 6)
                if units != "m,rad" or group.get("reference") not in {"measured", "previous_target", "chunk_start"}:
                    raise ValueError("EE delta must declare m,rad units and its reference")
            else:
                _pose(values)
                if units != "m,xyzw" or group.get("reference") != "absolute":
                    raise ValueError("EE pose must declare absolute m,xyzw semantics")
        elif kind == "gripper_direction":
            if (values.shape != (1,) or values[0] not in (-1., 0., 1.)
                    or units != "direction" or group.get("positive") != "close"):
                raise ValueError("Gripper direction requires -1 open, 0 hold, +1 close")
        elif kind == "gripper_opening":
            if values.shape != (1,) or not 0 <= values[0] <= 1 or units != "fraction":
                raise ValueError("Gripper target must be an absolute opening fraction")
        elif kind in {"joint_position", "joint_delta", "joint_velocity", "joint_effort"}:
            joints = group.get("joint_names")
            if not isinstance(joints, list) or len(joints) != len(values) or len(set(joints)) != len(joints):
                raise ValueError("Joint commands require unique ordered joint names")
            for joint in joints:
                _name(joint, "joint name")
            allowed = {"joint_position": {"m", "rad"}, "joint_delta": {"m", "rad"},
                       "joint_velocity": {"m/s", "rad/s"}, "joint_effort": {"N", "Nm"}}[kind]
            if units not in allowed:
                raise ValueError("Joint command units differ from their kind")
            if kind == "joint_delta" and group.get("reference") not in {"measured", "previous_target", "chunk_start"}:
                raise ValueError("Joint delta requires an explicit reference")
        elif kind == "base_twist":
            _vector(values, 6)
            _name(group.get("frame"), "base twist frame")
            if units != "m/s,rad/s":
                raise ValueError("Base twist requires physical velocity units")
        else:
            raise ValueError(f"Unsupported action kind: {kind}")
    if len(names) != len(set(names)):
        raise ValueError("Duplicate actuator group")
    period = action.get("sample_period_s")
    if isinstance(period, bool) or not isinstance(period, (int, float)) or not np.isfinite(period) or not 0 < period <= 60:
        raise ValueError("Action must declare a finite positive source sample period")
    if "source_observation_seq" in action:
        sequence = action["source_observation_seq"]
        if type(sequence) is not int or not 1 <= sequence < 2**64:
            raise ValueError("Action source observation sequence must be a positive integer")
    # Source output is optional audit data, never an execution input.
    if "source" in action:
        source = action["source"]
        if not isinstance(source, dict) or not isinstance(source.get("profile"), str):
            raise ValueError("Action source must identify its checkpoint output profile")
        _vector(source.get("values"))
    if len(canonical_json(action)) > 1024 * 1024:
        raise ValueError("Semantic action exceeds 1 MiB")
    return action
