"""Serve the registered, deterministic PickCube RGB SAC actor on the policy CPU."""
from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import sys

import numpy as np

from local_platform.native.policy_rpc import serve

from .paired_policy import SOCKET


def load_policy(mount, checkpoint_id):
    import torch

    if checkpoint_id != "rgb-sac":
        raise ValueError("Unknown paired visual checkpoint")
    if mount.resolve(strict=True) != mount or not os.statvfs(mount).f_flag & os.ST_RDONLY:
        raise ValueError("A read-only visual checkpoint revision is required")
    registry = mount / "maniskill-visual.json"
    if registry.resolve(strict=True) != registry:
        raise ValueError("Visual checkpoint registry escaped its revision")
    model = json.loads(registry.read_bytes())[checkpoint_id]
    relative = Path(model["path"])
    if relative.is_absolute() or ".." in relative.parts or model["tasks"] != ["PickCube-v1"] or model["action_adapter"] != "panda_ee_delta_pos":
        raise ValueError("Invalid paired PickCube RGB SAC binding")
    path = mount / relative
    if path.resolve(strict=True) != path:
        raise ValueError("Visual checkpoint escaped its revision")
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if digest != model["sha256"]:
        raise ValueError("Visual checkpoint differs from its registered SHA-256")
    actor = torch.jit.load(io.BytesIO(payload), map_location="cpu").eval()
    proof = {"checkpoint_id": checkpoint_id, "checkpoint_sha256": digest,
             "device": "cpu", "torch": str(torch.__version__), "policy_action_dimension": 4}
    return actor, proof


def main():
    import torch

    operation, checkpoint_id = sys.argv[1:3]
    torch.set_num_threads(int(os.environ["OMP_NUM_THREADS"]))
    actor, proof = load_policy(Path(os.environ["SIM_PLATFORM_INPUT_ROOT"]) / "model/checkpoints", checkpoint_id)
    if operation == "inspect":
        print(json.dumps(proof))
        return
    if operation != "serve":
        raise ValueError("Unknown visual policy operation")

    def forward(observations, instruction):
        frame = observations["rgb/base_camera"]
        if frame.dtype != np.uint8 or frame.ndim != 4 or frame.shape[0] != 1 or frame.shape[-1] != 3:
            raise ValueError("Expected one native RGB camera frame")
        values = {key: torch.from_numpy(tensor) for key, tensor in observations.items()}
        with torch.inference_mode():
            action = actor(values, instruction).numpy()
        if action.shape != (1, 4) or action.dtype != np.float32 or not np.isfinite(action).all():
            raise ValueError("Invalid RGB SAC action")
        return action

    serve(SOCKET, sys.argv[3], {"forward": forward}, ready=lambda: None, timeout_seconds=int(sys.argv[4]))


if __name__ == "__main__":
    main()
