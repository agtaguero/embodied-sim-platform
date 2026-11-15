"""Installed assets remain independent of disposable download/build caches."""
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
import socket
import sys
from types import ModuleType, SimpleNamespace
import zipfile

import pytest

from local_platform.runners import maniskill as runner


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("custom_assets", [False, True])
def test_runtime_probe_uses_asset_root_for_native_environment_and_physx(monkeypatch, tmp_path, custom_assets):
    asset_root = tmp_path / "installed-assets" if custom_assets else ROOT / ".runtimes/assets/maniskill"
    if custom_assets:
        monkeypatch.setenv("MS_ASSET_DIR", str(asset_root))
        library = asset_root / "physx/storage-path-fixture/libPhysXGpu_64.so"
        library.parent.mkdir(parents=True)
        library.write_bytes(b"fixture library; never loaded")
    else:
        monkeypatch.delenv("MS_ASSET_DIR", raising=False)
    calls = []

    def probe(*args, **kwargs):
        calls.append(kwargs["env"])
        return SimpleNamespace(stdout=json.dumps({
            "version": "3.0.1", "physx_version": "storage-path-fixture", "cuda_available": True,
            "render_device_available": True, "svgpathtools": True,
            "tasks": [task["native_id"] for task in runner.catalog()["tasks"]],
        }))

    monkeypatch.setattr(runner.subprocess, "run", probe)
    status = runner.runtime_status(sys.executable)
    assert status["available"]
    assert status["asset_root"] == str(asset_root)
    assert calls[0]["MS_ASSET_DIR"] == str(asset_root)
    assert status["gpu_physics_available"] is custom_assets


@pytest.mark.parametrize("fail,custom_hf_cache", [(False, False), (True, False), (False, True)])
def test_asset_install_separates_downloads_and_preserves_install_markers(
    monkeypatch, tmp_path, fail, custom_hf_cache,
):
    asset_root = tmp_path / "installed-assets"
    monkeypatch.setenv("MS_ASSET_DIR", str(asset_root))
    monkeypatch.delenv("HF_XET_CACHE", raising=False)
    if custom_hf_cache:
        monkeypatch.setenv("HF_XET_CACHE", str(tmp_path / "custom-xet"))
    # Keep installer defaults local to this test, including its socket timeout.
    for name in ("HF_HUB_DISABLE_XET", "HF_XET_HIGH_PERFORMANCE"):
        monkeypatch.setenv(name, os.environ.get(name, "1"))
    monkeypatch.setattr(socket, "setdefaulttimeout", lambda timeout: None)

    task = runner.task_metadata("PickSingleYCB-v1")
    asset = task["required_assets"][0]
    installed = asset_root / asset["path"]
    marker = installed.with_name(installed.name + ".sim-platform-incomplete")
    archive = ROOT / ".cache/downloads/maniskill/ycb.zip"
    downloads = []

    @dataclass
    class Source:
        url: str
        checksum: str

    def download_archive(url, destination, checksum):
        downloads.append((url, Path(destination), checksum))
        assert marker.is_file()
        return destination

    def install_native(source, **kwargs):
        assert source.url == archive.as_uri()
        installed.mkdir(parents=True)
        (installed / "fixture.obj").write_text("native asset fixture")
        if fail:
            raise RuntimeError("fixture extraction failed")

    modules = {name: ModuleType(name) for name in (
        "mani_skill", "mani_skill.envs", "mani_skill.utils", "mani_skill.utils.assets",
        "mani_skill.utils.download_asset",
    )}
    modules["mani_skill.utils.assets"].DATA_SOURCES = {
        asset["id"]: Source(asset["url"], asset["sha256"]),
    }
    modules["mani_skill.utils.download_asset"].download = install_native
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(runner, "_download_cached_archive", download_archive)

    if fail:
        with pytest.raises(RuntimeError, match="fixture extraction failed"):
            runner.install_assets(task["id"])
        assert marker.is_file()
        assert (installed / ".sim-platform-incomplete").is_file()
        assert runner.task_availability(task, asset_root)[0] is False
    else:
        runner.install_assets(task["id"])
        assert not marker.exists()
        assert runner.task_availability(task, asset_root) == (True, None)
    assert downloads == [(asset["url"], archive, asset["sha256"])]
    expected_hf = tmp_path / "custom-xet" if custom_hf_cache else ROOT / ".cache/huggingface/maniskill/xet"
    assert os.environ["HF_XET_CACHE"] == str(expected_hf)
    assert not (asset_root / "downloads").exists()
    assert not (asset_root / "huggingface").exists()


def test_physx_library_install_keeps_download_archive_and_reuses_installed_library(monkeypatch, tmp_path):
    asset_root = tmp_path / "installed-assets"
    monkeypatch.setenv("MS_ASSET_DIR", str(asset_root))
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    physx = ModuleType("sapien.physx")
    physx.version = lambda: "storage-path-fixture"
    sapien = ModuleType("sapien")
    sapien.physx = physx
    monkeypatch.setitem(sys.modules, "sapien", sapien)
    monkeypatch.setitem(sys.modules, "sapien.physx", physx)

    archive = ROOT / ".cache/downloads/maniskill/physx/storage-path-fixture/linux-so.zip"
    payload = BytesIO()
    real_zipfile = zipfile.ZipFile
    with real_zipfile(payload, "w") as zipped:
        zipped.writestr("libPhysXGpu_64.so", b"fixture library; never loaded")
    downloaded = []

    def download_archive(url, destination):
        downloaded.append(Path(destination))
        assert Path(destination) == archive

    def cached_zip(path):
        assert Path(path) == archive
        return real_zipfile(BytesIO(payload.getvalue()))

    original_unlink = Path.unlink

    def preserve_archive(path, *args, **kwargs):
        assert path != archive, "Installed libraries must not discard the retained download archive"
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(runner, "_download_cached_archive", download_archive)
    monkeypatch.setattr(zipfile, "ZipFile", cached_zip)
    monkeypatch.setattr(Path, "unlink", preserve_archive)
    runner.install_gpu_libraries()
    library = asset_root / "physx/storage-path-fixture/libPhysXGpu_64.so"
    assert library.read_bytes() == b"fixture library; never loaded"
    runner.install_gpu_libraries()
    assert downloaded == [archive]
