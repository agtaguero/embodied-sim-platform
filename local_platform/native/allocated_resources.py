"""Bind native rendering to an execution lease before loading an engine.

CUDA ordinal zero is private to a worker. EGL ordinals are independent, so EGL
selection uses the driver's persistent device UUID, never the CUDA ordinal.
The SAPIEN adapters change device construction only, not simulator algorithms.
"""
import ctypes
import csv
import io
import subprocess
import os
from pathlib import Path
import sys
import uuid

from .cpu_resources import assigned_cpu_threads
from local_platform.native.environment import allowed_environment


_BOUND_SAPIEN = None


def assigned_gpu():
    assigned = os.environ.get("SIM_PLATFORM_ASSIGNED_GPU")
    if assigned and os.environ.get("CUDA_VISIBLE_DEVICES") != assigned:
        raise RuntimeError("CUDA visibility differs from the execution lease")
    return assigned


def _require_gpu_lease():
    assigned = assigned_gpu()
    slots = os.environ.get("SIM_PLATFORM_CPU_SLOTS", "")
    threads = os.environ.get("SIM_PLATFORM_CPU_THREADS", "")
    if not assigned or not slots.isdecimal() or int(slots) < 1 or threads != slots:
        raise RuntimeError("A GPU renderer requires a GPU execution lease and its CPU budget")
    return assigned


def _verify_cuda(assigned):
    cuda = ctypes.CDLL("libcuda.so.1")
    count, device = ctypes.c_int(), ctypes.c_int()
    value = (ctypes.c_ubyte * 16)()
    if (cuda.cuInit(0) != 0 or cuda.cuDeviceGetCount(ctypes.byref(count)) != 0
            or count.value != 1 or cuda.cuDeviceGet(ctypes.byref(device), 0) != 0
            or cuda.cuDeviceGetUuid_v2(ctypes.byref(value), device) != 0):
        raise RuntimeError("CUDA did not expose exactly the leased GPU")
    if "GPU-" + str(uuid.UUID(bytes=bytes(value))) != assigned:
        raise RuntimeError("CUDA device UUID differs from the execution lease")


def _egl_devices():
    egl = ctypes.CDLL("libEGL.so.1")
    egl.eglGetProcAddress.argtypes = [ctypes.c_char_p]
    egl.eglGetProcAddress.restype = ctypes.c_void_p

    def procedure(name, result, *args):
        address = egl.eglGetProcAddress(name.encode())
        if not address:
            raise RuntimeError("EGL device UUID selection is unavailable: " + name)
        return ctypes.CFUNCTYPE(result, *args)(address)

    enumerate_devices = procedure("eglQueryDevicesEXT", ctypes.c_uint, ctypes.c_int,
                                  ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_int))
    extensions = procedure("eglQueryDeviceStringEXT", ctypes.c_char_p, ctypes.c_void_p, ctypes.c_int)
    binary = procedure("eglQueryDeviceBinaryEXT", ctypes.c_uint, ctypes.c_void_p,
                       ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int))
    count = ctypes.c_int()
    if not enumerate_devices(0, None, ctypes.byref(count)) or count.value <= 0:
        raise RuntimeError("No EGL devices can be enumerated")
    devices = (ctypes.c_void_p * count.value)()
    if not enumerate_devices(len(devices), devices, ctypes.byref(count)):
        raise RuntimeError("EGL device enumeration failed")
    result = []
    for index, device in enumerate(devices[:count.value]):
        supported = (extensions(device, 0x3055) or b"").split()  # EGL_EXTENSIONS
        # NV CUDA excludes alternate Mesa drivers exposing the same hardware.
        if not {b"EGL_NV_device_cuda", b"EGL_EXT_device_persistent_id"} <= set(supported):
            continue
        value, size = (ctypes.c_ubyte * 16)(), ctypes.c_int()
        if not binary(device, 0x335C, 16, value, ctypes.byref(size)) or size.value != 16:
            raise RuntimeError("EGL GPU UUID query failed")
        result.append((index, "GPU-" + str(uuid.UUID(bytes=bytes(value)))))
    return result


def configure_egl(assigned):
    matches = [index for index, value in _egl_devices() if value == assigned]
    if len(matches) != 1:
        raise RuntimeError("The leased GPU must map to exactly one NVIDIA EGL device")
    os.environ.update(MUJOCO_GL="egl", PYOPENGL_PLATFORM="egl", MUJOCO_EGL_DEVICE_ID=str(matches[0]))
    return matches[0]


