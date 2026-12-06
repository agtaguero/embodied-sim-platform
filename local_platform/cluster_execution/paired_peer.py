"""Attempt-private transport for the existing OpenPI image's RoboTwin worker."""
import json
from hashlib import sha256
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import threading
import time

from local_platform.cluster_execution.worker import bootstrap
from local_platform.execution_capacity.gpu import child_environment
from local_platform.cluster_execution.models import identifier
from local_platform.native.environment import allowed_environment
from local_platform.native.policy_rpc import serve


# Wire-compatible with the control client already shipped in the shared policy image.
CONTROL = Path("/run/sim-pair/control/simulator.sock")


def channel_identity(envelope, pod_uid):
    return sha256(f"{envelope['request_sha256']}:{identifier(pod_uid)}".encode()).hexdigest()


class Peer:
    def __init__(self, envelope):
        self.envelope = envelope
        self.topology = envelope["profile_snapshot"]["topology"]
        self.settings = envelope["profile_snapshot"]["qualification"]["robotwin"]
        self.environment = None
        self.child = None
        self.listener = None
        self.thread = None
        self.closed = threading.Event()
        self.child_lock = threading.Lock()
        self.binding = Path(os.environ["SIM_PLATFORM_INPUT_ROOT"]) / "model" / self.settings["binding_path"].removeprefix("$model/")
        self.python = Path(os.environ["SIM_PLATFORM_RUNTIME_ROOT"]) / self.settings["model_python"]

    def attest(self):
        resources = self.topology["policy_resources"]
        evidence = bootstrap(resources, CONTROL.parent)
        uuid = evidence["cuda_visible_uuids"][0]
        self.environment = child_environment(uuid, allowed_environment(), cpu_slots=resources["cpu_slots"])
        self.environment.update(HOME="/tmp", XDG_CACHE_HOME="/tmp/cache")
        return {**evidence, "image_digest": self.topology["policy_image"]}

    def argv(self, operation):
        if self.environment is None or not os.statvfs(self.binding).f_flag & os.ST_RDONLY:
            raise ValueError("Policy must attest its allocation and read-only model first")
        if operation == "worker" and self.envelope["payload"]["invocation"].get("warmup"):
            return [str(self.python), "-u", str(Path(__file__).with_name("prewarm_policy.py")), "compile",
                    "pi05-robotwin", "--binding", str(self.binding)]
        return [str(self.python), "-u", "-m", "local_platform.robotwin_execution.policy",
                operation, "--binding", str(self.binding)]

    def qualify(self, observation, remaining=None):
        if self.envelope["handler"] != "service.model_qualification":
            raise ValueError("Only a qualification attempt may request a checkpoint probe")
        with tempfile.TemporaryDirectory() as temp:
            source, result = Path(temp) / "observation.json", Path(temp) / "forward.json"
            source.write_text(json.dumps(observation, allow_nan=False))
            limit = self.envelope["deadline_seconds"]
            if remaining is not None:
                if not isinstance(remaining, (float, int)) or not 0 < remaining <= limit:
                    raise ValueError("Qualification budget has expired or exceeds the attempt")
                limit = remaining
            self.child = subprocess.Popen([*self.argv("forward"), "--observation", str(source), "--report", str(result)],
                                          env=self.environment, start_new_session=True)
            try:
                if self.child.wait(timeout=limit):
                    raise RuntimeError("Policy qualification failed")
            finally:
                stop_process_group(self.child)
            return json.loads(result.read_bytes())

    def start(self):
        if self.envelope["handler"] != "service.native" or self.listener is not None:
            raise ValueError("A native episode may open one policy stream")
        argv = self.argv("worker")
        path = CONTROL.parent / "robotwin.sock"
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(path))
        path.chmod(0o600)
        self.listener.listen(1)
        self.listener.settimeout(.4)

        def run():
            while not self.closed.is_set():
                try:
                    connection, _ = self.listener.accept()
                except socket.timeout:
                    continue
                except OSError:
                    if self.closed.is_set():
                        return
                    raise
                with connection:
                    with self.child_lock:
                        if self.closed.is_set():
                            return
                        self.child = subprocess.Popen(argv, stdin=connection, stdout=connection,
                                                      env=self.environment, start_new_session=True)
                    self.child.wait()
                return
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.closed.set()
        with self.child_lock:
            child = self.child
        stop_process_group(child)
        if self.listener:
            self.listener.close()
        if self.thread is not None:
            self.thread.join(1)
            if self.thread.is_alive():
                raise RuntimeError("Policy stream did not close")


def stop_process_group(child):
    if child is None:
        return
    from local_platform.cluster_execution.session import reap
    reap(child)
    deadline = time.monotonic() + 5
    while True:
        try:
            os.waitpid(-child.pid, os.WNOHANG)
        except ChildProcessError:
            pass
        try:
            os.killpg(child.pid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() >= deadline:
            raise RuntimeError("Policy process group did not exit before reclamation")
        time.sleep(.05)


def main():
    envelope = json.loads(Path(os.environ["SIM_PLATFORM_JOB_ENVELOPE_PATH"]).read_bytes())
    peer = Peer(envelope)
    CONTROL.parent.mkdir(mode=0o700)
    def terminate(*_):
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, terminate)
    try:
        serve(CONTROL, channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]),
              {"attest": peer.attest, "qualify": peer.qualify, "start": peer.start, "stop": peer.stop},
              ready=lambda: None, timeout_seconds=envelope["deadline_seconds"],
              accept_timeout_seconds=envelope["profile_snapshot"]["budgets"]["startup_seconds"])
    finally:
        peer.stop()
        CONTROL.with_suffix(".reclaimed").write_text(channel_identity(envelope, os.environ["SIM_PLATFORM_POD_UID"]))


if __name__ == "__main__":
    main()
