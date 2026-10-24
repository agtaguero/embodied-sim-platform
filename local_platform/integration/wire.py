"""Bounded, pickle-free generic IO over the existing replay-safe RPC v2.

The transport already supports named typed tensors. One UTF-8 JSON metadata
tensor describes semantics; images remain raw uint8 tensors at native size.
No checkpoint fields or action dimensions are part of this codec.
"""
from __future__ import annotations

import json

import numpy as np

from local_platform.rpc import policy_pb2 as p
from .schema import canonical_json, validate_observation, validate_action

METADATA_NAME = "robot_observation_metadata"
ACTION_NAME = "robot_action"


def _json_tensor(name, value):
    data = canonical_json(value)
    return p.Tensor(name=name, dtype=p.UINT8, shape=[len(data)], data=data)


def _read_json(tensor, name):
    if (tensor.name != name or tensor.dtype != p.UINT8 or list(tensor.shape) != [len(tensor.data)]
            or not 1 <= len(tensor.data) <= 1024 * 1024):
        raise ValueError(f"Invalid bounded JSON tensor {name}")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate metadata key")
            result[key] = value
        return result
    try:
        return json.loads(tensor.data, object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON value")))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Invalid robot IO metadata JSON") from exc


def observation_to_tensors(observation):
    validate_observation(observation)
    metadata = {**observation, "images": {}}
    pixels = []
    for name, camera in sorted(observation["images"].items()):
        tensor_name = "image/" + name
        value = np.ascontiguousarray(camera["data"])
        metadata["images"][name] = {**{k: v for k, v in camera.items() if k != "data"}, "tensor": tensor_name}
        pixels.append(p.Tensor(name=tensor_name, dtype=p.UINT8, shape=value.shape, data=value.tobytes()))
    return [_json_tensor(METADATA_NAME, metadata), *pixels]


def observation_from_tensors(tensors):
    by_name = {tensor.name: tensor for tensor in tensors}
    if len(by_name) != len(tensors) or METADATA_NAME not in by_name or not 2 <= len(tensors) <= 17:
        raise ValueError("Robot observation has missing or duplicate tensors")
    observation = _read_json(by_name.pop(METADATA_NAME), METADATA_NAME)
    if not isinstance(observation, dict) or not isinstance(observation.get("images"), dict):
        raise ValueError("Observation metadata must describe its cameras")
    for name, camera in observation["images"].items():
        if not isinstance(camera, dict) or "data" in camera or camera.get("tensor") != "image/" + name:
            raise ValueError("Camera metadata must reference its own pixel tensor")
        tensor = by_name.pop(camera.pop("tensor"), None)
        if (tensor is None or tensor.dtype != p.UINT8 or len(tensor.shape) != 3 or tensor.shape[2] != 3
                or not all(1 <= d <= 8192 for d in tensor.shape[:2])
                or int(np.prod(tensor.shape)) != len(tensor.data)):
            raise ValueError("Camera tensor shape, dtype or byte count differs from its metadata")
        camera["data"] = np.frombuffer(tensor.data, dtype=np.uint8).reshape(tuple(tensor.shape)).copy()
    if by_name:
        raise ValueError("Observation contains unreferenced tensors")
    return validate_observation(observation)


def action_to_tensor(action):
    return _json_tensor(ACTION_NAME, validate_action(action))


def action_from_tensor(tensor):
    return validate_action(_read_json(tensor, ACTION_NAME))
