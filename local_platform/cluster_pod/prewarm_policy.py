"""Compile the image's OpenPI policy without using an episode input or its RNG."""
import argparse
import copy
import json
import os
import signal
from pathlib import Path

def warmup_stage(value):
    directory = Path("/run/sim-pair/evaluation-warmup")
    temporary = directory / "stage.tmp"
    temporary.write_text(json.dumps(value))
    temporary.replace(directory / "stage")


def compiled_backend(implementation, binding, adapter):
    import numpy as np

    warmup_stage("loading_checkpoint")
    backend = implementation.Pi05Backend(binding)
    before = backend.export_state()
    compiler = copy.copy(backend.policy)
    with backend.jax.default_device(backend.device):
        compiler._rng = backend.jax.random.key(1)
        pixels = np.zeros((224, 224, 3), dtype=np.uint8)
        if adapter == "pi05-robocasa":
            from local_platform.robocasa_execution.native_input import CAMERAS
            inputs = {key: pixels.copy() for key in CAMERAS}
            inputs.update({"observation/state": np.zeros(16, np.float32), "prompt": "warm up"})
            width = 12
        else:
            from local_platform.robotwin_execution.io import CAMERAS
            inputs = {"images": {key: pixels.transpose(2, 0, 1).copy() for key in CAMERAS.values()},
                      "state": np.zeros(14, np.float32), "prompt": "warm up"}
            width = 14
        warmup_stage("compiling_policy")
        discarded = np.asarray(compiler.infer(inputs)["actions"])
    if discarded.shape != (50, width) or not np.isfinite(discarded).all() or before != backend.export_state():
        raise RuntimeError("Policy warmup did not preserve the initial scored state")
    warmup_stage("preparing_scene")
    return backend


def start_peer(adapter):
    from local_platform.cluster_execution.paired_peer import CONTROL, Peer, channel_identity
    from local_platform.native.policy_rpc import serve

    if adapter == "pi05-robocasa":
        from local_platform.robocasa_execution.paired import RoboCasaPeer as BasePeer
    else:
        BasePeer = Peer

    class PreparedPeer(BasePeer):
        def argv(self, operation):
            argv = super().argv(operation)
            if operation != "worker":
                raise ValueError("A prepared peer only serves its frozen run")
            return [*argv[:3], __spec__.name, "compile", adapter, "--binding", str(self.binding)]

    envelope = json.loads(Path(os.environ["SIM_PLATFORM_JOB_ENVELOPE_PATH"]).read_bytes())
    if (envelope["handler"] != "service.native" or not envelope["payload"]["invocation"].get("warmup")
            or envelope["profile_snapshot"]["topology"]["adapter"] != adapter):
        raise ValueError("Unbound policy preparation")
    peer = PreparedPeer(envelope)
    CONTROL.parent.mkdir(mode=0o700)

    def terminate(*_):
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, terminate)
    try:
        serve(CONTROL, channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]),
              {"attest": peer.attest, "start": peer.start, "stop": peer.stop}, ready=lambda: None,
              timeout_seconds=envelope["deadline_seconds"],
              accept_timeout_seconds=envelope["profile_snapshot"]["budgets"]["startup_seconds"])
    finally:
        peer.stop()
        CONTROL.with_suffix(".reclaimed").write_text(channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("peer", "compile"))
    parser.add_argument("adapter", choices=("pi05-robocasa", "pi05-robotwin"))
    parser.add_argument("--binding", type=Path)
    args = parser.parse_args()
    if args.operation == "peer":
        return start_peer(args.adapter)
    if args.adapter == "pi05-robocasa":
        from local_platform.robocasa_execution import policy as implementation
    else:
        from local_platform.robotwin_execution import policy as implementation
    binding = json.loads(args.binding.read_bytes())
    implementation.serve(lambda: compiled_backend(implementation, binding, args.adapter))


if __name__ == "__main__":
    main()
