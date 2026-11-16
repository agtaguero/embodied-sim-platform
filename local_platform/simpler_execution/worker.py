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
from .native import SOURCE_REVISION, invocation


def run(config, socket_path, policy_identity, output):
    from local_platform.native.allocated_resources import configure_worker
    configure_worker('sapien')
    root = Path(__file__).resolve().parents[2]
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
        successes = evaluator.maniskill2_evaluator(NativePolicy(client), args)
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
    if set(config) != {"task", "checkpoint_id", "init_rng", "episodes"}:
        raise ValueError("Unexpected native evaluator configuration")
    run(config, args.socket, args.policy_identity, args.output)


if __name__ == "__main__":
    main()
