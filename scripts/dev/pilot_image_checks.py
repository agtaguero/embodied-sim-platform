"""Fixed, offline CPU smoke checks for the first three workstation images.

A reviewed job also checks the candidate control image against the source
of the maintenance tools. No service is started or release qualified.
"""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path


_PYTHON = """\
import os
import sys

sys.path.insert(0, "/app")
os.environ.update(HOME="/tmp", TMPDIR="/tmp", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
"""

_CONTROL = """\
from importlib.util import find_spec
from inspect import signature

for module in ("mujoco", "gymnasium", "glfw", "OpenGL", "pygame", "sapien", "isaacsim", "torch"):
    if find_spec(module) is not None:
        raise RuntimeError("Unexpected simulation dependency: " + module)

from boto3 import client
from psycopg import connect
from uvicorn import run
from local_platform.app.orchestrator import main
from local_platform.app.split_api import create_api
from local_platform.migration.workstation_guard import review
from local_platform.persistence.postgres import _versions

if not all(callable(entry) for entry in (client, connect, run, main, create_api)):
    raise RuntimeError("Missing control entry point")
signature(main).bind()
signature(create_api).bind()
signature(review).bind(None, None, None, enroll_empty=True)
if [digest for _, digest, _ in _versions()] != expected_migrations:
    raise RuntimeError("Control image and pilot tools have different business migrations")
"""

_DATA = """\
from pathlib import Path
from tempfile import TemporaryDirectory
import numpy as np
from local_platform.cluster_pod.dataset_transfer import transfer
from local_platform.cluster_pod.handlers import HANDLERS
from local_platform.data_assets.dataset import read_episode, write_episode

expected = {"cli.dataset_transfer", "dataset.import_inspected", "dataset.inspect", "dataset.preview"}
if not callable(transfer) or not expected <= HANDLERS:
    raise RuntimeError("Missing dataset handlers")

arrays = {
    "obs__qpos": np.arange(6, dtype=np.float32).reshape(3, 2),
    "command__joint_position": np.array([[1, 2], [3, 4]], dtype=np.float32),
    "rewards": np.array([0.0, 0.5], dtype=np.float32),
    "terminated": np.array([False, True]),
    "truncated": np.array([False, False]),
    "sim_time_ns": np.array([0, 50000000, 100000000], dtype=np.int64),
}
metadata = {
    "task_id": "synthetic-storage-check", "profile": {"control_hz": 20},
    "provenance": {"synthetic": True}, "quality": {"accepted": False, "native_success": False},
}
with TemporaryDirectory(dir="/tmp") as directory:
    path = write_episode(directory, "probe", arrays, metadata)
    record, result = read_episode(directory, path)
    if (record["T"] != 2 or record["candidate_id"] != "probe" or record["array_file"] != "episodes/probe.npz"
            or any(record[key] != value for key, value in metadata.items()) or result.keys() != arrays.keys()
            or any(result[k].dtype != v.dtype or not np.array_equal(result[k], v) for k, v in arrays.items())):
        raise RuntimeError("Episode changed during round trip")
    try:
        write_episode(directory, "short", dict(arrays, obs__qpos=arrays["obs__qpos"][:-1]), metadata)
    except ValueError as error:
        if "T+1/T" not in str(error):
            raise
    else:
        raise RuntimeError("Accepted a short observation sequence")
    payload = Path(directory, "episodes/probe.npz")
    raw = payload.read_bytes()
    payload.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
    try:
        read_episode(directory, path)
    except ValueError as error:
        if "checksum" not in str(error):
            raise
    else:
        raise RuntimeError("Accepted a modified episode")
"""

# The web image has no Python. Mount the very same shell input for its build check.
_WEB_FILE = Path(__file__).resolve().parents[2] / "config/kubernetes/images/check_web.sh"


def command(role: str) -> list[str]:
    """Return a new argv for one fixed role. The final output line describes only the checks run."""
    if type(role) is not str or role not in {"control", "worker-data", "web"}:
        raise ValueError("Expected control, web or worker-data")
    if role == "control":
        checks = ["simulation-excluded", "control-entry-points", "postgres-s3-imports", "storage-guard", "business-schema"]
        # Bind the Job to the reviewing tools, not to whatever SQL an older
        # candidate reports about itself. No Python dependencies on the host.
        directory = Path(__file__).resolve().parents[2] / "local_platform/persistence/migrations"
        paths = sorted(directory.glob("[0-9][0-9][0-9]_*.sql"))
        if not paths or any(int(p.name[:3]) != n for n, p in enumerate(paths, 1)):
            raise ValueError("Incomplete pilot business migrations")
        digests = [sha256(p.read_bytes()).hexdigest() for p in paths]
        script = f"expected_migrations = {digests!r}\n" + _CONTROL
    elif role == "worker-data":
        checks = ["dataset-handlers", "episode-roundtrip", "alignment-rejection", "checksum-rejection"]
        script = _DATA
    else:
        checks = ["nginx-config", "vite-entry-assets"]
        script = "\n" + _WEB_FILE.read_text(encoding="utf-8")
    message = json.dumps({"role": role, "checks": checks}, separators=(",", ":"))
    if role == "web":
        return ["/bin/sh", "-ec", script + "printf '%s\\n' '" + message + "'\n"]
    return ["/app/.venv/bin/python", "-I", "-B", "-c", _PYTHON + script + f"print({message!r})\n"]


def check_in_image(role: str):
    """Run a Python target's exact pilot command as the final image user."""
    if role not in {"control", "worker-data"} or (os.getuid(), os.getgid()) != (1000, 1000):
        raise RuntimeError("Expected a Python pilot target running as 1000:1000")
    argv = command(role)
    os.execv(argv[0], argv)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("control", "worker-data", "web"), required=True)
    role = parser.parse_args(argv).role
    args = command(role)
    print(json.dumps(dict(role=role, command=args[:1], args=args[1:]), sort_keys=True))


if __name__ == "__main__":
    main()
