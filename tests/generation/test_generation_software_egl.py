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

    fixed = {"required_device_extension": software_egl.DEVICE_EXTENSION}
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
    monkeypatch.setitem(renderer.ENVIRONMENT, "__EGL_VENDOR_LIBRARY_FILENAMES", str(vendor))
    monkeypatch.setattr(software_egl, "DRIVER_FILES", (str(vendor),))
    fixed = renderer.identity(fresh=True)
    assert fixed["device_selection_policy"] == software_egl.SELECTION_POLICY
    assert "MUJOCO_EGL_DEVICE_ID" not in fixed["environment"]
    old = deepcopy(fixed)
    old.pop("device_selection_policy")
    old["environment"]["MUJOCO_EGL_DEVICE_ID"] = "2"
    monkeypatch.setattr(software_egl, "configure_device", lambda: pytest.fail("Must reject before EGL"))
    with pytest.raises(ValueError, match="differs from the frozen plan"):
        renderer.configure(old)
