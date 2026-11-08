"""One original OctoInference instance per native evaluator invocation."""
import argparse
import hashlib
import json
from pathlib import Path

from local_platform.native_policy_rpc import serve
from .octo import load_policy


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--identity", required=True)
    parser.add_argument("--socket", required=True, type=Path)
    parser.add_argument("--ready", required=True, type=Path)
    args = parser.parse_args()
    payload = args.config.read_bytes()
    if hashlib.sha256(payload).hexdigest() != args.identity:
        raise ValueError("Octo worker configuration differs from the frozen request")
    config = json.loads(payload)
    if (config.get("schema") != "simpler-octo-worker.v1"
            or set(config) != {"schema", "checkpoint_id", "init_rng", "policy_setup"}
            or type(config["init_rng"]) is not int or not 0 <= config["init_rng"] < 2**32):
        raise ValueError("Unsupported Octo worker configuration")
    policy = load_policy(Path(__file__).resolve().parents[2], config["checkpoint_id"],
                         init_rng=config["init_rng"], policy_setup=config["policy_setup"])

    def ready():
        import os
        import sys
        # Do not send a warmup frame or reset: both would change the native stream.
        temporary = args.ready.with_suffix(".tmp")
        if args.ready.exists():
            raise FileExistsError("Use a fresh policy readiness path")
        with temporary.open("x") as stream:
            json.dump({"schema": "native-policy-ready.v1", "pid": os.getpid(),
                "identity": args.identity, "python": sys.executable, "socket": str(args.socket),
                "checkpoint_id": config["checkpoint_id"], "initial_native_rng": policy.rng.tolist(),
                "validation_status": "LOADED_NOT_QUALIFIED"}, stream)
        temporary.replace(args.ready)

    serve(args.socket, args.identity, {name: getattr(policy, name)
          for name in ("reset", "step", "visualize_epoch")}, ready=ready)


if __name__ == "__main__":
    main()
