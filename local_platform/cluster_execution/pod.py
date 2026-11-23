"""Pod-side helpers shared by the worker runtime and domain handlers.

Domain packages import these helpers; this module imports no domain package.
"""
import json
import os
from pathlib import Path
import signal
import sys
import time


def child_environment(environment):
    result = dict(environment)
    # Native subprocesses need their allocation, never callback credentials.
    for name in ("SIM_PLATFORM_WORKER_TOKEN", "SIM_PLATFORM_JOB_ENVELOPE", "KUBERNETES_TOKEN"):
        result.pop(name, None)
    result.update(PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONUNBUFFERED="1")
    result["SIM_PLATFORM_ACQUISITION_PARENT_PID"] = str(os.getpid())
    # CDI can mount the official NVIDIA ICD under /etc instead of /usr/share.
    # SAPIEN's bundled discovery only checks /usr/share before selecting its fallback.
    if (result.get("SIM_PLATFORM_ASSIGNED_GPU")
            and not result.get("VK_ICD_FILENAMES") and not result.get("VK_DRIVER_FILES")):
        for directory in ("/etc/vulkan/icd.d", "/usr/share/vulkan/icd.d"):
            manifest = Path(directory) / "nvidia_icd.json"
            if manifest.is_file():
                result["VK_ICD_FILENAMES"] = str(manifest)
                break
    return result


def validate_cluster_identity(value, context):
    if (not isinstance(value, dict) or value.get("image_digest") != context.envelope["image_digest"]
            or value.get("profile_sha256") != context.envelope["profile_sha256"]):
        raise ValueError("Frozen image/profile differs; a new portable plan is required")


def image_python(value, context):
    path = Path(value)
    if (not path.is_absolute() or not path.is_file()
            or (str(path) != sys.executable and not path.is_relative_to(context.runtime_root))
            or not path.name.startswith("python") or not os.access(path, os.X_OK)):
        raise ValueError("A frozen Python interpreter must belong to the immutable runtime image")
    return str(path)


def read_frozen_document(path, context, schema):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > 64 * 1024**2:
        raise ValueError("Frozen document is missing or oversized")
    value = json.loads(path.read_bytes())
    if value.get("schema") != schema:
        raise ValueError("Historical host documents cannot become portable plans")
    validate_cluster_identity(value.get("cluster"), context)
    return value


def _descendants():
    parents = {}
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            raw = (path / "stat").read_text(); fields = raw[raw.rfind(")") + 2:].split()
            if fields[0] != "Z":
                parents[int(path.name)] = int(fields[1])
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    owned, frontier = set(), {os.getpid()}
    while frontier:
        frontier = {pid for pid, parent in parents.items() if parent in frontier} - owned
        owned.update(frontier)
    return owned


def reap_descendants():
    """Pod PID1/subreaper owns orphaned model sessions as well as direct children."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + (1 if sig == signal.SIGTERM else 5)
        while True:
            children = _descendants()
            if not children:
                while True:
                    try:
                        if os.waitpid(-1, os.WNOHANG)[0] == 0:
                            break
                    except ChildProcessError:
                        break
                return
            for pid in children:
                try:
                    os.kill(pid, sig)
                except ProcessLookupError:
                    pass
            if time.monotonic() >= deadline:
                break
            time.sleep(.02)
    raise RuntimeError("Worker descendants remain alive; result publication is forbidden")
