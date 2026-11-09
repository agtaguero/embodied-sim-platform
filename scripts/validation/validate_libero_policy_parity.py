"""Compare fixed native model calls and platform adapters on one loaded model.

This is a tensor-fixture diagnostic, not a simulator or official score. Each
branch starts from the same seed, makes two calls, resets episode history, then
makes a third call. RNG is never rewound between episodes within a branch.
Native commands and platform float32/bounded commands are both retained so
clipping or dtype conversion cannot be mistaken for raw output equivalence.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import runpy
import sys
import time
from types import SimpleNamespace as Namespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts/QA"))

from _pi05_common import official_functions


def native_oft(adapter, source, observation, instruction):
    import numpy as np
    import tensorflow as tf
    import torch
    from PIL import Image

    namespace = {"np": np, "tf": tf, "torch": torch, "Image": Image, "math": math,
                 "DEVICE": adapter.device, "OPENVLA_IMAGE_SIZE": 224,
                 **runpy.run_path(str(source / "prismatic/vla/constants.py"))}
    functions = {
        "experiments/robot/libero/libero_utils.py": {
            "get_libero_image", "get_libero_wrist_image", "quat2axisangle"},
        "experiments/robot/openvla_utils.py": {
            "resize_image_for_policy", "crop_and_resize", "center_crop_image",
            "check_image_format", "prepare_images_for_vla", "normalize_proprio", "get_vla_action"},
        "experiments/robot/robot_utils.py": {"normalize_gripper_action", "invert_gripper_action"},
        "experiments/robot/libero/run_libero_eval.py": {"prepare_observation", "process_action"},
    }
    for name, names in functions.items():
        official_functions(source / name, names, namespace)
    config = Namespace(center_crop=True, num_images_in_input=2, use_proprio=True,
                       unnorm_key="libero_10_no_noops")

    def predict():
        prepared, _ = namespace["prepare_observation"](
            {key: value.copy() for key, value in observation.items()}, 224)
        actions = namespace["get_vla_action"](
            config, adapter.model, adapter.processor, prepared, instruction,
            action_head=adapter.action_head, proprio_projector=adapter.proprio_projector)
        return np.stack([namespace["process_action"](action, "openvla") for action in actions])

    return predict, [source / name for name in functions]


def native_groot(adapter, source, observation, instruction):
    import numpy as np
    import torch

    namespace = {"np": np, "math": math, "gym": Namespace(Env=object), "PolicyWrapper": object}
    functions = {
        "gr00t/eval/sim/LIBERO/libero_env.py": {
            "LiberoEnv", "quat2axisangle", "normalize_gripper_action", "invert_gripper_action"},
        "gr00t/policy/gr00t_policy.py": {"Gr00tSimPolicyWrapper", "_sim_language_batch_to_sequence"},
    }
    for name, names in functions.items():
        official_functions(source / name, names, namespace)
    native_env = namespace["LiberoEnv"]
    flat = native_env._process_observation(Namespace(_task_description=instruction), observation)
    language_key = adapter._policy.language_key
    batched = {key: (value,) if key == language_key else np.asarray(value)[None, None]
               for key, value in flat.items()}

    def predict():
        with torch.inference_mode():
            actions, _ = namespace["Gr00tSimPolicyWrapper"]._get_action(
                Namespace(policy=adapter._policy), batched)
        commands = []

        def capture(action):
            commands.append(action.copy())
            return {}, 0., False, {}

        # Only the original command assembly/gripper path executes. No physics.
        boundary = Namespace(_env=Namespace(step=capture, check_success=lambda: False),
                             _process_observation=lambda value: value)
        for index in range(adapter.prediction_horizon):
            native_env.step(boundary, {key: value[0, index].copy() for key, value in actions.items()})
        return np.stack(commands)

    return predict, [source / name for name in functions]


def native_pi05(adapter, source, observation, instruction):
    import numpy as np
    from pi05_policy_diagnostic import official_example_inputs

    inputs, _, _ = official_example_inputs(observation, instruction)

    def predict():
        with adapter._jax.default_device(adapter._device):
            return np.asarray(adapter._policy.infer(inputs)["actions"])

    return predict, [source / "examples/libero/main.py"]


def sequence(adapter, predict, seed):
    import numpy as np

    adapter.reset(seed)
    actions, seconds = [], []
    for index in range(3):
        if index == 2:
            adapter.reset_episode()
        started = time.monotonic()
        value = np.asarray(predict()).copy()
        if value.shape != (adapter.prediction_horizon, 7) or not np.isfinite(value).all():
            raise ValueError("Unexpected native action shape or nonfinite values")
        actions.append(value)
        seconds.append(time.monotonic() - started)
        print(json.dumps({"call": index, "seconds": seconds[-1]}), flush=True)
    return np.stack(actions), seconds


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=("oft-libero10", "groot17-libero10", "pi05-libero"))
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    import numpy as np
    from local_platform.vla.artifacts import file_sha256
    from local_platform.vla.catalog import MODELS, paths
    from local_platform.vla.policy import VLAPolicy

    args.output.mkdir(parents=True, exist_ok=False)
    fixture = ROOT / ".local-data/vla-fixtures/libero10-task0-init0.npz"
    metadata = json.loads(fixture.with_suffix(".json").read_text())
    manifest = json.loads(args.manifest.read_text())
    if (file_sha256(fixture) != manifest["observation_fixture_sha256"]
            or file_sha256(fixture.with_suffix(".json")) != manifest["fixture_metadata_sha256"]):
        raise ValueError("Frozen native observation or language metadata changed")
    with np.load(fixture, allow_pickle=False) as values:
        observation = {key: values[key].copy() for key in values.files}
    policy = VLAPolicy({"vla_key": args.model, "manifest_path": str(args.manifest)})
    adapter = policy.native
    reference = {"oft-libero10": native_oft, "groot17-libero10": native_groot, "pi05-libero": native_pi05}
    native_call, sources = reference[args.model](
        adapter, paths(args.model)["source_path"], observation, metadata["instruction"])
    native, native_seconds = sequence(adapter, native_call, args.seed)
    platform, platform_seconds = sequence(
        adapter, lambda: policy.predict_chunk(observation, metadata["instruction"]), args.seed)
    bounded = np.clip(native, -1., 1.).astype(np.float32)
    np.savez(args.output / "actions.npz", native=native, platform=platform, bounded_native=bounded)
    equal = bool(np.array_equal(platform, bounded))
    report = {
        "schema": "libero-policy-parity.v1", "model": args.model,
        "status": "same_model_bounded_commands_equal" if equal else "different",
        "scope": __doc__, "seed": args.seed, "policy_loads": 1, "real_forwards": 6,
        "manifest_sha256": policy.manifest_sha256, "weights_sha256": policy.weights_sha256,
        "fixture_sha256": file_sha256(fixture), "script_sha256": file_sha256(__file__),
        "adapter_sha256": file_sha256(ROOT / "local_platform/vla" / (MODELS[args.model]["module"] + ".py")),
        "sources": {str(path.relative_to(ROOT)): file_sha256(path) for path in sources},
        "native_dtype": str(native.dtype), "platform_dtype": str(platform.dtype),
        "shape": list(platform.shape), "bounded_commands_exact": equal,
        "raw_commands_equal_values": bool(np.array_equal(native, platform)),
        "clipped_native_values": int(np.count_nonzero(np.abs(native) > 1)),
        "max_absolute_difference": float(np.max(np.abs(bounded - platform))),
        "native_seconds": native_seconds, "platform_seconds": platform_seconds,
        "actions_sha256": file_sha256(args.output / "actions.npz"),
        "official_evaluation_verified": False, "cross_process_reproducibility_verified": False,
    }
    (args.output / "summary.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report), flush=True)
    return 0 if equal else 1


if __name__ == "__main__":
    raise SystemExit(main())
