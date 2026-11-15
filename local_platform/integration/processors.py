"""Shared physical geometry and native LIBERO tensor validation."""
from __future__ import annotations

import numpy as np

from local_platform.integration.native_profile import OBSERVATIONS


def _finite(value, shape, name):
    array = np.asarray(value, dtype=np.float64)
    if array.shape != shape or not np.isfinite(array).all():
        raise ValueError(f"{name} must be finite with shape {shape}")
    return array


def unit_quaternion(value):
    quat = _finite(value, (4,), "xyzw quaternion")
    norm = float(np.linalg.norm(quat))
    if norm < 1e-8 or abs(norm - 1.) > .05:
        raise ValueError("Quaternion is not a valid unit rotation")
    return quat / norm


def _multiply(left, right):
    lv, lw, rv, rw = left[:3], left[3], right[:3], right[3]
    return np.concatenate((lw * rv + rw * lv + np.cross(lv, rv), [lw * rw - np.dot(lv, rv)]))


def rotvec_to_quaternion(vector):
    vector = _finite(vector, (3,), "rotation vector")
    angle = float(np.linalg.norm(vector))
    factor = .5 if angle < 1e-10 else np.sin(angle / 2.) / angle
    return np.concatenate((vector * factor, [np.cos(angle / 2.)]))


def quaternion_to_matrix(quaternion):
    x, y, z, w = unit_quaternion(quaternion)
    return np.array([[1 - 2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                     [2*(x*y+z*w), 1 - 2*(x*x+z*z), 2*(y*z-x*w)],
                     [2*(x*z-y*w), 2*(y*z+x*w), 1 - 2*(x*x+y*y)]])


def compose_delta_pose(position, quaternion, delta_position, delta_rotation, frame="world"):
    """Compose a pose increment with explicit world/root or local/body semantics."""
    position = _finite(position, (3,), "position")
    quaternion = unit_quaternion(quaternion)
    translation = _finite(delta_position, (3,), "delta_position")
    rotation = rotvec_to_quaternion(delta_rotation)
    if frame in {"world", "root"}:
        result_position, result_rotation = position + translation, _multiply(rotation, quaternion)
    elif frame in {"local", "body"}:
        result_position = position + quaternion_to_matrix(quaternion) @ translation
        result_rotation = _multiply(quaternion, rotation)
    else:
        raise ValueError("Unknown delta pose reference frame")
    return result_position.astype(np.float32), unit_quaternion(result_rotation).astype(np.float32)


def validate_model_observation(observation):
    if not isinstance(observation, dict) or set(observation) != set(OBSERVATIONS):
        raise ValueError("Model input must contain exactly the registered camera and state tensors")
    for name, (dtype, shape) in OBSERVATIONS.items():
        value = observation[name]
        if not isinstance(value, np.ndarray) or value.dtype != np.dtype(dtype) or value.shape != shape or not np.isfinite(value).all():
            raise ValueError(f"Invalid model input tensor {name}")
    unit_quaternion(observation["robot0_eef_quat"])
    return observation
