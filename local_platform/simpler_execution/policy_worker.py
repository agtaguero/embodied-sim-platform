"""Serve one selected policy in its installed interpreter for one preset and seed."""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys

from local_platform.native.allocated_resources import configure_worker
from local_platform.native.input_identity import tree_identity
from local_platform.native.policy_rpc import serve
from local_platform.vla.octo import load_policy


def main():
    parser = argparse.ArgumentParser()
    for key in ("config", "identity", "socket", "ready"):
        parser.add_argument("--" + key, required=True)
    args = parser.parse_args()
    payload = Path(args.config).read_bytes()
    if hashlib.sha256(payload).hexdigest() != args.identity:
        raise ValueError("Policy binding changed")
    config = json.loads(payload)
    configure_worker()
    if config["kind"] == "octo":
        policy = load_policy(Path(config["root"]), config["model_id"], init_rng=config["seed"],
                             policy_setup=config["setup"])
    else:
        package = Path(config["root"]) / ".models/simpler" / config["model_id"]
        if tree_identity(package)["sha256"] != config["package_sha256"]:
            raise ValueError("Installed policy package changed")
        spec = importlib.util.spec_from_file_location("simpler_installed_policy", package / "policy.py")
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, str(package))
        spec.loader.exec_module(module)
        policy = module.load_policy(package, config["setup"], config["seed"])

    def ready():
        path = Path(args.ready)
        temp = path.with_suffix(".tmp")
        evidence = {}
        if config["kind"] == "octo" and os.environ.get("SIM_PLATFORM_ASSIGNED_GPU"):
            import jax
            devices = jax.local_devices()
            if len(devices) != 1 or devices[0].platform != "gpu":
                raise RuntimeError("Octo must run on the GPU assigned to the policy container")
            evidence = {"checkpoint_id": config["model_id"], "jax_backend": devices[0].platform,
                        "dataset_id": policy.dataset_id, "action_width": len(policy.action_mean)}
        temp.write_text(json.dumps({**evidence, "schema": "native-policy-ready.v1", "identity": args.identity,
                                   "socket": args.socket, "pid": os.getpid()}))
        temp.replace(path)

    serve(args.socket, args.identity, {name: getattr(policy, name) for name in ("reset", "step", "visualize_epoch")}, ready=ready)


if __name__ == "__main__":
    main()