def configure_sapien(assigned):
    global _BOUND_SAPIEN
    if _BOUND_SAPIEN is not None:
        if _BOUND_SAPIEN != assigned:
            raise RuntimeError("A native worker cannot switch its leased GPU")
        return
    import sapien
    if hasattr(sapien, "Device"):
        # SAPIEN 3. The compatibility renderer ignores its kwargs, so bind its
        # native base directly. Scene() constructs RenderSystem through this module.
        allocated = sapien.Device("cuda:0")
        if not allocated.is_cuda() or allocated.cuda_id != 0:
            raise RuntimeError("SAPIEN failed to resolve the lease's CUDA device")
        render_system = sapien.render.RenderSystem
        native_renderer = sapien.render.SapienRenderer
        compatibility_renderer = sapien.SapienRenderer

        class AllocatedRenderSystem(render_system):
            def __init__(self, device=None):
                if device is not None:
                    candidate = sapien.Device(device) if isinstance(device, str) else device
                    if candidate.pci_string != allocated.pci_string:
                        raise RuntimeError("SAPIEN requested a device outside its execution lease")
                super().__init__(allocated)

        class AllocatedNativeRenderer(native_renderer):
            def __init__(self, device=None):
                if device is not None:
                    candidate = sapien.Device(device) if isinstance(device, str) else device
                    if candidate.pci_string != allocated.pci_string:
                        raise RuntimeError("SAPIEN requested a device outside its execution lease")
                super().__init__(allocated)

        class AllocatedRenderer(compatibility_renderer):
            def __init__(self, **kwargs):
                selected = kwargs.pop("device", None)
                if selected is not None:
                    candidate = sapien.Device(selected) if isinstance(selected, str) else selected
                    if candidate.pci_string != allocated.pci_string:
                        raise RuntimeError("SAPIEN requested a device outside its execution lease")
                native_renderer.__init__(self, allocated)

        # Wrapper Scene() calls pysapien.render directly; patch both exported
        # namespaces because sapien.render is a distinct Python re-export module.
        sapien.render.RenderSystem = AllocatedRenderSystem
        sapien.pysapien.render.RenderSystem = AllocatedRenderSystem
        sapien.render.SapienRenderer = AllocatedNativeRenderer
        sapien.pysapien.render.SapienRenderer = AllocatedNativeRenderer
        sapien.SapienRenderer = AllocatedRenderer
        if "sapien.wrapper.renderer" in sys.modules:
            sys.modules["sapien.wrapper.renderer"].SapienRenderer = AllocatedRenderer
        if "sapien.core" in sys.modules:
            sys.modules["sapien.core"].SapienRenderer = AllocatedRenderer
    else:
        # SAPIEN 2 is used by the pinned Simpler evaluator. Its renderer accepts
        # the CUDA logical alias, which maps through this worker's UUID mask.
        import sapien.core as core
        original = core.SapienRenderer

        class AllocatedRenderer(original):
            def __init__(self, *args, **kwargs):
                if len(args) > 4:
                    raise RuntimeError("Use the leased renderer device as a keyword")
                selected = kwargs.pop("device", "cuda:0")
                if selected not in ("", "cuda:0"):
                    raise RuntimeError("SAPIEN requested a device outside its execution lease")
                super().__init__(*args, device="cuda:0", **kwargs)

        core.SapienRenderer = AllocatedRenderer
    _BOUND_SAPIEN = assigned


def configure_worker(renderer=None):
    """Apply an allocated worker's engine-specific device boundary once."""
    assigned = _require_gpu_lease() if renderer else assigned_gpu()
    if assigned is None:
        return None
    _verify_cuda(assigned)
    if renderer == "egl":
        return configure_egl(assigned)
    if renderer == "sapien":
        configure_sapien(assigned)
    elif renderer is not None:
        raise ValueError("Unknown allocated renderer: " + str(renderer))
    return assigned


def cpu_threads():
    """Use the common deployment budget, including for explicit Torch APIs."""
    return assigned_cpu_threads()


def renderer_identity(environment):
    """Allocation is per attempt; frozen code/input identity is device-independent."""
    result = dict(environment)
    result["CUDA_VISIBLE_DEVICES"] = "execution_lease_gpu_uuid"
    result["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    result["MUJOCO_EGL_DEVICE_ID"] = "execution_lease_egl_uuid"
    return result


def configure_isaaclab():
    """Isaac Sim 5.1 uses physical renderer indices, independent of CUDA masks."""
    assigned = _require_gpu_lease()
    _verify_cuda(assigned)
    result = subprocess.run(["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader,nounits"],
                            capture_output=True, text=True, check=True, timeout=10, env=allowed_environment())
    matches = [int(row[0].strip()) for row in csv.reader(io.StringIO(result.stdout))
               if len(row) == 2 and row[0].strip().isdecimal() and row[1].strip() == assigned]
    if len(matches) != 1:
        raise RuntimeError("The leased GPU must have one physical renderer index")
    physical = matches[0]
    from isaaclab.app import AppLauncher
    original = AppLauncher._resolve_device_settings
    AppLauncher._SIM_APP_CFG_TYPES = {**AppLauncher._SIM_APP_CFG_TYPES,
                                      "limit_cpu_threads": [int], "max_gpu_count": [int]}

    def resolve(launcher, arguments):
        arguments["device"] = "cuda:0"
        original(launcher, arguments)
        # active_gpu is nvidia-smi order; physics_gpu is the masked CUDA ordinal.
        # Do not let Kit auto-enable rendering across GPUs owned by other jobs.
        arguments.update(active_gpu=physical, physics_gpu=0, multi_gpu=False, max_gpu_count=1)
        threads = cpu_threads()
        if threads is not None:
            arguments["limit_cpu_threads"] = threads

    AppLauncher._resolve_device_settings = resolve

    resolve_kit_args = AppLauncher._resolve_kit_args

    def private_kit_args(launcher, arguments):
        resolve_kit_args(launcher, arguments)
        reserved = ("--portable-root", "--/app/tokens/data", "--/app/tokens/logs",
                    "--/persistent/physics/numThreads")
        if any(value.startswith(reserved) for value in launcher._kit_args):
            raise ValueError("Kit data roots and CPU budget belong to the execution supervisor")
        # Kit's compiler cache is designed to be shared across applications.
        # Isolate task state/logs without forcing every task to rebuild that cache.
        root = Path.cwd() / "kit-runtime"
        extra = ["--/app/tokens/data=" + str(root / "data"),
                 "--/app/tokens/logs=" + str(root / "logs"),
                 "--/persistent/physics/numThreads=" + str(cpu_threads())]
        launcher._kit_args.extend(extra)
        sys.argv.extend(extra)

    AppLauncher._resolve_kit_args = private_kit_args
