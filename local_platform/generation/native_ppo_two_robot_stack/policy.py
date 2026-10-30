"""Strict TwoRobotStackCube checkpoint binding using the unchanged official Agent loader."""
from __future__ import annotations

import hashlib
import io
from pathlib import Path

from ..native_ppo.official import load_agent_class
from .assets import MODES


def load_policy(assets, torch):
    fixed = MODES[assets['control_mode']]
    path = Path(assets['checkpoint']['path'])
    if path.is_symlink() or path.stat().st_size != fixed['checkpoint_bytes']:
        raise ValueError('TwoRobotStackCube PPO checkpoint path/size differs')
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != fixed['checkpoint_sha256']:
        raise ValueError('TwoRobotStackCube PPO checkpoint SHA256 differs from the selected controller')
    Agent = load_agent_class(assets['source']['path'], torch)
    policy = Agent(76, fixed['action_dimension'], device='cpu')
    weights = torch.load(io.BytesIO(body), map_location='cpu', weights_only=True)
    expected = policy.state_dict()
    if (not isinstance(weights, dict) or set(weights) != set(expected)
            or any(not isinstance(value, torch.Tensor) or value.shape != expected[key].shape
                   or value.dtype != expected[key].dtype or not bool(torch.isfinite(value).all())
                   for key, value in weights.items())):
        raise ValueError('TwoRobotStackCube PPO checkpoint tensor schema or finite values differ')
    policy.load_state_dict(weights, strict=True)
    policy.eval()
    policy.requires_grad_(False)
    return policy
