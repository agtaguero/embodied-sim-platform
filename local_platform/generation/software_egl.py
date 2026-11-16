"""Select Mesa's software device before MuJoCo initializes an EGL display."""
from __future__ import annotations

import ctypes
from pathlib import Path

from .source_replay import _cached_hash, file_hash
import os

DEVICE_EXTENSION = "EGL_MESA_device_software"
SELECTION_POLICY = "unique_mesa_software_device.v1"


def _device_extensions():
    # Importing mujoco.egl here would initialize its display before selection.
    from OpenGL import EGL

    enumerate_address = EGL.eglGetProcAddress(b"eglQueryDevicesEXT")
    query_address = EGL.eglGetProcAddress(b"eglQueryDeviceStringEXT")
    if not enumerate_address or not query_address:
        raise ValueError("EGL software device inspection is unavailable")
    enumerate_devices = ctypes.CFUNCTYPE(
        EGL.EGLBoolean, EGL.EGLint, ctypes.POINTER(EGL.EGLDeviceEXT),
        ctypes.POINTER(EGL.EGLint))(enumerate_address)
    query = ctypes.CFUNCTYPE(ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int)(query_address)
    count = EGL.EGLint()
    if not enumerate_devices(0, None, ctypes.byref(count)) or count.value <= 0:
        raise ValueError("Mesa software device is missing")
    devices = (EGL.EGLDeviceEXT * count.value)()
    if not enumerate_devices(len(devices), devices, ctypes.byref(count)):
        raise ValueError("EGL device enumeration failed")
    result = []
    for device in devices[:count.value]:
        raw = query(device, 0x3055)  # EGL_EXTENSIONS
        result.append(raw.decode("ascii") if raw else "")
    return result


def configure_device():
    """Require a unique software device; never initialize a hardware fallback."""
    matches = [(index, extensions) for index, extensions in enumerate(_device_extensions())
               if DEVICE_EXTENSION in extensions.split()]
    if len(matches) != 1:
        raise ValueError("Expected exactly one Mesa software device")
    index, extensions = matches[0]
    os.environ["MUJOCO_EGL_DEVICE_ID"] = str(index)
    return {"device_index": index, "device_extensions": extensions}


from local_platform.native.software_egl_driver import ENVIRONMENT as ENVIRONMENT, driver_configuration as _driver_configuration


def identity(*, fresh=False):
    environment, drivers = _driver_configuration()
    files = {}
    for selected in drivers:
        path = Path(selected).resolve(strict=True)
        before = path.stat()
        stamp = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)
        digest = file_hash(path) if fresh else _cached_hash(str(path), stamp)
        after = path.stat()
        if stamp != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("Software rendering driver changed during verification")
        files[str(selected)] = {"path": str(path), "size_bytes": before.st_size, "sha256": digest}
    return {"environment": environment, "driver_files": files,
            "required_device_extension": DEVICE_EXTENSION, "required_renderer": "llvmpipe",
            "device_selection_policy": SELECTION_POLICY}


def configure(expected):
    if identity(fresh=True) != expected:
        raise ValueError("Software rendering driver differs from the frozen plan")
    os.environ.update(expected["environment"])
    # Device ordinals change when another GPU is hidden from this worker.
    # Select by the verified vendor's software extension before MuJoCo imports.
    return configure_device()
