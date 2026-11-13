"""Explicit software EGL binding for the new RoboCasa source provider only."""
from __future__ import annotations

import json
import os
from pathlib import Path

from .source_replay import _cached_hash, file_hash
from .software_egl import DEVICE_EXTENSION, SELECTION_POLICY, configure_device

ENVIRONMENT = {"__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json",
               "LIBGL_ALWAYS_SOFTWARE": "1", "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
               # Empty CUDA visibility hides every GPU while avoiding robosuite
               # 1.4's invalid equivalence check between CUDA and EGL indices.
               "CUDA_VISIBLE_DEVICES": "", "LP_NUM_THREADS": "2"}
DRIVER_FILES = (ENVIRONMENT["__EGL_VENDOR_LIBRARY_FILENAMES"],
                "/usr/lib/x86_64-linux-gnu/libEGL.so.1",
                "/usr/lib/x86_64-linux-gnu/libEGL_mesa.so.0",
                "/usr/lib/x86_64-linux-gnu/dri/swrast_dri.so")


def identity(*, fresh=False):
    files = {}
    for selected in DRIVER_FILES:
        path = Path(selected).resolve(strict=True)
        before = path.stat()
        stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        digest = file_hash(path) if fresh else _cached_hash(str(path), stamp)
        after = path.stat()
        if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("Software rendering driver changed during verification")
        files[selected] = {"path": str(path), "size_bytes": before.st_size, "sha256": digest}
    vendor = json.loads(Path(ENVIRONMENT["__EGL_VENDOR_LIBRARY_FILENAMES"]).read_text())
    if vendor.get("ICD", {}).get("library_path") != "libEGL_mesa.so.0":
        raise ValueError("Software rendering vendor configuration is not Mesa")
    return {"environment": dict(ENVIRONMENT), "driver_files": files,
            "required_device_extension": DEVICE_EXTENSION, "required_renderer": "llvmpipe",
            "device_selection_policy": SELECTION_POLICY}


def configure(expected):
    if identity(fresh=True) != expected:
        raise ValueError("Software rendering driver differs from the frozen plan")
    os.environ.update(ENVIRONMENT)
    # Device ordinals change when another GPU is hidden from this worker.
    # Select by the verified vendor's software extension before MuJoCo imports.
    return configure_device()


def inspect_current(env, device):
    from OpenGL import GL
    context = env.sim._render_context_offscreen
    if context is None:
        raise ValueError("RoboCasa software rendering context is unavailable")
    context.gl_ctx.make_current()
    result = dict(device)
    result["native_pending_gl_error_before_query"] = int(GL.glGetError())
    for name, enum in (("renderer", GL.GL_RENDERER), ("vendor", GL.GL_VENDOR), ("version", GL.GL_VERSION)):
        value = GL.glGetString(enum)
        if not value:
            raise ValueError("Actual RoboCasa renderer identity is unavailable")
        result[name] = value.decode("ascii")
    if "llvmpipe" not in result["renderer"].lower() or result["vendor"] != "Mesa":
        raise ValueError("Actual RoboCasa renderer is not the pinned Mesa llvmpipe binding")
    if int(GL.glGetError()) != 0:
        raise ValueError("RoboCasa renderer identity query failed")
    result["physics"] = "MuJoCo CPU"
    result["rendering"] = "Mesa llvmpipe software"
    return result
