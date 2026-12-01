"""One native evaluator and one fenced worker share this Pod-private emptyDir."""
import hashlib
import json
import os
import time
from pathlib import Path


DIRECTORY = Path("/run/sim-pair/evaluation-warmup")
ADAPTERS = {"pi05-robotwin", "pi05-robocasa", "oft-libero10", "groot17-libero10"}


def write(directory, name, value):
    temporary = directory / (name + ".tmp")
    temporary.write_text(json.dumps(value, allow_nan=False))
    temporary.replace(directory / name)


def read(directory, name):
    try:
        return json.loads((directory / name).read_bytes())
    except FileNotFoundError:
        return None


class NativeActionGate:
    def __init__(self, directory):
        self.directory = directory
        self.activated = False
        self.recorded = False

    @classmethod
    def from_environment(cls):
        armed = os.environ.get("SIM_PLATFORM_EVALUATION_WARMUP") == "1" or (DIRECTORY / "request").is_file()
        return cls(DIRECTORY) if armed else None

    def before_inference(self):
        if self.activated:
            return
        request = read(self.directory, "request")
        if not request:
            raise RuntimeError("The worker has not armed the evaluation")
        write(self.directory, "ready", {"ready_ns": time.time_ns()})
        deadline = time.monotonic() + request["idle_seconds"] + 3
        while time.monotonic() < deadline:
            if read(self.directory, "submit") == request["identity"]:
                self.activated = True
                return
            time.sleep(0.05)
        raise TimeoutError("Evaluation preparation expired before member submission")

    def after_step(self, action):
        if self.recorded or not self.activated:
            return
        applied_ns = time.time_ns()
        import numpy as np
        sample = np.asarray(action, dtype="<f8")
        if sample.ndim != 1 or not sample.size or not np.isfinite(sample).all():
            raise ValueError("Cannot attest the applied native action")
        write(self.directory, "first", {"applied_ns": applied_ns, "width": int(sample.size),
              "action_sha256": hashlib.sha256(sample.tobytes()).hexdigest()})
        self.recorded = True


class WorkerWarmup:
    def __init__(self, envelope, pod_uid, directory=DIRECTORY):
        config = envelope["payload"]["invocation"]["warmup"]
        self.identity = {k: envelope[k] for k in ("run_id", "attempt_id", "fencing_token")}
        self.identity["pod_uid"] = pod_uid
        self.directory = directory
        self.acknowledged = False
        directory.mkdir(mode=0o700)
        write(directory, "request", {"idle_seconds": config["idle_seconds"], "identity": self.identity})

    def evidence(self):
        return {name: value for name in ("ready", "first", "stage")
                if (value := read(self.directory, name)) is not None}

    def grant(self, identity):
        if identity != self.identity:
            raise ValueError("Evaluation submit receipt belongs to a different worker")
        if not (self.directory / "submit").exists():
            write(self.directory, "submit", identity)
