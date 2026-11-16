"""Software rendering follows device identity, never host-specific ordinals."""
from copy import deepcopy
import json

import pytest

from local_platform.generation import (
    libero_software_renderer, robocasa_software_renderer, software_egl,
)


@pytest.mark.parametrize("renderer", [libero_software_renderer, robocasa_software_renderer])
@pytest.mark.parametrize("hardware_count", [0, 1, 2])
def test_software_selection_tracks_device_namespace(monkeypatch, renderer, hardware_count):
    import os

    fixed = {"required_device_extension": software_egl.DEVICE_EXTENSION, "environment": dict(renderer.ENVIRONMENT)}
    monkeypatch.setattr(software_egl, "identity", lambda **_: fixed)
    monkeypatch.setattr(software_egl, "_device_extensions", lambda:
                        ["EGL_EXT_device_drm"] * hardware_count + [software_egl.DEVICE_EXTENSION])
    for key, value in renderer.ENVIRONMENT.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("MUJOCO_EGL_DEVICE_ID", "99")
    result = renderer.configure(fixed)
    assert result == {"device_index": hardware_count,
                      "device_extensions": software_egl.DEVICE_EXTENSION}
    assert os.environ["MUJOCO_EGL_DEVICE_ID"] == str(hardware_count)
    assert os.environ["CUDA_VISIBLE_DEVICES"] == ""


@pytest.mark.parametrize("extensions", [[], ["EGL_EXT_device_drm"],
    [software_egl.DEVICE_EXTENSION] * 2, [software_egl.DEVICE_EXTENSION + "_not_software"]])
def test_missing_ambiguous_or_hardware_devices_never_select_a_fallback(monkeypatch, extensions):
    import os

    monkeypatch.setattr(software_egl, "_device_extensions", lambda: extensions)
    monkeypatch.setenv("MUJOCO_EGL_DEVICE_ID", "unchanged")
    with pytest.raises(ValueError, match="exactly one Mesa software device"):
        software_egl.configure_device()
    assert os.environ["MUJOCO_EGL_DEVICE_ID"] == "unchanged"


@pytest.mark.parametrize("renderer", [libero_software_renderer, robocasa_software_renderer])
def test_old_fixed_ordinal_identity_cannot_authorize_new_selection(tmp_path, monkeypatch, renderer):
    vendor = tmp_path / "vendor.json"
    vendor.write_text(json.dumps({"ICD": {"library_path": "libEGL_mesa.so.0"}}))
    monkeypatch.setattr(software_egl, "_driver_configuration", lambda:
                        ({**renderer.ENVIRONMENT, "__EGL_VENDOR_LIBRARY_FILENAMES": str(vendor)}, (vendor,)))
    fixed = renderer.identity(fresh=True)
    assert fixed["device_selection_policy"] == software_egl.SELECTION_POLICY
    assert "MUJOCO_EGL_DEVICE_ID" not in fixed["environment"]
    old = deepcopy(fixed)
    old.pop("device_selection_policy")
    old["environment"]["MUJOCO_EGL_DEVICE_ID"] = "2"
    monkeypatch.setattr(software_egl, "configure_device", lambda: pytest.fail("Must reject before EGL"))
    with pytest.raises(ValueError, match="differs from the frozen plan"):
        renderer.configure(old)


def test_explicit_driver_layout_is_not_tied_to_host_architecture(tmp_path, monkeypatch):
    vendor = tmp_path / "deployment/vendor.json"
    vendor.parent.mkdir()
    vendor.write_text(json.dumps({"ICD": {"library_path": "libEGL_mesa.so.0"}}))
    library = tmp_path / "custom-architecture/lib"
    library.mkdir(parents=True)
    for variable, filename in (("SIM_PLATFORM_EGL_LIBRARY", "libEGL.so.1"),
                               ("SIM_PLATFORM_MESA_EGL_LIBRARY", "libEGL_mesa.so.0"),
                               ("SIM_PLATFORM_MESA_DRI_LIBRARY", "swrast_dri.so")):
        path = library / filename
        path.write_bytes(b"frozen driver fixture")
        monkeypatch.setenv(variable, str(path))
    monkeypatch.setenv("SIM_PLATFORM_MESA_VENDOR_JSON", str(vendor))
    monkeypatch.setenv("LP_NUM_THREADS", "7")
    from local_platform.native import software_egl_driver
    monkeypatch.setattr(software_egl_driver.ctypes.util, "find_library", lambda name: pytest.fail("Explicit deployment paths must be used"))
    actual = software_egl.identity(fresh=True)
    assert actual["environment"]["LIBGL_DRIVERS_PATH"] == str(library)
    assert actual["environment"]["LD_LIBRARY_PATH"].split(":")[0] == str(library)
    assert "LP_NUM_THREADS" not in actual["environment"]
    monkeypatch.setattr(software_egl, "configure_device", lambda: {})
    software_egl.configure(actual)
    assert __import__("os").environ["LP_NUM_THREADS"] == "7"
