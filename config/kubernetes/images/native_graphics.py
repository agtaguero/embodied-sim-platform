"""Write loader metadata inside selected native image builds. Device libraries come from the node."""

import json
from pathlib import Path


def manifests(inventory):
    names = {runtime["name"] for runtime in inventory["runtimes"]}
    vulkan = names & {"simpler", "maniskill", "generation-maniskill", "robotwin", "robodojo"}
    result = {}
    if vulkan or names & {"capture-mujoco", "libero", "robocasa"}:
        # On headless nodes libGLX_nvidia may also need the EGL vendor mapping
        # to enumerate Vulkan devices. Preserve Mesa and runtime CDI overrides.
        result["glvnd/egl_vendor.d/10_nvidia.json"] = {"library_path": "libEGL_nvidia.so.0"}
    if vulkan:
        # Same loader contract as the pinned SAPIEN 3.0.3 wheel. SAPIEN 2.2.2
        # has no bundled manifests. Do not copy a workstation's driver version.
        result["vulkan/icd.d/nvidia_icd.json"] = {"library_path": "libGLX_nvidia.so.0", "api_version": "1.2.140"}
    return {name: {"file_format_version": "1.0.0", "ICD": icd} for name, icd in result.items()}


def write_manifests(inventory, share):
    for relative, data in manifests(inventory).items():
        path = share / relative
        if path.exists():
            if json.loads(path.read_bytes()) != data:
                raise ValueError(f"Base image has conflicting graphics metadata at {relative}")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as stream:
            stream.write(json.dumps(data, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    write_manifests(json.loads(Path("/opt/native-build/inventory.json").read_bytes()), Path("/usr/share"))
