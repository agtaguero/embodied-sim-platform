"""Attempt-private control channel for the CPU LIBERO companion of an OpenPI Pod."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import time

from local_platform.cluster_execution.models import identifier
from local_platform.cluster_execution.profile_v2 import paired_topology
from local_platform.cluster_execution.worker import bootstrap
from local_platform.execution_capacity.gpu import child_environment
from local_platform.native.environment import allowed_environment
from local_platform.native.input_identity import file_identity
from local_platform.native.policy_rpc import Client, serve
from local_platform.native.software_egl_driver import software_environment
from local_platform.runtime_paths import runtime_python

IPC = Path("/run/sim-pair")
CONTROL = IPC / "control" / "simulator.sock"


def channel_identity(envelope, pod_uid):
    return hashlib.sha256(f"{envelope['request_sha256']}:{identifier(pod_uid)}".encode()).hexdigest()


class SimulatorClient:
    """One control session per Pod. An ambiguous RPC ends the attempt."""

    socket_directory = IPC

    def __init__(self, envelope, pod_uid, *, stop):
        self.channel = channel_identity(envelope, pod_uid)
        self.termination = envelope["profile_snapshot"]["budgets"]["termination_seconds"]
        self.stopped = False
        startup = envelope["profile_snapshot"]["budgets"]["startup_seconds"]
        deadline = time.monotonic() + startup
        while True:
            try:
                if stop.is_set():
                    raise InterruptedError("Native companion connection cancelled")
                self.rpc = Client(CONTROL, self.channel, timeout_seconds=min(.2, startup), cancelled=stop.is_set)
                self.rpc.connection.settimeout(envelope["deadline_seconds"])
                break
            except (FileNotFoundError, ConnectionRefusedError, BlockingIOError, TimeoutError):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Native companion did not become ready") from None
                stop.wait(.1)
        self.returncode = None

    def start(self, spec, socket_path):
        self.rpc.call("start", spec["native_identity"], spec["policy_identity"], str(socket_path), spec["ffmpeg"])
        return self

    def poll(self):
        if self.returncode is None:
            self.returncode = self.rpc.call("poll")
        return self.returncode

    def stop(self):
        if not self.stopped:
            self.rpc.cancelled = None
            self.rpc.connection.settimeout(self.termination)
            self.returncode = self.rpc.call("stop")
            self.stopped = True

    def finish(self):
        deadline = time.monotonic() + self.termination
        try:
            if self.rpc.connection.fileno() >= 0:
                self.stop()
        except (EOFError, OSError, RuntimeError, ValueError):
            pass  # The peer can still attest reclamation after the stream fails.
        finally:
            self.rpc.close()
        while not self.stopped:
            try:
                self.stopped = CONTROL.with_suffix(".reclaimed").read_text() == self.channel
            except FileNotFoundError:
                pass
            if self.stopped:
                return
            if time.monotonic() >= deadline:
                raise RuntimeError("Companion reclamation is unconfirmed")
            time.sleep(.05)


class Simulator:
    runtime = "libero"

    def __init__(self, envelope, pod_uid, project, output_root):
        self.envelope = envelope
        self.project = project
        self.topology = paired_topology(envelope)
        self.output = output_root.joinpath(*(identifier(envelope[k]) for k in ("scope", "run_id", "attempt_id")),
                                           identifier(pod_uid), "native")
        self.child = None

    def attest(self):
        evidence = bootstrap(self.topology["simulator_resources"], IPC)
        return {**evidence, "image_digest": self.topology["simulator_image"]}

    def inspect(self, tasks):
        from .preflight import inspect_simulator
        from .native import validate_checkpoint_tasks

        if not isinstance(tasks, list) or not 1 <= len(tasks) <= 40:
            raise ValueError("Expected selected LIBERO tasks")
        validate_checkpoint_tasks(self.topology["adapter"], tasks)
        return inspect_simulator(self.project, tasks)

    def start(self, config_hash, policy_hash, socket, ffmpeg):
        if self.envelope["handler"] != "service.native" or self.child is not None:
            raise ValueError("One simulation is allowed in a native evaluation attempt")
        if not all(isinstance(i, str) and re.fullmatch(r"[0-9a-f]{64}", i) for i in (config_hash, policy_hash)):
            raise ValueError("Invalid frozen policy or environment identity")
        path = Path(socket)
        if (path.parent.parent != IPC or path.name != "policy.sock" or path.resolve(strict=True) != path
                or not path.is_socket() or self.output.resolve(strict=True) != self.output):
            raise ValueError("Expected the attempt's private socket and output")
        env = self.worker_environment(ffmpeg)
        argv = [str(runtime_python(self.project, self.runtime)), "-u", "-m", f"local_platform.{self.runtime}_execution.worker",
                "--config", str(self.output / "native-config.json"), "--identity", config_hash,
                "--socket", socket, "--policy-identity", policy_hash, "--output", str(self.output)]
        with (self.output / "native.log").open("ab") as log:
            self.child = subprocess.Popen(argv, cwd=self.output, env=env, stdin=subprocess.DEVNULL,
                                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True)

    def worker_environment(self, ffmpeg):
        binary = self.project / ".runtimes/tools/bin/ffmpeg"
        if ffmpeg != {"path": str(binary), **file_identity(binary)}:
            raise ValueError("Simulator recorder changed after preflight")
        slots = self.topology["simulator_resources"]["cpu_slots"]
        env = child_environment(None, allowed_environment(), cpu_slots=slots)
        env.update(software_environment(), SIM_PLATFORM_LIBERO_RENDERER="mesa", SIM_PLATFORM_FFMPEG=str(binary),
                   GALLIUM_DRIVER="llvmpipe", LP_NUM_THREADS=str(slots), HOME="/tmp", PYTHONPATH=str(self.project))
        return env

    def poll(self):
        if self.child is None:
            raise RuntimeError("No simulation has started")
        return self.child.poll()

    def stop(self):
        if self.child is None:
            return None
        from local_platform.cluster_execution.paired_peer import stop_process_group
        stop_process_group(self.child)
        return self.child.returncode


def main(simulator_type=Simulator):
    from local_platform.cluster_execution.models import validate_envelope

    envelope = json.loads(Path(os.environ["SIM_PLATFORM_JOB_ENVELOPE_PATH"]).read_bytes())
    validate_envelope(envelope)
    uid = os.environ["SIM_PLATFORM_POD_UID"]
    sim = simulator_type(envelope, uid, Path(os.environ["SIM_PLATFORM_RUNTIME_ROOT"]),
                    Path(os.environ["SIM_PLATFORM_OUTPUT_ROOT"]))
    CONTROL.parent.mkdir(mode=0o700)
    methods = {name: getattr(sim, name) for name in ("attest", "inspect", "start", "poll", "stop")}
    def terminate(*_):
        raise SystemExit(143)
    signal.signal(signal.SIGTERM, terminate)
    try:
        serve(CONTROL, channel_identity(envelope, uid), methods, ready=lambda: None,
              timeout_seconds=envelope["deadline_seconds"],
              accept_timeout_seconds=envelope["profile_snapshot"]["budgets"]["startup_seconds"])
    finally:
        sim.stop()
        CONTROL.with_suffix(".reclaimed").write_text(channel_identity(envelope, uid))


if __name__ == "__main__":
    main()
