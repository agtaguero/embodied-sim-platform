"""Restricted, real continuous-control baseline. This is not a VLA adapter.

Only the policy process, validation process and external trainer may import this
module. Environment workers use policy_client and never open model artifacts.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
from safetensors.numpy import load

ALGORITHM = "linear-tanh-v1"
IO_PROFILE = "inverted-pendulum-state-v1"
TASK_ID = "InvertedPendulum-v5"
MAX_WEIGHTS_BYTES = 1024 * 1024


def linear_tanh_action(W: np.ndarray, b: np.ndarray, observation: np.ndarray) -> np.ndarray:
    """Shared PolicyIO forward for the external trainer and isolated policy server."""
    observation = np.asarray(observation)
    if observation.shape != (4,) or observation.dtype != np.dtype("float32"):
        raise ValueError("proprio must have float32 shape (4,)")
    if not np.isfinite(observation).all():
        raise ValueError("proprio contains non-finite values")
    if W.shape != (1, 4) or b.shape != (1,) or not np.isfinite(W).all() or not np.isfinite(b).all():
        raise ValueError("Invalid linear-tanh weights")
    # Float64 accumulation avoids float32 overflow for finite inputs/weights.
    z = W.astype(np.float64) @ observation.astype(np.float64) + b
    action = (3.0 * np.tanh(z)).astype("<f4")
    if not np.isfinite(action).all() or np.any(np.abs(action) > 3.0):
        raise ValueError("Prediction is outside the registered action space")
    return action


def canonical_manifest_hash(manifest: dict) -> str:
    data = json.dumps(manifest, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def _read_bounded(path: str | Path, maximum: int) -> bytes:
    with Path(path).open("rb") as stream:
        raw = stream.read(maximum + 1)
    if len(raw) > maximum:
        raise ValueError(f"Artifact exceeds {maximum} bytes")
    if not raw:
        raise ValueError("Artifact is empty")
    return raw


class LinearTanhPolicy:
    """One action = 3*tanh(W @ proprio + b), loaded only from safetensors."""

    def __init__(self, weights_path: str | Path, manifest_path: str | Path):
        self.manifest = json.loads(_read_bounded(manifest_path, 65536))
        if not isinstance(self.manifest, dict):
            raise ValueError("Manifest must be an object")
        for key, expected in (("algorithm", ALGORITHM), ("task_id", TASK_ID), ("io_profile_id", IO_PROFILE)):
            if self.manifest.get(key) != expected:
                raise ValueError(f"Unsupported manifest {key}")
        if not isinstance(self.manifest.get("id"), str) or not self.manifest["id"]:
            raise ValueError("Manifest requires a model id")
        self.manifest_sha256 = canonical_manifest_hash(self.manifest)
        raw = _read_bounded(weights_path, MAX_WEIGHTS_BYTES)
        self.weights_sha256 = hashlib.sha256(raw).hexdigest()
        if self.weights_sha256 != self.manifest.get("weights_sha256"):
            raise ValueError("Weights SHA256 does not match the manifest")
        # safetensors contains bounded typed arrays, never executable pickle.
        tensors = load(raw)
        if set(tensors) != {"W", "b"}:
            raise ValueError("Weights must contain exactly W and b")
        for name, shape in (("W", (1, 4)), ("b", (1,))):
            value = tensors[name]
            if value.dtype != np.dtype("float32") or value.shape != shape:
                raise ValueError(f"{name} must have float32 shape {shape}")
            if not np.isfinite(value).all():
                raise ValueError(f"{name} contains non-finite values")
            value.flags.writeable = False
        self.W, self.b = tensors["W"], tensors["b"]

    def predict(self, observation: np.ndarray) -> np.ndarray:
        return linear_tanh_action(self.W, self.b, observation)

    def validation_report(self) -> dict:
        golden_inputs = [[0., 0., 0., 0.], [.1, -.02, .3, -.4], [-.3, .12, -.2, .7]]
        return {
            "valid": True,
            "algorithm": ALGORITHM,
            "model_kind": "continuous_control_baseline",
            "task_id": TASK_ID,
            "io_profile_id": IO_PROFILE,
            "weights_sha256": self.weights_sha256,
            "manifest_sha256": self.manifest_sha256,
            "tensors": {"W": {"dtype": "float32", "shape": [1, 4]}, "b": {"dtype": "float32", "shape": [1]}},
            "golden": [{"observation": x, "action": self.predict(np.asarray(x, dtype="<f4")).tolist()} for x in golden_inputs],
        }
