"""Exercise both public export probes as the final CPU image user, without a site."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time

from local_platform.cluster_execution.worker import Context
from local_platform.cluster_pod.handlers import run_handler
from local_platform.generation import export_worker
from local_platform.generation.lerobot_export import LEROBOT_VERSION


def check(output):
    expected = {"lerobot_version": LEROBOT_VERSION, "format_version": "v3.0"}
    context = Context(
        envelope={"image_digest": "", "profile_sha256": ""}, pod_uid="", output=output,
        runtime_root=Path("/app"), environment=dict(os.environ), token="", control=None,
        stop=threading.Event(), deadline=time.monotonic() + 120,
    )

    def invoke(handler, payload):
        result = run_handler(handler, payload, context)
        if result["status"] != "succeeded" or result["cleanup_complete"] is not True:
            raise RuntimeError("Unfinished export probe: " + handler)
        return result

    if not callable(export_worker.export):
        raise RuntimeError("Missing export worker")
    capabilities = invoke("dataset.export_capabilities", {})["lerobot_v3"]
    if (capabilities != {"available": True, "version": LEROBOT_VERSION, "format_version": "v3.0"}
            or any(output.iterdir())):
        raise RuntimeError("Unavailable reader or retained capability cache")
    result = invoke("cli.lerobot_export", {"arguments": ["--check-runtime"]})
    log = output / "worker.log"
    if result["returncode"] or list(output.iterdir()) != [log] or json.loads(log.read_bytes()) != expected:
        raise RuntimeError("Inconsistent CLI reader or retained CLI cache")
    return expected


if __name__ == "__main__":
    if (os.getuid(), os.getgid()) != (1000, 1000):
        raise RuntimeError("Expected the final image user 1000:1000")
    with TemporaryDirectory(dir="/tmp") as directory:
        print(json.dumps(check(Path(directory)), sort_keys=True))
