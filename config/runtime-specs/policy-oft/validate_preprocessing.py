"""Compare our preprocessing against exact pinned upstream function bodies.

Uses real raw LIBERO observations; imports no environment in the policy process.
Only selected reference functions are compiled to avoid upstream dataset imports.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    import numpy as np
    import tensorflow as tf
    from PIL import Image
    sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / ".sim-platform-root").is_file())))
    from local_platform.vla.oft import SOURCE_REVISION, UNNORM_KEY, _verify_checkout, _prepare_image, _prepare_state
    _verify_checkout(args.source, SOURCE_REVISION)
    env = {"np": np, "tf": tf, "Image": Image, "math": math, "OPENVLA_IMAGE_SIZE": 224,
           "ACTION_PROPRIO_NORMALIZATION_TYPE": "bounds_q99",
           "NormalizationType": SimpleNamespace(BOUNDS="bounds", BOUNDS_Q99="bounds_q99")}
    def load_functions(path, names):
        tree = ast.parse(path.read_text())
        chosen = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        if {n.name for n in chosen} != set(names):
            raise AssertionError("Upstream reference function set changed")
        module = ast.Module(body=[ast.ImportFrom(module="__future__", names=[ast.alias(name="annotations")], level=0), *chosen], type_ignores=[])
        exec(compile(ast.fix_missing_locations(module), str(path), "exec"), env)
    load_functions(args.source / "experiments/robot/openvla_utils.py",
                   ["resize_image_for_policy", "crop_and_resize", "center_crop_image", "normalize_proprio"])
    load_functions(args.source / "experiments/robot/libero/libero_utils.py", ["quat2axisangle"])
    observation = dict(np.load(args.fixture, allow_pickle=False))
    before = {key: value.copy() for key, value in observation.items()}
    report = {"source_revision": SOURCE_REVISION, "fixture_sha256": hashlib.sha256(args.fixture.read_bytes()).hexdigest(), "cameras": {}}
    for key in ("agentview_image", "robot0_eye_in_hand_image"):
        reference = np.asarray(env["center_crop_image"](env["resize_image_for_policy"](observation[key][::-1, ::-1], 224)))
        actual = np.asarray(_prepare_image(observation[key]))
        np.testing.assert_array_equal(actual, reference)
        report["cameras"][key] = {"shape": list(actual.shape), "pixel_equal": True, "sha256": hashlib.sha256(actual.tobytes()).hexdigest()}
    stats = json.loads((args.checkpoint / "dataset_statistics.json").read_text())[UNNORM_KEY]["proprio"]
    raw = np.concatenate((observation["robot0_eef_pos"], env["quat2axisangle"](observation["robot0_eef_quat"].copy()), observation["robot0_gripper_qpos"]))
    reference_state = env["normalize_proprio"](raw, stats)
    actual_state = _prepare_state(observation, stats)
    np.testing.assert_array_equal(actual_state, reference_state)
    for key in before:
        np.testing.assert_array_equal(before[key], observation[key])
    report["state_equal"] = True
    report["observation_unmodified"] = True
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
