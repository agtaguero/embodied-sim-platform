"""Contained native execution of a strictly bound composed pushing task."""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import os
from pathlib import Path
import platform
import sys
import tempfile

from local_platform.asset_inspection import worker as inspection
from local_platform.scene_composition import worker as composition_worker
from local_platform.resources.models import Reference
from .contract import integer, validate_task
from .runtime import NativePushRuntime, digest

from local_platform.native.worker_identity import worker_sources, verify_worker_request

WORKER_MODULE = "local_platform.composed_tasks.worker"

MAX_REQUEST_BYTES = 8*1024**2
MAX_RESULT_BYTES = 2*1024**2
_ROOT = Path(__file__).resolve().parents[2]


def implementation_sources():
    return worker_sources(WORKER_MODULE, _ROOT)


def runtime_identity():
    import mujoco as mj
    import numpy as np
    paths = [_ROOT / name for name in implementation_sources()]
    value = {"schema_version": "composed-task-runtime.v1",
        "sources": {path.relative_to(_ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest() for path in paths},
        "composition_runtime": composition_worker.runtime_identity(),
        "versions": {"python": platform.python_version(), "python_implementation": platform.python_implementation(),
                     "mujoco": mj.__version__, "numpy": np.__version__}}
    return {**value, "sha256": digest(value)}


def _egl_device_extensions():
    """Enumerate capabilities without initializing any EGL device/display."""
    import ctypes
    from mujoco.egl import egl_ext as egl

    address = egl.eglGetProcAddress("eglQueryDeviceStringEXT")
    if not address:
        raise RuntimeError("EGL device capability queries are unavailable")
    query = ctypes.CFUNCTYPE(ctypes.c_char_p, egl.EGLDeviceEXT, egl.EGLint)(address)
    return [(query(device, egl.EGL_EXTENSIONS) or b"").decode("ascii", errors="replace")
            for device in egl.eglQueryDevicesEXT(max_devices=64)]


def _configure_render_device():
    """Select Mesa software before MuJoCo can initialize hardware displays.

    Failed hardware probing can itself create enough driver threads and mappings
    to exhaust the worker's unchanged address-space limit. Querying extension
    strings does not create displays or GL contexts.
    """
    if os.environ.get("MUJOCO_GL", "egl").lower() != "egl":
        raise ValueError("Contained task rendering requires MUJOCO_GL=egl")
    if "MUJOCO_EGL_DEVICE_ID" in os.environ:
        return {"backend": "egl", "device_selection": "explicit_environment",
                "device_id": os.environ["MUJOCO_EGL_DEVICE_ID"], "width": 320, "height": 240}
    for index, extensions in enumerate(_egl_device_extensions()):
        if "EGL_MESA_device_software" in extensions.split():
            os.environ["MUJOCO_EGL_DEVICE_ID"] = str(index)
            return {"backend": "egl", "device_selection": "EGL_MESA_device_software",
                    "device_id": str(index), "width": 320, "height": 240}
    raise RuntimeError("No EGL_MESA_device_software device is available; "
                       "set MUJOCO_EGL_DEVICE_ID explicitly to select a rendering device")


def _render(runtime):
    from PIL import Image
    mj = runtime.mj
    model, data = runtime.model, runtime.data
    with mj.Renderer(model, height=240, width=320) as renderer:
        if model.ncam:
            camera = 0
        else:
            camera = mj.MjvCamera()
            mj.mjv_defaultCamera(camera)
            camera.lookat[:] = [.35, 0., .2]
            camera.distance, camera.azimuth, camera.elevation = 1.8, 135., -30.
        renderer.update_scene(data, camera=camera)
        output = io.BytesIO()
        Image.fromarray(renderer.render()).save(output, format="PNG")
    if output.tell() > 256*1024:
        raise ValueError("Native rendered PNG exceeds 256 KiB")
    return base64.b64encode(output.getvalue()).decode("ascii")


def execute(request):
    if (not isinstance(request, dict) or not {"operation", "composition", "task"} <= set(request)
            or set(request)-{"operation", "composition", "task", "snapshot", "max_steps", "render", "implementation_sha256"}):
        raise ValueError("Request requires operation, composition, task and optional snapshot, max_steps, render")
    verify_worker_request(request, WORKER_MODULE, _ROOT)
    if len(inspection._encode(request)) > MAX_REQUEST_BYTES:
        raise ValueError("Composed task request exceeds 8 MiB")
    operation = request["operation"]
    if operation not in {"sample", "trial"}:
        raise ValueError("Operation must be sample or trial")
    if type(request.get("render", False)) is not bool:
        raise ValueError("render must be boolean")
    if operation == "trial" and "snapshot" not in request:
        raise ValueError("Trial requires a saved native integration snapshot")
    if operation == "sample" and ("snapshot" in request or "max_steps" in request):
        raise ValueError("Sample cannot supply a snapshot or trial step budget")
    composition = request["composition"]
    if (not isinstance(composition, dict) or not {"scene", "nodes", "steps", "seed"} <= set(composition)
            or set(composition)-{"scene", "nodes", "steps", "seed", "package_root"}):
        raise ValueError("Invalid native scene composition request")
    integer(composition["steps"], "composition.steps", 1, 1)
    integer(composition["seed"], "seed", 0, 2**63-1)
    task = request["task"]
    if not isinstance(task, dict) or not {"kind", "resource_id", "version_id", "content_sha256", "data"} <= set(task):
        raise ValueError("Task must be a full immutable resource version record")
    reference = Reference.model_validate(composition_worker._ref(task)).model_dump(mode="json")
    if reference["kind"] != "task":
        raise ValueError("Task resource kind mismatch")
    task_data = validate_task(task["data"], composition["scene"])
    normalized_task = {**task, "data": task_data}
    max_steps = request.get("max_steps", task_data["max_steps"])
    integer(max_steps, "max_steps", 1, task_data["max_steps"])
    staged = {node["node_id"]: node for node in composition["nodes"]}
    robot = staged[task_data["robot_node_id"]]
    if robot["entrypoint"] is None or robot["asset"]["data"]["asset_type"] != "robot":
        raise ValueError("Composed Panda task requires an actual file-backed robot asset")
    import mujoco as mj
    import numpy as np
    identity = runtime_identity()
    model, summary = composition_worker._compose(composition, mj, np)
    summary["source_composed_model_identity_sha256"] = summary["model_identity_sha256"]
    summary["task_native_option_overrides"] = {"integrator": {"composition": int(model.opt.integrator), "task": "implicitfast"}}
    model.opt.integrator = mj.mjtIntegrator.mjINT_IMPLICITFAST
    summary["model_identity_sha256"] = digest({"composition": summary["source_composed_model_identity_sha256"],
        "task_native_option_overrides": summary["task_native_option_overrides"]})
    runtime = NativePushRuntime(mj, np, model, summary, normalized_task, identity)
    runtime.task_identity = digest(task)
    if "snapshot" in request:
        runtime.restore(request["snapshot"])
        snapshot = request["snapshot"]
    else:
        snapshot = runtime.initialize()
    result = {"schema_version": "composed-task-execution.v1", "operation": operation,
        "snapshot": snapshot, "initial_state": runtime.initial_state(), "observation": runtime.observation(),
        "runtime_identity": identity, "model_identity_sha256": summary["model_identity_sha256"],
        "task_identity_sha256": runtime.task_identity, "composition": summary,
        "task_contract": task_data, "bindings": runtime.bindings, "execution_status": "completed"}
    if request.get("render", False):
        result["renders"] = {"before_png_base64": _render(runtime)}
    if operation == "trial":
        result.update(runtime.trial(max_steps))
        if request.get("render", False):
            result["renders"]["after_png_base64"] = _render(runtime)
    if runtime_identity() != identity:
        raise ValueError("Native task runtime identity changed during execution")
    if len(inspection._encode(result)) > MAX_RESULT_BYTES:
        raise ValueError("Native task result exceeds 2 MiB")
    return result


def _read_request(path):
    # Same duplicate-field/nonfinite rejection and 8 MiB bound as composition.
    return composition_worker._read_request(path)


def _write_result(path, result):
    encoded = inspection._encode(result)
    if len(encoded) > MAX_RESULT_BYTES:
        raise ValueError("Native task result exceeds 2 MiB")
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name+'.', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(encoded)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args(argv)
    try:
        os.environ.setdefault("MUJOCO_GL", "egl")
        os.environ.setdefault("PYOPENGL_PLATFORM", "egl")
        os.environ.setdefault("LP_NUM_THREADS", "1")
        mesa = Path("/usr/share/glvnd/egl_vendor.d/50_mesa.json")
        if mesa.is_file():
            os.environ.setdefault("__EGL_VENDOR_LIBRARY_FILENAMES", str(mesa))
            os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
        inspection._configure_service_limits()
        import resource
        resource.setrlimit(resource.RLIMIT_FSIZE, (MAX_RESULT_BYTES, MAX_RESULT_BYTES))
        request = _read_request(args.request)
        rendering = _configure_render_device() if request.get("render") is True else None
        result = execute(request)
        if rendering is not None:
            result["rendering"] = rendering
        _write_result(args.result, result)
    except Exception as exc:
        diagnosis = inspection._diagnosis(exc)
        print(diagnosis, file=sys.stderr)
        _write_result(args.result, {"schema_version": "composed-task-execution.v1",
            "execution_status": "failed", "diagnosis": diagnosis, "success": False})
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
