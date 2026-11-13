"""Select Mesa's software device before MuJoCo initializes an EGL display."""
from __future__ import annotations

import ctypes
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
