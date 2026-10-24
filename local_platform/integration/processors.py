"""Historical LIBERO v1 conversion helpers and numerical geometry primitives.

New evaluations exchange integration.schema contracts. Checkpoint-specific
encoding and action decoding live in vla.checkpoint_bridge. The legacy helpers
below remain solely to inspect historical v1 behavior; they must not be used by
the generic runner or native benchmark adapters.
"""
from __future__ import annotations

import numpy as np

from .bindings import validate_binding
from local_platform.vla.profile import OBSERVATIONS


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


def decode_source_action(action):
    """Decode LIBERO OSC controller units, not model-normalized latent actions.

Pinned robosuite osc_pose.json: xyz scale .05 m, axis-angle scale .5 rad.
The installed model adapters have already applied their official normalization
and gripper transform. Native Panda -1 means open and +1 means close.
"""
    action = _finite(action, (7,), "LIBERO source command")
    if np.any(np.abs(action) > 1.000001):
        raise ValueError("Source command exceeds its registered [-1,1] bounds")
    action = np.clip(action, -1., 1.)
    return {"delta_position": (action[:3] * .05).astype(np.float32),
            "delta_rotation": (action[3:6] * .5).astype(np.float32),
            "gripper_open": float((1. - action[6]) / 2.)}


def _image(value, orientation):
    image = np.asarray(value)
    if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3 or min(image.shape[:2]) < 1:
        raise ValueError("Camera must be a real uint8 HWC RGB image")
    if image.shape[:2] != (256, 256):
        from PIL import Image
        image = np.asarray(Image.fromarray(image).resize((256, 256), Image.Resampling.BILINEAR))
    if orientation == "upright":
        # The original adapters rotate native LIBERO pixels by 180 degrees.
        # Invert that input convention here so unrelated cameras remain upright.
        image = image[::-1, ::-1]
    elif orientation != "libero_raw":
        raise ValueError("Camera orientation must be declared, not guessed")
    return np.ascontiguousarray(image)


def encode_observation(observation, plan):
    """Map actual robot observations into the frozen checkpoint input profile.

The optional wrist fallback reuses real pixels and is declared in BindingPlan.
No object/goal truth, synthetic image, or missing robot state is invented.
"""
    validate_binding(plan)
    if not isinstance(observation, dict):
        raise ValueError("Canonical observation must be a dictionary")
    images = observation.get("images")
    if not isinstance(images, dict) or "front" not in images:
        raise ValueError("A real front camera is required")
    wrist = images.get("wrist")
    if wrist is None:
        if plan.get("camera_fallback") != "reuse_real_camera":
            raise ValueError("A wrist camera or registered real-camera fallback is required")
        wrist = images["front"]
    orientation = observation.get("image_orientation")
    position = _finite(observation.get("ee_position"), (3,), "ee_position")
    quaternion = unit_quaternion(observation.get("ee_quaternion"))
    if "gripper_qpos" in observation:
        if orientation != "libero_raw":
            raise ValueError("Raw Panda joint positions are only accepted from declared LIBERO observations")
        gripper = _finite(observation["gripper_qpos"], (2,), "Panda gripper_qpos")
    else:
        opening = observation.get("gripper_open")
        if (isinstance(opening, (bool, np.bool_)) or not isinstance(opening, (int, float, np.integer, np.floating))
                or not np.isfinite(opening) or not 0 <= opening <= 1):
            raise ValueError("Measured gripper opening fraction must be in [0,1]")
        # Explicit virtual Panda input encoding, derived from measured opening.
        gripper = np.array([.04 * opening, -.04 * opening])
    result = {"agentview_image": _image(images["front"], orientation),
              "robot0_eye_in_hand_image": _image(wrist, orientation),
              "robot0_eef_pos": position.astype(np.float32),
              "robot0_eef_quat": quaternion.astype(np.float32),
              "robot0_gripper_qpos": gripper.astype(np.float32)}
    validate_model_observation(result)
    return result


def validate_model_observation(observation):
    if not isinstance(observation, dict) or set(observation) != set(OBSERVATIONS):
        raise ValueError("Model input must contain exactly the registered camera and state tensors")
    for name, (dtype, shape) in OBSERVATIONS.items():
        value = observation[name]
        if not isinstance(value, np.ndarray) or value.dtype != np.dtype(dtype) or value.shape != shape or not np.isfinite(value).all():
            raise ValueError(f"Invalid model input tensor {name}")
    unit_quaternion(observation["robot0_eef_quat"])
    return observation
