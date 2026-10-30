"""Execute two unchanged definitions from the hash-bound official PPO source.

The official training/evaluation script imports optional training dependencies at
module scope. Only its original layer_init and entire Agent class are compiled;
no training setup, wrapper, optimizer or replacement network is executed here.
"""
from __future__ import annotations

import ast
import hashlib
import io
from pathlib import Path

import numpy as np

from .assets import CHECKPOINT_BYTES, CHECKPOINT_SHA256, SOURCE_SHA256


def load_agent_class(source_path, torch_module):
    source = Path(source_path)
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 1024**2:
        raise ValueError('PPO official source is missing or invalid')
    body = source.read_bytes()
    if hashlib.sha256(body).hexdigest() != SOURCE_SHA256:
        raise ValueError('PPO official source SHA256 differs')
    parsed = ast.parse(body, filename=str(source))
    definitions = [node for node in parsed.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
                   and node.name in {'layer_init', 'Agent'}]
    if ([node.name for node in definitions] != ['layer_init', 'Agent']
            or not isinstance(definitions[0], ast.FunctionDef) or not isinstance(definitions[1], ast.ClassDef)):
        raise ValueError('PPO official definitions are missing or duplicated')
    module = ast.Module(body=definitions, type_ignores=[])
    namespace = {'__name__': 'maniskill_official_ppo_v3_0_1', 'np': np, 'torch': torch_module,
                 'nn': torch_module.nn, 'Normal': torch_module.distributions.normal.Normal}
    exec(compile(module, str(source), 'exec'), namespace)
    return namespace['Agent']


def load_policy(assets, torch_module):
    # Deserialize exactly the bytes whose fixed digest was checked, closing the
    # verify/open gap without changing the installed source or checkpoint.
    path = Path(assets['checkpoint']['path'])
    if path.is_symlink() or path.stat().st_size != CHECKPOINT_BYTES:
        raise ValueError('PPO checkpoint size or path differs')
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != CHECKPOINT_SHA256:
        raise ValueError('PPO checkpoint SHA256 differs')
    Agent = load_agent_class(assets['source']['path'], torch_module)
    policy = Agent(42, 8, device='cpu')
    weights = torch_module.load(io.BytesIO(body), map_location='cpu', weights_only=True)
    expected = policy.state_dict()
    if (not isinstance(weights, dict) or set(weights) != set(expected)
            or any(not isinstance(value, torch_module.Tensor) or value.shape != expected[key].shape
                   or value.dtype != expected[key].dtype or not bool(torch_module.isfinite(value).all())
                   for key, value in weights.items())):
        raise ValueError('PPO checkpoint tensor schema or finite values differ')
    policy.load_state_dict(weights, strict=True)
    policy.eval()
    policy.requires_grad_(False)
    return policy
