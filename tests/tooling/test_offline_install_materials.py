import hashlib
import importlib.metadata
import json
from dataclasses import dataclass
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tarfile
from urllib.parse import unquote, urlsplit
import zipfile

import pytest

from scripts.setup import cuda_build, maniskill_archives


def test_groot_wheels_survive_repeat_without_downloader_or_lock_edits(tmp_path, monkeypatch):
    if sys.version_info < (3, 11):
        import tomli
        monkeypatch.setitem(sys.modules, "tomllib", tomli)
    root = Path(__file__).resolve().parents[2]
    spec = tmp_path / "config/runtime-specs/policy-groot17"
    source = tmp_path / ".runtimes/sources/groot17-source"
    spec.mkdir(parents=True)
    source.mkdir(parents=True)
    wheels, packages = [], []
    for name in ("torch", "torchvision", "flash-attn"):
        path = tmp_path / (name + ".whl")
        body = name.encode()
        path.write_bytes(body)
        checksum = hashlib.sha256(body).hexdigest()
        wheels.append(dict(package=name, version="1.0", url=path.as_uri(), sha256=checksum, size_bytes=len(body)))
        packages.append(f'[[package]]\nname="{name}"\nversion="1.0"\nwheels=[{{url="{path.as_uri()}",hash="sha256:{checksum}"}}]\n')
    lock = spec / "pinned-wheels.json"
    original = json.dumps(wheels).encode()
    lock.write_bytes(original)
    (source / "uv.lock").write_text("".join(packages))
    subprocess.run(["git", "init", "-q", source], check=True)
    subprocess.run(["git", "-C", source, "add", "uv.lock"], check=True)
    subprocess.run(["git", "-C", source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "upstream lock"], check=True)
    revision = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    (spec / "source.json").write_text(json.dumps({"source_revision": revision}))
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    monkeypatch.setattr(importlib.metadata, "version", lambda _name: "1.0")
    script = root / "config/runtime-specs/policy-groot17/prepare_environment.py"
    monkeypatch.setattr(sys, "argv", [str(script), "--project-dir", str(tmp_path), "--uv", "/bin/true"])
    runpy.run_path(str(script), run_name="__main__")
    for entry in wheels:
        local = Path(urlsplit(entry["url"]).path)
        assert (tmp_path / ".cache/wheels/groot17" / local.name).read_bytes() == local.read_bytes()
        local.unlink()
    runpy.run_path(str(script), run_name="__main__")
    assert lock.read_bytes() == original
    wheels[0]["sha256"] = "0" * 64
    lock.write_text(json.dumps(wheels))
    with pytest.raises(ValueError, match="differs from the official source lock"):
        runpy.run_path(str(script), run_name="__main__")


@dataclass
class Source:
    url: str
    checksum: str
    output_dir: Path
    target_path: str


def test_cuda_compiler_install_is_atomic_and_reusable(tmp_path, monkeypatch):
    import os
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(shutil, "which", lambda name: None)
    access = os.access
    monkeypatch.setattr(os, "access", lambda path, mode: str(path) != "/usr/local/cuda/bin/nvcc" and access(path, mode))
    release = tmp_path / "release"
    (release / "bin").mkdir(parents=True)
    binary = release / "bin/nvcc"
    binary.write_text("#!/bin/sh\nexit 0\n")
    binary.chmod(0o755)
    (release / "lib").mkdir()
    archive = tmp_path / "release.tar.xz"
    with tarfile.open(archive, "w:xz") as packed:
        packed.add(release, arcname="toolkit-archive")
    calls = []
    def download(url, dest, checksum):
        calls.append(url)
        if len(calls) == 2:
            raise OSError("interrupted download")
        return archive
    monkeypatch.setattr(cuda_build, "download", download)
    with pytest.raises(OSError, match="interrupted"):
        cuda_build.compiler(tmp_path)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(cuda_build.compiler, [tmp_path, tmp_path]))
    assert results[0] == results[1] and (results[0] / "lib64").is_dir()
    assert len(calls) == 5
    assert cuda_build.compiler(tmp_path, results[0]) == results[0]
    with pytest.raises(ValueError, match="Missing nvcc"):
        cuda_build.compiler(tmp_path, tmp_path / "missing-toolkit")


def test_maniskill_preserves_original_and_publishes_only_verified_assets(tmp_path):
    root = tmp_path / "assets"
    original = tmp_path / "original file.zip"
    with zipfile.ZipFile(original, "w") as archive:
        archive.writestr("kit/piece", "official")
    data = original.read_bytes()
    checksum = hashlib.sha256(data).hexdigest()
    source = Source("https://example.invalid/original%20file.zip", checksum, root, "kit")
    item = dict(id="kit", path="data/tasks/kit", url=source.url, sha256=checksum)
    target = root / item["path"]
    target.mkdir(parents=True)
    (target / "previous").touch()
    marker = target.with_name(target.name + ".sim-platform-incomplete")
    marker.touch()
    calls = []

    def native_unpack(local, *, verbose):
        calls.append(local)
        path = Path(unquote(urlsplit(local.url).path))
        if hashlib.sha256(path.read_bytes()).hexdigest() != local.checksum:
            raise OSError("SHA-256 mismatch")
        with zipfile.ZipFile(path) as archive:
            archive.extractall(local.output_dir)
        path.unlink()  # also performed by the pinned SDK for a file URL

    original.write_bytes(b"wrong")
    with pytest.raises(OSError, match="SHA-256"):
        maniskill_archives.install_original(item, source, tmp_path, root, native_unpack)
    assert marker.exists() and (target / "previous").exists()
    original.write_bytes(data)
    for _ in range(2):
        maniskill_archives.install_original(item, source, tmp_path, root, native_unpack)
    assert (target / "piece").read_text() == "official" and not marker.exists()
    assert original.read_bytes() == data and len(calls) == 2
