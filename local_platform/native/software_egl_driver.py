"""Discover Mesa software EGL libraries in the current deployment."""
import ctypes.util
import json
import os
from pathlib import Path
import subprocess
from local_platform.native.environment import allowed_environment

ENVIRONMENT = {"LIBGL_ALWAYS_SOFTWARE": "1", "MUJOCO_GL": "egl", "PYOPENGL_PLATFORM": "egl",
               # Empty CUDA visibility hides every GPU while avoiding robosuite
               # 1.4's invalid equivalence check between CUDA and EGL indices.
               "CUDA_VISIBLE_DEVICES": ""}


def _library_path(name, setting):
    configured = os.environ.get(setting)
    if configured:
        return Path(configured).resolve(strict=True)
    soname = ctypes.util.find_library(name)
    if not soname:
        raise ValueError(f"Software EGL library {name} is unavailable; configure {setting}")
    # Follow the same deployment search path before consulting the system cache.
    for directory in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep):
        if directory and (Path(directory) / soname).is_file():
            return (Path(directory) / soname).resolve(strict=True)
    result = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True, timeout=5, check=True, env=allowed_environment())
    paths = {Path(line.split("=>", 1)[1].strip()).resolve(strict=True)
             for line in result.stdout.splitlines()
             if "=>" in line and line.split()[0] == soname}
    if len(paths) != 1:
        raise ValueError(f"Software EGL library {name} is ambiguous; configure {setting}")
    return paths.pop()


def driver_configuration():
    """Discover deployment libraries without assuming a host CPU architecture."""
    configured = os.environ.get("SIM_PLATFORM_MESA_VENDOR_JSON")
    if configured:
        vendors = [Path(configured).resolve(strict=True)]
    else:
        vendors = []
        for directory in (Path("/etc/glvnd/egl_vendor.d"), Path("/usr/share/glvnd/egl_vendor.d")):
            for candidate in directory.glob("*.json"):
                value = json.loads(candidate.read_text())
                if Path(value.get("ICD", {}).get("library_path", "")).name == "libEGL_mesa.so.0":
                    vendors.append(candidate.resolve(strict=True))
        vendors = sorted(set(vendors))
    if len(vendors) != 1:
        raise ValueError("Expected one Mesa vendor file; configure SIM_PLATFORM_MESA_VENDOR_JSON")
    vendor = vendors[0]
    value = json.loads(vendor.read_text())
    if Path(value.get("ICD", {}).get("library_path", "")).name != "libEGL_mesa.so.0":
        raise ValueError("Software rendering vendor configuration is not Mesa")
    egl = _library_path("EGL", "SIM_PLATFORM_EGL_LIBRARY")
    mesa = _library_path("EGL_mesa", "SIM_PLATFORM_MESA_EGL_LIBRARY")
    driver = Path(os.environ.get("SIM_PLATFORM_MESA_DRI_LIBRARY", str(mesa.parent / "dri/swrast_dri.so"))).resolve(strict=True)
    library_paths = list(dict.fromkeys((str(egl.parent), str(mesa.parent),
                                        *(value for value in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep) if value))))
    environment = {**ENVIRONMENT, "__EGL_VENDOR_LIBRARY_FILENAMES": str(vendor),
                   "LIBGL_DRIVERS_PATH": str(driver.parent), "LD_LIBRARY_PATH": os.pathsep.join(library_paths)}
    return environment, (vendor, egl, mesa, driver)


def software_environment():
    """Loader environment for the discovered and explicitly selected Mesa driver."""
    return driver_configuration()[0]
