"""Opt-in model boundary for the pinned LIBERO benchmark task session.

Rendering stays at the benchmark's 128 pixels. The existing checkpoints accept
256-pixel tensors, so this declared resize belongs to their model preprocessing.
It does not change benchmark observations or the frozen physical IO mapping.
"""
from __future__ import annotations

import hashlib
import json


PROFILE = "libero-benchmark-default.v1"
RUNTIME_RELEASE = "local-vla-policy.v4"


def configuration(config):
    """Require a complete frozen protocol before enabling the new lifecycle."""
    protocol = config.get("evaluation_protocol")
    if protocol is None:
        return None
    if not isinstance(protocol, dict):
        raise ValueError("Benchmark policy protocol must be an object")
    conditions = protocol.get("protocol_execution", {})
    if conditions.get("profile_id") != PROFILE:
        raise ValueError("Unsupported benchmark policy execution profile")
    encoded = json.dumps(protocol, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    plan = config.get("integration_plan", {})
    seed = protocol.get("seed")
    binding = conditions.get("seed_binding", {})
    if (hashlib.sha256(encoded).hexdigest() != config.get("evaluation_protocol_sha256")
            or protocol.get("integration_plan_sha256") != plan.get("sha256")
            or protocol.get("benchmark_id") != "libero" or plan.get("benchmark_id") != "libero"
            or not protocol.get("task_id") or protocol["task_id"] != plan.get("task_id")
            or protocol.get("policy_lifecycle") != "task_session"
            or protocol.get("native_camera_size") != 128
            or type(seed) is not int or not 0 <= seed < 2**31
            or binding.get("rule") != "task_session_seed_once" or binding.get("policy_seed") != seed
            or config.get("max_contexts") != 1
            or config.get("binding", {}).get("policy_runtime_release_id") != RUNTIME_RELEASE):
        raise ValueError("Frozen benchmark policy lifecycle, seed, camera or identity differs")
    return {"profile_id": PROFILE, "task_id": protocol["task_id"], "seed": seed,
            "lifecycle": "seed_once_after_validation_then_history_reset_per_episode",
            "native_camera_size": 128, "checkpoint_camera_size": 256,
            "camera_preprocessing": "model_side_PIL_bilinear_128_to_256_preserve_raw_orientation"}


def resize_benchmark_rgb(pixels):
    """Declared checkpoint preprocessing; native camera rendering stays at 128."""
    import numpy as np
    from PIL import Image
    if not isinstance(pixels, np.ndarray) or pixels.dtype != np.uint8 or pixels.shape != (128, 128, 3):
        raise ValueError("Benchmark checkpoint requires native 128 RGB pixels")
    return np.array(Image.fromarray(pixels).resize((256, 256), Image.Resampling.BILINEAR), copy=True)


def checkpoint_observation(observation):
    """Copy only image containers; preserve the original native observation."""
    images = observation["images"]
    roles = [camera["role"] for camera in images.values()]
    if sorted(roles) != ["front", "wrist"]:
        raise ValueError("Benchmark checkpoint requires one native front and wrist camera")
    prepared = dict(observation)
    prepared["images"] = {}
    for name, camera in images.items():
        pixels = camera["data"]
        if camera["orientation"] != "libero_raw":
            raise ValueError("Benchmark checkpoint requires raw native 128 RGB cameras")
        prepared["images"][name] = {**camera, "data": resize_benchmark_rgb(pixels)}
    return prepared
