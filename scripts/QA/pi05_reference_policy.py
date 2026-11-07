"""Official OpenPI policy in its own Python; no platform adapter or RPC code."""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
from pathlib import Path
import shutil
import sys
import traceback

from _pi05_common import CAMERAS, ROOT, STATE_FIELDS, official_functions, preflight, read_packet, sha256, write_packet


def prepare_functions():
    import numpy as np
    source = ROOT / ".runtimes/sources/openpi-source"
    sys.path.insert(0, str(source / "packages/openpi-client/src"))
    from openpi_client import image_tools
    namespace = {"np": np, "math": math}
    official_functions(source / "examples/libero/main.py", {"_quat2axisangle"}, namespace)
    def prepare(raw, prompt):
        images = [image_tools.convert_to_uint8(image_tools.resize_with_pad(
            np.ascontiguousarray(raw[key][::-1, ::-1]), 224, 224)) for key in CAMERAS]
        return {"observation/image": images[0], "observation/wrist_image": images[1],
                "observation/state": np.concatenate((raw[STATE_FIELDS[0]],
                    namespace["_quat2axisangle"](raw[STATE_FIELDS[1]].copy()), raw[STATE_FIELDS[2]])),
                "prompt": prompt}
    return prepare


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--preprocess-only", type=Path)
    args = parser.parse_args()
    import numpy as np
    prepare = prepare_functions()
    if args.preprocess_only:
        with np.load(args.preprocess_only, allow_pickle=False) as stored:
            raw = {key: np.array(stored[key], copy=True) for key in (*CAMERAS, *STATE_FIELDS)}
        values = prepare(raw, "fixture")
        print(json.dumps({"tensors": {key: {"dtype": str(value.dtype), "shape": list(value.shape),
            "sha256": hashlib.sha256(value.tobytes()).hexdigest()} for key, value in values.items() if key != "prompt"},
            "versions": {name: importlib.metadata.version(name) for name in ("numpy", "pillow")}}))
        return

    # Preserve a binary protocol descriptor before routing native library output
    # to stderr. The parent writes stderr only into this QA run's policy.log.
    channel = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    try:
        # This child owns no durable state: do not leave a model on the GPU if
        # the reference driver is killed before its normal cleanup executes.
        import ctypes
        import signal
        parent = os.getppid()
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "Unable to set parent-death signal")
        if os.getppid() != parent:
            raise RuntimeError("Reference parent exited during child startup")
        identity = preflight(args.baseline)
        checkpoint = ROOT / ".models/pi05-libero"
        source = ROOT / ".runtimes/sources/openpi-source"
        cache = args.output / "official-openpi-cache"
        tokenizer = cache / "big_vision/paligemma_tokenizer.model"
        tokenizer.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(checkpoint / "tokenizer/paligemma_tokenizer.model", tokenizer)
        if sha256(tokenizer) != sha256(checkpoint / "tokenizer/paligemma_tokenizer.model"):
            raise ValueError("QA tokenizer cache copy mismatch")
        os.environ.update(OPENPI_DATA_HOME=str(cache), XLA_PYTHON_CLIENT_PREALLOCATE="false",
                          HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
        # Official resources must already be local; even a bootstrap bug cannot
        # start a download. Unix-domain communication remains available to CUDA.
        def audit(event, values):
            if event == "socket.connect" and isinstance(values[1], tuple):
                raise RuntimeError("Network connections are disabled in the independent reference policy")
        sys.addaudithook(audit)
        sys.path.insert(0, str(source / "src"))
        import jax
        import openpi
        from openpi.policies import policy_config
        from openpi.training import config
        if not Path(openpi.__file__).resolve().is_relative_to(source / "src"):
            raise ValueError("Native OpenPI import origin differs from frozen source")
        device = jax.devices("gpu")[0]
        with jax.default_device(device):
            policy = policy_config.create_trained_policy(config.get_config("pi05_libero"), checkpoint)
            # Native Policy defaults to key(0); align the explicitly frozen case.
            policy._rng = jax.random.key(42)
        metadata = {"identity": identity, "device": str(device), "rng_seed": 42,
            "native_factory": "openpi.policies.policy_config.create_trained_policy(pi05_libero)",
            "versions": {name: importlib.metadata.version(name) for name in
                ("jax", "jaxlib", "flax", "orbax-checkpoint", "numpy", "transformers", "pillow")}}
        write_packet(channel, {"status": "ready", **metadata})
        calls = 0
        while True:
            message, values = read_packet(sys.stdin.buffer)
            if message["operation"] == "close":
                break
            if message["operation"] != "infer":
                raise ValueError("Unknown reference policy operation")
            raw = {key: values.pop("raw/" + key) for key in (*CAMERAS, *STATE_FIELDS)}
            reference = prepare(raw, message["prompt"])
            for key in ("observation/image", "observation/wrist_image", "observation/state"):
                # Compare every inference input across the Python/Pillow boundary;
                # minor package-version differences cannot silently alter images.
                np.testing.assert_array_equal(values[key], reference[key])
            with jax.default_device(device):
                actions = np.asarray(policy.infer({**values, "prompt": message["prompt"]})["actions"])
            if actions.shape != (10, 7) or not np.isfinite(actions).all():
                raise ValueError("Official policy did not return a finite H10 x 7 chunk")
            calls += 1
            write_packet(channel, {"status": "prediction", "call": calls, "raw_dtype": str(actions.dtype)},
                         {"raw_actions": actions})
        if any(name.startswith("local_platform") for name in sys.modules):
            raise RuntimeError("Independent policy unexpectedly imported platform code")
    except BaseException as exc:
        traceback.print_exc(file=sys.stderr)
        write_packet(channel, {"status": "error", "error": type(exc).__name__ + ": " + str(exc)})
        raise


if __name__ == "__main__":
    main()
