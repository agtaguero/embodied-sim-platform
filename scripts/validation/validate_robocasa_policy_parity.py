"""Compare RoboCasa's published inference graph with the platform graph.

This diagnostic uses one verified checkpoint load and a recorded native camera /
state fixture. It executes the original data-config classes and the original
policy factory's return expression, without importing its training dependencies.
Weight loading is shared, not independently verified by a second native loader.
No simulator, official score, or cross-process reproducibility is claimed.
"""
from __future__ import annotations

import abc
import argparse
import ast
import dataclasses
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
from typing import Protocol

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts/QA"))

from _pi05_common import official_functions, sha256


def original_configuration(binding):
    import tyro
    from typing_extensions import override
    from openpi import transforms
    from openpi.models import model, pi0_config, tokenizer
    from openpi.policies import robocasa_policy
    from openpi.shared import normalize

    source = Path(binding["source_root"])
    config_path = source / "src/openpi/training/config.py"
    factory_path = source / "src/openpi/policies/policy_config.py"
    namespace = {"__name__": __name__, "abc": abc, "dataclasses": dataclasses,
                 "Protocol": Protocol, "tyro": tyro, "override": override,
                 "_model": model, "pi0_config": pi0_config, "_tokenizer": tokenizer,
                 "_transforms": transforms, "robocasa_policy": robocasa_policy}
    official_functions(config_path, {
        "AssetsConfig", "DataConfig", "GroupFactory", "ModelTransformFactory",
        "DataConfigFactory", "LeRobotRobocasaDataConfig",
    }, namespace)
    configs = [node for node in ast.walk(ast.parse(config_path.read_text()))
               if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
               and node.func.id == "TrainConfig" and any(
                   item.arg == "name" and isinstance(item.value, ast.Constant)
                   and item.value.value == "pi05_pretrain_human300" for item in node.keywords)]
    if len(configs) != 1:
        raise ValueError("Expected one published RoboCasa checkpoint config")
    model_expression = next(item.value for item in configs[0].keywords if item.arg == "model")
    config = eval(compile(ast.Expression(model_expression), str(config_path), "eval"), namespace)
    if any(getattr(config, key) != value for key, value in binding["config"].items()):
        raise ValueError("Platform architecture differs from the published config")
    stats = normalize.load(Path(binding["model_root"]) / "assets")
    # Supply the checkpoint stats to bypass training-dataset metadata acquisition.
    # The original class still constructs all inference transforms and defaults.
    data = namespace["LeRobotRobocasaDataConfig"](
        base_config=namespace["DataConfig"](norm_stats=stats))
    return SimpleNamespace(model=config, data=data, assets_dirs=Path("."), policy_metadata={}), stats, [config_path, factory_path]


