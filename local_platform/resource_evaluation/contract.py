"""Frozen, explicit transfer conditions for saved Panda pushing instances."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math

from local_platform.integration.checkpoint_mapping import SOURCE_REFERENCE

SCHEMA = "composed-model-evaluation-contract.v1"
HORIZONS = {"pi05-libero": (10, 5), "groot17-libero10": (16, 8), "oft-libero10": (8, 8)}
CAMERAS = {
    "resolution": [256, 256], "channels": "RGB", "dtype": "uint8", "origin": "top-left",
    "overview": {"selection": "compiled_camera_0_else_frozen_free_camera",
                 "lookat": [.35, 0., .2], "distance": 1.8, "azimuth": 135., "elevation": -30.},
    "wrist": {"parent_body": "hand", "position_m": [.06, 0., .04],
              "forward": [-.25, 0., 1.], "up": [0., 1., 0.],
              "vertical_fov_degrees": 70., "near_m": .01, "far_m": 10.,
              "construction": "render-only hand-mounted camera; normalized local forward; identical stereo pair"},
}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def build_contract(*, max_steps, policy_seed, instruction_text, algorithm, capture=True,
                   control_period_seconds, instruction_locale="en"):
    if type(max_steps) is not int or not 1 <= max_steps <= 600:
        raise ValueError("max_steps must be an integer in [1,600]")
    if type(policy_seed) is not int or not 0 <= policy_seed <= 2**32-1:
        raise ValueError("policy_seed must be a uint32, independent of the saved physical seed")
    if not isinstance(instruction_text, str) or not instruction_text.strip() or len(instruction_text.encode()) > 65536:
        raise ValueError("A bounded, nonempty frozen instruction is required")
    if algorithm not in HORIZONS:
        raise ValueError("Only the three registered public VLA checkpoints are supported")
    if type(capture) is not bool:
        raise ValueError("capture must be boolean")
    if instruction_locale not in {"en", "zh", "und"}:
        raise ValueError("instruction_locale must be en, zh or und")
    if (type(control_period_seconds) not in (int, float) or not math.isfinite(control_period_seconds)
            or not .001 <= control_period_seconds <= .1):
        raise ValueError("Native control period must be in [.001,.1] seconds")
    prediction, execution = HORIZONS[algorithm]
    value = {
        "schema_version": SCHEMA, "max_steps": max_steps, "policy_seed": policy_seed,
        "instruction_text": instruction_text, "instruction_locale": instruction_locale,
        "instruction_source": "frozen evaluation instruction; saved task resource and snapshot remain unchanged",
        "algorithm": algorithm, "capture": capture,
        "profile": "composed-panda-two-camera-6dof-fixed-gripper.v1",
        "io_profile_id": "libero-raw-two-camera-v1", "classification": "EXPERIMENTAL_TRANSFER",
        "cameras": deepcopy(CAMERAS),
        "observation": {"robot_base_body": "link0", "tcp_body": "hand", "tcp_offset_m": [0., 0., .1034],
            "pose": "measured TCP position and hand orientation; virtual LIBERO world from measured robot base",
            "quaternion": "xyzw; nearest frozen source-reference hemisphere",
            "gripper": "virtual Panda [+opening_m,-opening_m] from measured two finger positions",
            "pixels": "two distinct actual renders rotated 180 degrees to invert existing checkpoint input convention",
            "privileged_state": "excluded from model inputs; physical predicate and audit only"},
        "virtual_source_reference": deepcopy(SOURCE_REFERENCE),
        "action": {"translation_scale_m": .05, "rotation_scale_rad": .5,
            "reference": "current measured TCP pose", "rotation": "world-frame rotation vector left-multiplied with measured hand quaternion",
            "controller": "damped six-axis Jacobian IK; seven position servos",
            "max_joint_target_increment_rad": .06, "ik_iterations": 35,
            "gripper_mask": {"source_index": 6, "source_semantics": "-1 open, +1 close",
                             "applied": "frozen auxiliary_controls", "required": {"actuator8": 0.}}},
        "timing": {"source_control_period_seconds": .05, "native_control_period_seconds": float(control_period_seconds),
            "prediction_horizon": prediction, "execution_horizon": execution,
            "chunk_owner": "unchanged policy runtime", "inference": "real forward at chunk start; remaining actions consume the same model chunk",
            "execution": "one source action per saved-task control tick; no period rescaling or extra physics warmup",
            "period_matches_source": math.isclose(control_period_seconds, .05, rel_tol=0, abs_tol=1e-12)},
        "success": {"definition": "saved task goal, displacement, height, speed, support and observed robot contact predicates",
                    "consecutive_steps": 5, "expert_phase_dependency": False},
        "initialization": "exact saved mjSTATE_INTEGRATION; no initialize, reset, warmup, resampling or expert execution",
    }
    return {**value, "sha256": digest(value)}


def validate_contract(value):
    if not isinstance(value, dict):
        raise ValueError("Evaluation contract must be a dictionary")
    try:
        expected = build_contract(**{key: value[key] for key in
            ("max_steps", "policy_seed", "instruction_text", "instruction_locale", "algorithm", "capture")},
            control_period_seconds=value["timing"]["native_control_period_seconds"])
    except (KeyError, TypeError) as exc:
        raise ValueError("Incomplete evaluation contract") from exc
    if value != expected:
        raise ValueError("Evaluation contract differs from its frozen supported semantics")
    return value
