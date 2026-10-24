import copy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy as np
import pytest

from local_platform.generation import libero_suite_sources as sources
from local_platform.generation import libero_software_renderer as renderer
from local_platform.generation.source_replay import file_hash


def test_four_fixed_suite_sources_bind_exact_registered_native_tasks():
    from local_platform.runners.libero import resolve_task
    registered = sources.definitions()
    assert len(registered) == 4
    tasks = [resolve_task(source["task_id"]) for source in registered]
    assert {task["suite"] for task in tasks} == {"libero_goal", "libero_object", "libero_90", "libero_10"}
    assert len({source["task_id"] for source in registered}) == 4
    for source, task in zip(registered, tasks):
        binding = source["source_task_binding"]
        assert binding["native_bddl_sha256"] == task["bddl_sha256"]
        assert binding["bddl_file_name"] == "libero/libero/" + task["bddl_file"]
        assert source["source_revision"] in source["url"]
        assert source["url"].endswith(f"/{task['suite']}/{task['native_id']}_demo.hdf5")
    assert sum(source["size_bytes"] for source in registered) == 2429265757


@pytest.fixture
def official_file(tmp_path, monkeypatch):
    path = tmp_path / "official.hdf5"
    binding = {"bddl_file_name": "libero/libero/bddl_files/libero_goal/unit.bddl", "tag": "libero-v1",
               "problem_info": {"language_instruction": "unit"}, "legacy_bddl_file_name": "chiliocosm/unit.bddl",
               "native_bddl_sha256": "native-bddl"}
    with h5py.File(path, "w") as data:
        group = data.create_group("data")
        for key in ("bddl_file_name", "tag"):
            group.attrs[key] = binding[key]
        group.attrs["problem_info"] = json.dumps(binding["problem_info"])
        group.attrs["env_args"] = json.dumps({"bddl_file": binding["legacy_bddl_file_name"],
            "env_kwargs": {"bddl_file_name": binding["legacy_bddl_file_name"]}})
        for index in range(2):
            episode = group.create_group(f"demo_{index}")
            episode.create_dataset("actions", data=np.zeros((3, 7)))
            episode.create_dataset("states", data=np.zeros((3, 12)))
            episode.attrs["model_file"] = "<mujoco/>"
    source = {"id": "suite-unit", "benchmark_id": "libero", "task_id": "libero_goal/unit", "robot_id": "Panda",
              "control_mode": "OSC_POSE", "archive": "hdf5", "sha256": file_hash(path), "size_bytes": path.stat().st_size,
              "source_task_binding": binding}
    source["files"] = {"trajectory.h5": {k:source[k] for k in ("sha256", "size_bytes")}}
    monkeypatch.setattr(sources, "definitions", lambda: [source])
    from local_platform.runners import libero
    monkeypatch.setattr(libero, "resolve_task", lambda _: {"bddl_sha256": "native-bddl"})
    return tmp_path, path, source


def test_hardlink_install_preserves_verified_source_and_refuses_mutation(official_file):
    root, archive, source = official_file
    fixed = sources.prepare(source["id"], root, archive_path=archive)
    installed = Path(fixed["directory"]) / "trajectory.h5"
    assert archive.stat().st_ino == installed.stat().st_ino
    assert sources.prepare(source["id"], root, archive_path=archive) == fixed
    spec = {"execution": {"official_source": fixed, "runtime_root": str(root)},
            "recipe": {**source, "method": "SOURCE_REPLAY", "provider": "libero_suite_source_replay"},
            "request": {"max_candidates": 2}}
    assert sources.verify_source(spec) == fixed
    with h5py.File(archive, "r+") as data:
        data["data/demo_0/actions"][0, 0] = .2
    with pytest.raises(ValueError, match="checksum differs"):
        sources.source_identity(source["id"], root, fresh=True)


def test_invalid_source_never_publishes_or_overwrites_existing_directory(official_file):
    root, archive, source = official_file
    source["source_task_binding"]["tag"] = "different"
    with pytest.raises(ValueError, match="metadata differs"):
        sources.prepare(source["id"], root, archive_path=archive)
    destination = root / ".local-data/source-replay" / source["id"]
    assert not destination.exists()
    destination.mkdir()
    protected = destination / "user-record.txt"
    protected.write_text("preserve")
    with pytest.raises(ValueError, match="尚未准备"):
        sources.prepare(source["id"], root, archive_path=archive)
    assert protected.read_text() == "preserve"


