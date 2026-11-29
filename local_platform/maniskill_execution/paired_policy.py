"""Run the registered state PPO actor on the policy container's CPU."""
import ast
import hashlib
import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from local_platform.native.policy_rpc import serve

from .native import catalog_binding

SOCKET = Path("/run/sim-pair/control/ppo.sock")


def load_actor(root, binding, source, checkpoint):
    import torch

    body = (root / source["path"]).read_bytes()
    if hashlib.sha256(body).hexdigest() != source["sha256"]:
        raise ValueError("ManiSkill PPO actor source differs from registration")
    definitions = [node for node in ast.parse(body).body if isinstance(node, (ast.ClassDef, ast.FunctionDef))
                   and node.name in {"layer_init", "Agent"}]
    if [node.name for node in definitions] != ["layer_init", "Agent"]:
        raise ValueError("Missing official ManiSkill state PPO definitions")
    names = {"np": np, "torch": torch, "nn": torch.nn, "Normal": torch.distributions.Normal}
    exec(compile(ast.Module(body=definitions, type_ignores=[]), source["path"], "exec"), names)
    spaces = SimpleNamespace(single_observation_space=SimpleNamespace(shape=(binding["observation_dimension"],)),
                             single_action_space=SimpleNamespace(shape=(binding["action_dimension"],)))
    actor = names["Agent"](spaces)
    weights = torch.load(io.BytesIO(checkpoint), weights_only=True, map_location="cpu")
    for key, target in actor.state_dict().items():
        value = weights.get(key)
        if (not isinstance(value, torch.Tensor) or value.dtype != target.dtype or value.shape != target.shape
                or not torch.isfinite(value).all()):
            raise ValueError("PPO checkpoint tensor differs from the registered actor")
    actor.load_state_dict(weights, strict=True)
    actor.requires_grad_(False)
    return actor.eval()


def main():
    import sys
    import torch

    operation, checkpoint_id = sys.argv[1:3]
    root = Path(os.environ["SIM_PLATFORM_RUNTIME_ROOT"])
    binding, source = catalog_binding(root, checkpoint_id)
    mount = Path(os.environ["SIM_PLATFORM_INPUT_ROOT"]) / "model/checkpoints"
    if mount.resolve(strict=True) != mount or not os.statvfs(mount).f_flag & os.ST_RDONLY:
        raise ValueError("ManiSkill PPO requires a read-only checkpoint revision")
    item = binding["checkpoint"]
    path = mount / Path(item["path"]).relative_to(".models")
    if path.resolve(strict=True) != path or path.stat().st_size != item["size_bytes"]:
        raise ValueError("ManiSkill PPO checkpoint path or size differs")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != item["sha256"]:
        raise ValueError("ManiSkill PPO checkpoint digest differs")
    torch.set_num_threads(int(os.environ["OMP_NUM_THREADS"]))
    actor = load_actor(root, binding, source, data)
    report = {"checkpoint_id": checkpoint_id, "checkpoint_sha256": item["sha256"], "source_sha256": source["sha256"],
              "torch": str(torch.__version__), "device": str(next(actor.parameters()).device),
              "observation_dimension": binding["observation_dimension"], "action_dimension": binding["action_dimension"]}
    if operation == "inspect":
        print(json.dumps(report))
        return
    if operation != "serve":
        raise ValueError("Unknown PPO operation")

    def forward(state):
        if state.shape != (1, binding["observation_dimension"]) or state.dtype != np.float32 or not np.isfinite(state).all():
            raise ValueError("Expected one native finite float32 state")
        with torch.inference_mode():
            return actor.get_action(torch.from_numpy(state), deterministic=True).numpy()

    serve(SOCKET, sys.argv[3], {"forward": forward}, ready=lambda: None, timeout_seconds=int(sys.argv[4]))


if __name__ == "__main__":
    main()
