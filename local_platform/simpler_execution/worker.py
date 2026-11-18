"""Invoke the original parser and evaluator, replacing only the policy object."""
import argparse
import hashlib
import importlib
import json
import os
from pathlib import Path
import sys

from local_platform.native.policy_rpc import Client, NativePolicy
from local_platform.native.runtime_tools import native_tools
from local_platform.vla.octo import verify_source
from . import matching
from .native import SOURCE_REVISION, invocation


def evaluate_grid(evaluator, policy, args, output, limit):
    """Observe completed native episodes without restarting the policy RNG."""
    import numpy as np

    class PrefixComplete(Exception):
        pass

    original = evaluator.run_maniskill2_eval_single_episode
    outcomes = []

    def record(**kwargs):
        index = len(outcomes)
        if index == limit:
            raise PrefixComplete
        kwargs["logging_dir"] = str(output / "native-results" / f"episode-{index:04d}")
        success = original(**kwargs)
        if not isinstance(success, (bool, np.bool_)):
            raise ValueError("Expected native boolean success")
        row = {"episode_index": index, "success": bool(success),
               "robot_init_xy": [float(kwargs[k]) for k in ("robot_init_x", "robot_init_y")],
               "robot_init_quat": [float(v) for v in kwargs["robot_init_quat"]]}
        if "obj_episode_id" in kwargs:
            row["native_episode_id"] = int(kwargs["obj_episode_id"])
        else:
            row["object_xy"] = [float(kwargs[k]) for k in ("obj_init_x", "obj_init_y")]
        path = output / f"episode-{index:04d}.json"
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(row, allow_nan=False))
        temp.replace(path)
        outcomes.append(bool(success))
        return success

    evaluator.run_maniskill2_eval_single_episode = record
    try:
        return evaluator.maniskill2_evaluator(policy, args)
    except PrefixComplete:
        return outcomes
    finally:
        evaluator.run_maniskill2_eval_single_episode = original


def run(config, socket_path, policy_identity, output):
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('sapien')
    root = Path(__file__).resolve().parents[2]
    if "preset" in config:
        root = matching.installation(root)
    source = (root / ".runtimes/sources/simpler-source").resolve()
    verify_source(source, SOURCE_REVISION)
    output = Path(output).resolve(strict=True)
    if (output / "native-results").exists() or (output / "native-result.json").exists():
        raise FileExistsError("Use a fresh output directory for each native invocation")
    os.environ["DISPLAY"] = ""
    os.environ["MS2_REAL2SIM_ASSET_DIR"] = str(source / "ManiSkill2_real2sim/data")
    os.chdir(source)  # The original recipe resolves its overlay assets from this checkout.
    tools = native_tools(root, "simpler")
    os.environ["PATH"] = str(Path(tools["ffmpeg"]["command"]).parent) + os.pathsep + os.environ["PATH"]
    if "preset" in config:
        argv = matching.invocation(config["preset"], config["model_id"], output / "native-results")
    else:
        argv = invocation(config["task"], config["checkpoint_id"], config["init_rng"],
                          episodes=config["episodes"], logging_dir=output / "native-results")
    sys.path.insert(0, str(source))
    parser = importlib.import_module("simpler_env.evaluation.argparse")
    evaluator = importlib.import_module("simpler_env.evaluation.maniskill2_evaluator")
    for module in (parser, evaluator):
        if not Path(module.__file__).resolve().is_relative_to(source):
            raise ValueError("Native Simpler modules imported from another source")
    previous = sys.argv
    try:
        sys.argv = argv
        args = parser.get_args()
    finally:
        sys.argv = previous
    # Match main_inference.py's checkpoint label, used only for native output names.
    if args.ckpt_path is None or args.ckpt_path == "None":
        args.ckpt_path = args.policy_model
    client = Client(socket_path, policy_identity)
    try:
        policy = NativePolicy(client)
        successes = (evaluate_grid(evaluator, policy, args, output, config["episodes"]) if "preset" in config
                     else evaluator.maniskill2_evaluator(policy, args))
    finally:
        client.close()
    if len(successes) != config["episodes"]:
        raise ValueError("Native evaluator did not return every requested episode")
    import numpy as np
    if any(not isinstance(value, (bool, np.bool_)) for value in successes):
        raise ValueError("Native evaluator returned a non-boolean outcome")
    result = {"schema": "simpler-native-result.v1", "configuration": config, "native_argv": argv,
        "successes": [bool(value) for value in successes], "native_average_success": float(np.mean(successes)),
        "source_revision": SOURCE_REVISION, "policy_identity": policy_identity,
        "execution_errors": 0, "validation_status": "NATIVE_RESULT_NOT_QUALIFIED"}
    with (output / "native-result.json").open("x") as stream:
        json.dump(result, stream, indent=2)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--identity", required=True)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--policy-identity", required=True)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    payload = args.config.read_bytes()
    if hashlib.sha256(payload).hexdigest() != args.identity:
        raise ValueError("Native evaluator request differs from its frozen input")
    config = json.loads(payload)
    if set(config) not in ({"task", "checkpoint_id", "init_rng", "episodes"},
                           {"task", "model_id", "preset", "init_rng", "episodes"}):
        raise ValueError("Unexpected native evaluator configuration")
    run(config, args.socket, args.policy_identity, args.output)


if __name__ == "__main__":
    main()
