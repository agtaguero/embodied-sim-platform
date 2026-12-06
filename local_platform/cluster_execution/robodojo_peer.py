"""Serve the checkpoint selected for one isolated ARX-X5 policy container."""
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from .paired_peer import CONTROL, Peer, channel_identity, stop_process_group
from local_platform.native.policy_rpc import serve
from local_platform.robodojo.contracts import read_json
from local_platform.robodojo.native import policy_invocation
from local_platform.robodojo.preflight import inspect_checkpoint, inspect_runtimes
from local_platform.robodojo.process import listening


class Policy(Peer):
    def __init__(self, envelope):
        self.envelope = envelope
        self.topology = envelope["profile_snapshot"]["topology"]
        self.project = Path(os.environ["SIM_PLATFORM_RUNTIME_ROOT"])
        self.environment = self.child = self.checkpoint = None

    def inspect(self, model_id):
        if self.environment is None or model_id != self.topology["checkpoint_id"]:
            raise ValueError("Inspect the checkpoint selected by the attested profile")
        root = Path(os.environ["SIM_PLATFORM_INPUT_ROOT"]) / "model"
        if not os.statvfs(root).f_flag & os.ST_RDONLY:
            raise ValueError("RoboDojo policy requires read-only model inputs")
        spec = read_json(self.project / "config/runtime-specs/policy-robodojo-pi05/source.json")
        assets = read_json(self.project / "config/runtime-specs/robodojo/asset-source.json")
        self.checkpoint = inspect_checkpoint(self.project, int(model_id[-1]), assets, spec)
        tokenizer = self.project / ".models/robodojo-pi05-tokenizer/openpi/big_vision/paligemma_tokenizer.model"
        if not os.statvfs(self.checkpoint["path"]).f_flag & os.ST_RDONLY or not os.statvfs(tokenizer).f_flag & os.ST_RDONLY:
            raise ValueError("Mounted RoboDojo checkpoint and tokenizer must be read-only")
        return {"checkpoint": self.checkpoint, "tokenizer_sha256": hashlib.sha256(tokenizer.read_bytes()).hexdigest(),
                "runtimes": inspect_runtimes(self.project, only="policy-robodojo-pi05")}

    def start(self, request):
        if (self.envelope["handler"] != "service.native" or self.child is not None or self.checkpoint is None
                or request["model_id"] != self.checkpoint["model_id"]):
            raise ValueError("Start one inspected policy per native evaluation invocation")
        port = request["port"]
        command = policy_invocation(self.project, self.checkpoint["path"], task=request["task"],
                                    seed=int(request["model_id"][-1]), policy_seed=request["policy_seed"], policy_port=port)
        self.environment.update(SIM_PLATFORM_RUNTIME_HOME="/tmp/robodojo-home", XDG_CACHE_HOME="/tmp/cache",
                                CUDA_CACHE_PATH="/tmp/cuda", TRITON_CACHE_DIR="/tmp/triton")
        output = Path(os.environ["SIM_PLATFORM_OUTPUT_ROOT"]).joinpath(
            *(self.envelope[k] for k in ("scope", "run_id", "attempt_id")), os.environ["SIM_PLATFORM_POD_UID"], "native")
        with (output / "policy.log").open("ab") as log:
            self.child = subprocess.Popen(command, env=self.environment, stdout=log, stderr=subprocess.STDOUT,
                                          start_new_session=True)
        deadline = time.monotonic() + self.envelope["profile_snapshot"]["budgets"]["startup_seconds"]
        while self.alive() and time.monotonic() < deadline:
            if listening(self.child.pid, port):
                return True
            time.sleep(.2)
        raise RuntimeError("Fixed policy did not open its owned loopback WebSocket")

    def alive(self):
        return self.child is not None and self.child.poll() is None

    def stop(self):
        stop_process_group(self.child)


def main():
    envelope = json.loads(Path(os.environ["SIM_PLATFORM_JOB_ENVELOPE_PATH"]).read_bytes())
    policy = Policy(envelope)
    CONTROL.parent.mkdir(mode=0o700)

    def terminate(*_):
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, terminate)
    try:
        methods = {name: getattr(policy, name) for name in ("attest", "inspect", "start", "alive", "stop")}
        serve(CONTROL, channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]), methods, ready=lambda: None,
              timeout_seconds=envelope["deadline_seconds"],
              accept_timeout_seconds=envelope["profile_snapshot"]["budgets"]["startup_seconds"])
    finally:
        policy.stop()
        CONTROL.with_suffix(".reclaimed").write_text(channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]))


if __name__ == "__main__":
    main()