def original_graph(backend, binding):
    from openpi import transforms
    from openpi.policies import policy

    train_config, stats, sources = original_configuration(binding)
    config_path, factory_path = sources
    data = train_config.data.create(train_config.assets_dirs, train_config.model)
    factory = next(node for node in ast.parse(factory_path.read_text()).body
                   if isinstance(node, ast.FunctionDef) and node.name == "create_trained_policy")
    returns = [node for node in factory.body if isinstance(node, ast.Return)]
    if len(returns) != 1:
        raise ValueError("Published policy factory return changed")
    # Evaluate the unchanged construction expression against the already loaded
    # model. Do not patch upstream methods or repeat a large checkpoint load.
    graph = eval(compile(ast.Expression(returns[0].value), str(factory_path), "eval"), {
        "_policy": policy, "model": backend.policy._model, "transforms": transforms,
        "repack_transforms": transforms.Group(), "default_prompt": None,
        "data_config": data, "norm_stats": stats, "sample_kwargs": None,
        "train_config": train_config,
        "is_pytorch": False, "pytorch_device": None,
    })
    return graph, [config_path, factory_path]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qualification", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)

    import numpy as np
    from local_platform.robocasa_execution import native_input
    from local_platform.robocasa_execution.policy import Pi05Backend, decode_observation, model_input

    qualification = json.loads(args.qualification.read_text())
    directory = args.qualification.parent
    for name in ("robocasa-binding.json", "robocasa-observation.json"):
        path = directory / name
        if sha256(path) != qualification["evidence_sha256"][str(path)]:
            raise ValueError("Recorded qualification evidence changed: " + name)
    binding = json.loads((directory / "robocasa-binding.json").read_text())
    backend = Pi05Backend(binding)  # Verifies every source/weight byte and runtime.
    native, sources = original_graph(backend, binding)
    observation = decode_observation(json.loads((directory / "robocasa-observation.json").read_text()))
    inputs = model_input(observation, backend.image_tools)
    packet = native_input.encode(inputs)
    decoded = native_input.decode(packet)
    transport_equal = all(np.array_equal(inputs[key], decoded[key]) for key in inputs)
    native_inputs = native._input_transform(dict(inputs))
    platform_inputs = backend.policy._input_transform(dict(decoded))
    tree = backend.jax.tree
    left, structure = tree.flatten(native_inputs)
    right, other_structure = tree.flatten(platform_inputs)
    inputs_equal = structure == other_structure and all(
        np.array_equal(a, b) for a, b in zip(left, right, strict=True))
    actions, timings, rng_keys = {}, {}, {}
    for branch in ("native", "platform"):
        values, seconds, keys = [], [], []
        for index in range(3):
            if branch == "platform" and index == 2:
                backend.reset()  # Original evaluator does not rewind the RNG at reset.
            started = time.monotonic()
            with backend.jax.default_device(backend.device):
                value = (native.infer(inputs)["actions"] if branch == "native"
                         else backend.predict_native(packet)["actions"])
            value = np.asarray(value).copy()
            if value.shape != (50, 12) or not np.isfinite(value).all():
                raise ValueError("Unexpected RoboCasa action chunk")
            values.append(value)
            seconds.append(time.monotonic() - started)
            rng = native._rng if branch == "native" else backend.policy._rng
            keys.append(np.asarray(backend.jax.random.key_data(rng)).tolist())
            print(json.dumps({"branch": branch, "call": index, "seconds": seconds[-1]}), flush=True)
        actions[branch], timings[branch], rng_keys[branch] = np.stack(values), seconds, keys
    np.savez(args.output / "actions.npz", **actions)
    equal = (actions["native"].dtype == actions["platform"].dtype == np.float64
             and bool(np.array_equal(actions["native"], actions["platform"])))
    passed = transport_equal and inputs_equal and equal and rng_keys["native"] == rng_keys["platform"]
    report = {
        "schema": "robocasa-policy-parity.v2", "status": "equal" if passed else "different",
        "scope": __doc__, "policy_loads": 1, "real_forwards": 6,
        "qualification_sha256": sha256(args.qualification), "binding_sha256": backend.identity_sha256,
        "script_sha256": sha256(__file__), "observation_sha256": packet["observation_sha256"],
        "sources": {str(path.relative_to(ROOT)): sha256(path) for path in sources},
        "transport_exact": transport_equal, "transformed_inputs_exact": inputs_equal,
        "transformed_leaves": len(left), "float64_actions_exact": equal,
        "raw_actions_equal": bool(np.array_equal(actions["native"], actions["platform"])),
        "native_dtype": str(actions["native"].dtype), "platform_dtype": str(actions["platform"].dtype),
        "shape": list(actions["platform"].shape), "rng_keys": rng_keys, "seconds": timings,
        "max_absolute_difference": float(np.max(np.abs(actions["native"] - actions["platform"]))),
        "actions_sha256": sha256(args.output / "actions.npz"),
        "independent_weight_loading_verified": False, "official_evaluation_verified": False,
        "cross_process_reproducibility_verified": False,
    }
    (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