def test_source_index_provider_and_task_are_rechecked(official_file):
    root, archive, source = official_file
    fixed = sources.prepare(source["id"], root, archive_path=archive)
    spec = {"execution": {"official_source": fixed, "runtime_root": str(root)},
            "recipe": {**source, "method": "SOURCE_REPLAY", "provider": "libero_suite_source_replay"},
            "request": {"max_candidates": 2}}
    for field, value in (("task_id", "other"), ("control_mode", "other"), ("provider", "libero_source_replay")):
        bad = copy.deepcopy(spec)
        bad["recipe"][field] = value
        with pytest.raises(ValueError):
            sources.verify_source(bad)
    bad = copy.deepcopy(spec)
    bad["request"]["max_candidates"] = 3
    with pytest.raises(ValueError, match="budget"):
        sources.verify_source(bad)
    manifest_path = Path(fixed["directory"]) / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["episodes"][0]["steps"] += 1
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="index differs"):
        sources.source_identity(source["id"], root, fresh=True)


def test_archive_symlink_is_not_a_verified_install_source(official_file):
    root, archive, source = official_file
    link = root / "linked.hdf5"
    link.symlink_to(archive)
    with pytest.raises(ValueError, match="regular file"):
        sources.prepare(source["id"], root, archive_path=link)


def test_worker_rehashes_driver_bytes_even_when_timestamp_cache_is_stale(tmp_path, monkeypatch):
    vendor = tmp_path / "vendor.json"
    vendor.write_text(json.dumps({"ICD": {"library_path": "libEGL_mesa.so.0"}}))
    driver = tmp_path / "driver.so"
    driver.write_bytes(b"original")
    monkeypatch.setitem(renderer.ENVIRONMENT, "__EGL_VENDOR_LIBRARY_FILENAMES", str(vendor))
    monkeypatch.setattr(renderer, "DRIVER_FILES", (str(vendor), str(driver)))
    fixed = renderer.identity()
    driver.write_bytes(b"modified")
    # Filesystems may retain the same timestamps for two rapid same-size writes.
    # Worker admission must rehash the actual bytes, not trust catalog caching.
    assert renderer.identity(fresh=True) != fixed
    with pytest.raises(ValueError, match="differs"):
        renderer.configure(fixed)


@pytest.mark.parametrize("name,vendor", [("Mesa Intel Graphics", "Intel"), ("NVIDIA", "NVIDIA"), ("llvmpipe", "unexpected")])
def test_actual_hardware_renderer_is_rejected(monkeypatch, name, vendor):
    import sys
    gl = SimpleNamespace(GL_RENDERER=1, GL_VENDOR=2, GL_VERSION=3,
                         glGetString=lambda value: {1:name,2:vendor,3:"version"}[value].encode())
    monkeypatch.setitem(sys.modules, "OpenGL", SimpleNamespace(GL=gl))
    env = SimpleNamespace(sim=SimpleNamespace(_render_context_offscreen=SimpleNamespace(
        gl_ctx=SimpleNamespace(make_current=lambda:None))))
    with pytest.raises(ValueError, match="llvmpipe"):
        renderer.inspect_current(env, {"device_index":2})


@pytest.mark.parametrize("devices,extension,error", [
    ([0], b"EGL_MESA_device_software", "missing"),
    ([0, 1, 2], b"EGL_EXT_device_drm", "not a software device"),
])
def test_missing_or_hardware_egl_device_never_falls_back(monkeypatch, devices, extension, error):
    import sys
    fixed = {"required_device_extension": "EGL_MESA_device_software"}
    monkeypatch.setattr(renderer, "identity", lambda **_: fixed)
    egl = SimpleNamespace(eglQueryDevicesEXT=lambda: devices, eglGetProcAddress=lambda _: 1)
    monkeypatch.setitem(sys.modules, "mujoco", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "mujoco.egl", SimpleNamespace(egl_ext=egl))
    monkeypatch.setattr(renderer.ctypes, "CFUNCTYPE", lambda *_: lambda _: lambda *_: extension)
    # Keep process environment restoration under pytest's monkeypatch ownership.
    for key, value in renderer.ENVIRONMENT.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(ValueError, match=error):
        renderer.configure(fixed)


def test_actual_software_identity_is_retained_in_full(monkeypatch):
    import sys
    values = {1:b"llvmpipe (test)", 2:b"Mesa", 3:b"4.5 test"}
    gl = SimpleNamespace(GL_RENDERER=1, GL_VENDOR=2, GL_VERSION=3, glGetString=values.__getitem__)
    monkeypatch.setitem(sys.modules, "OpenGL", SimpleNamespace(GL=gl))
    env = SimpleNamespace(sim=SimpleNamespace(_render_context_offscreen=SimpleNamespace(
        gl_ctx=SimpleNamespace(make_current=lambda:None))))
    device = {"device_index":2,"device_extensions":"EGL_MESA_device_software","cuda_device_count":0}
    actual = renderer.inspect_current(env, device)
    assert all(actual[key] == value for key, value in device.items())
    assert actual["renderer"] == "llvmpipe (test)"
    assert actual["physics"] == "MuJoCo CPU"
