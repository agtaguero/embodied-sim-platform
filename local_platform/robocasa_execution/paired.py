"""RoboCasa's policy image owns the fixed checkpoint and its continuous RNG stream."""
import json
import os
from pathlib import Path
import signal
import socket
import subprocess

from local_platform.cluster_execution.paired_peer import CONTROL, Peer, channel_identity, stop_process_group
from local_platform.native.policy_rpc import serve

from .process import PAIRED_SOCKET


class RoboCasaPeer(Peer):
    """Reuse resource attestation and one-shot qualification from the OpenPI peer."""

    def __init__(self, envelope):
        self.envelope = envelope
        self.topology = envelope["profile_snapshot"]["topology"]
        settings = envelope["profile_snapshot"]["qualification"]["robocasa"]
        self.binding = Path(os.environ["SIM_PLATFORM_INPUT_ROOT"]) / "model" / settings["binding_path"].removeprefix("$model/")
        self.python = Path(os.environ["SIM_PLATFORM_RUNTIME_ROOT"]) / settings["model_python"]
        self.child = self.environment = None

    def interpreter_sha256(self):
        from local_platform.native.input_identity import file_identity
        return file_identity(self.python.resolve(strict=True))["sha256"]

    def argv(self, operation):
        if self.environment is None or not os.statvfs(self.binding).f_flag & os.ST_RDONLY:
            raise ValueError("Policy requires its attested GPU and read-only checkpoint")
        return [str(self.python), "-u", "-m", "local_platform.robocasa_execution.policy",
                operation, "--binding", str(self.binding)]

    def start(self):
        if self.envelope["handler"] != "service.native" or self.child is not None:
            raise ValueError("Only one policy stream may be started for a native episode")
        argv = self.argv("worker")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
            listener.bind(str(PAIRED_SOCKET))
            PAIRED_SOCKET.chmod(0o600)
            listener.listen(1)
            self.child = subprocess.Popen(
                [str(self.python), "-u", "-m", "local_platform.native.paired_stdio", "accept", str(listener.fileno()), *argv],
                pass_fds=(listener.fileno(),), env=self.environment, start_new_session=True,
            )
        return True

    def stop(self):
        stop_process_group(self.child)


def main():
    envelope = json.loads(Path(os.environ["SIM_PLATFORM_JOB_ENVELOPE_PATH"]).read_bytes())
    peer = RoboCasaPeer(envelope)
    CONTROL.parent.mkdir(mode=0o700)

    def terminate(*_):
        raise SystemExit(143)

    signal.signal(signal.SIGTERM, terminate)
    try:
        serve(CONTROL, channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]),
              {"attest": peer.attest, "interpreter_sha256": peer.interpreter_sha256, "qualify": peer.qualify, "start": peer.start, "stop": peer.stop},
              ready=lambda: None, timeout_seconds=envelope["deadline_seconds"],
              accept_timeout_seconds=envelope["profile_snapshot"]["budgets"]["startup_seconds"])
    finally:
        peer.stop()
        CONTROL.with_suffix(".reclaimed").write_text(channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]))


if __name__ == "__main__":
    main()
