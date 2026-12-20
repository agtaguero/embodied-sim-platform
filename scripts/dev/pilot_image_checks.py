"""Fixed, offline CPU smoke checks for the first three workstation images.

These snippets also run in images built before this helper existed. They do
not start a service, read site settings or produce release qualifications.
"""

import argparse
import json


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

if not all(callable(entry) for entry in (client, connect, run, main, create_api)):
    raise RuntimeError("Missing control entry point")
signature(main).bind()
signature(create_api).bind()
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

# Vite emits double-quoted, root-relative asset references. Never interpret
# file contents as shell code or pass an unchecked path to a command.
_WEB = r"""
export LC_ALL=C
nginx -t -q -e stderr -c /etc/nginx/nginx.conf
cd /usr/share/nginx/html
test -f index.html
test ! -L index.html
test ! -L assets
grep -Fq 'id="root"' index.html
js=0
css=0
while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in
        *'<script type="module"'*) kind=script; ref=${line#*src=\"} ;;
        *'<link rel="stylesheet"'*) kind=style; ref=${line#*href=\"} ;;
        *'<link rel="modulepreload"'*) kind=preload; ref=${line#*href=\"} ;;
        *) continue ;;
    esac
    ref=${ref%%\"*}
    case "$ref" in /assets/*) file=${ref#/assets/} ;; *) exit 1 ;; esac
    case "$file" in ''|.*|*[!a-zA-Z0-9_.-]*) exit 1 ;; esac
    case "$kind:$file" in
        script:*.js) js=1 ;;
        style:*.css) css=1 ;;
        preload:*.js) ;;
        *) exit 1 ;;
    esac
    test -f "assets/$file"
    test ! -L "assets/$file"
    test -s "assets/$file"
done < index.html
test "$js" = 1
test "$css" = 1
"""


def command(role: str) -> list[str]:
    """Return a new argv for one fixed role. The final output line describes only the checks run."""
    if type(role) is not str or role not in {"control", "worker-data", "web"}:
        raise ValueError("Expected control, web or worker-data")
    if role == "control":
        checks = ["simulation-excluded", "control-entry-points", "postgres-s3-imports"]
        script = _CONTROL
    elif role == "worker-data":
        checks = ["dataset-handlers", "episode-roundtrip", "alignment-rejection", "checksum-rejection"]
        script = _DATA
    else:
        checks = ["nginx-config", "vite-entry-assets"]
        script = _WEB
    message = json.dumps({"role": role, "checks": checks}, separators=(",", ":"))
    if role == "web":
        return ["/bin/sh", "-ec", script + "printf '%s\\n' '" + message + "'\n"]
    return ["/app/.venv/bin/python", "-I", "-B", "-c", _PYTHON + script + f"print({message!r})\n"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--role", choices=("control", "worker-data", "web"), required=True)
    role = parser.parse_args(argv).role
    args = command(role)
    print(json.dumps(dict(role=role, command=args[:1], args=args[1:]), sort_keys=True))


if __name__ == "__main__":
    main()
