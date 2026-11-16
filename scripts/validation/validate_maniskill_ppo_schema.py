"""Compare fixed official PPO actors on synthetic states, without a simulator.

This checks checkpoint compatibility with both official Agent definitions. It
does not establish evaluation-loop equivalence, native success, or a score.
Run with the isolated ManiSkill interpreter and CUDA_VISIBLE_DEVICES empty.
"""
import argparse
import ast
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

from local_platform.maniskill_execution.native import verified_bytes
from local_platform.native.cpu_resources import assigned_cpu_threads


def agent_class(source, filename):
    import numpy as np
    import torch
    from torch import nn
    from torch.distributions.normal import Normal
    # Import only these original definitions, avoiding module __main__, optional
    # training integrations and simulator creation. Neither definition is edited.
    tree = ast.parse(source, filename=filename)
    selected = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.ClassDef))
                and node.name in {"layer_init", "Agent"}]
    if {node.name for node in selected} != {"layer_init", "Agent"} or len(selected) != 2:
        raise ValueError("Official PPO definition structure changed")
    scope = {"np": np, "torch": torch, "nn": nn, "Normal": Normal}
    exec(compile(ast.Module(body=selected, type_ignores=[]), filename, "exec"), scope)
    return scope["Agent"]


def validate(root):
    import torch
    root = Path(root).resolve(strict=True)
    catalog_path = root / "config/runtime-specs/maniskill/ppo-checkpoints.json"
    catalog_bytes = catalog_path.read_bytes()
    catalog = json.loads(catalog_bytes)
    basic = agent_class(verified_bytes(root, catalog["native_evaluator"]), catalog["native_evaluator"]["path"])
    fast = agent_class(verified_bytes(root, catalog["training_evaluator"]), catalog["training_evaluator"]["path"])
    torch.set_num_threads(assigned_cpu_threads())
    records = []
    for entry in catalog["checkpoints"]:
        checkpoint = verified_bytes(root, entry["checkpoint"])
        verified_bytes(root, entry["metadata"])
        weights = torch.load(io.BytesIO(checkpoint), map_location="cpu", weights_only=True)
        observations = weights["actor_mean.0.weight"].shape[1]
        actions = weights["actor_mean.6.weight"].shape[0]
        if actions != entry["action_dimension"] or observations != entry["observation_dimension"]:
            raise ValueError(f"Policy dimensions differ from checkpoint binding: {entry['id']}")
        env = SimpleNamespace(single_observation_space=SimpleNamespace(shape=(observations,)),
                              single_action_space=SimpleNamespace(shape=(actions,)))
        first, second = basic(env), fast(observations, actions, device="cpu")
        first.load_state_dict(weights, strict=True)
        second.load_state_dict(weights, strict=True)
        first.eval()
        second.eval()
        states = torch.linspace(-1, 1, 17 * observations).reshape(17, observations)
        with torch.no_grad():
            expected = second.actor_mean(states)
            actual = first.get_action(states, deterministic=True)
        torch.testing.assert_close(actual, expected, rtol=0, atol=0)
        if not torch.isfinite(actual).all():
            raise ValueError(f"Nonfinite policy output: {entry['id']}")
        records.append({"id": entry["id"], "observation_dimension": observations,
                        "action_dimension": actions, "fixture_states": len(states),
                        "max_absolute_difference": float((actual - expected).abs().max()),
                        "checkpoint_sha256": entry["checkpoint"]["sha256"]})
    return {"catalog_sha256": hashlib.sha256(catalog_bytes).hexdigest(), "device": "cpu",
            "input_source": "synthetic_state_fixture", "checkpoint_actor_compatibility": records,
            "native_execution_validated": False, "evaluation_loop_equivalence_validated": False,
            "official_score_comparable": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--cpu-threads",type=int,help="Optional per-task CPU budget; default follows the pool")
    args = parser.parse_args()
    import os
    from scripts.validation.resource_pool import diagnostic_lease
    with diagnostic_lease(args.output.with_suffix('.capacity'), 'ppo_schema', mode='cpu_shared',
                          cpu_threads=args.cpu_threads) as lease:
        os.environ.update(lease.child_environment())
        report = validate(args.project_root)
    with args.output.open("x") as stream:
        json.dump(report, stream, indent=2)
    print(f"Matched {len(report['checkpoint_actor_compatibility'])} fixed checkpoint actors on CPU fixtures")
