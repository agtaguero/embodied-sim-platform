"""Validate offline build inputs without invoking a daemon or installing packages."""

from __future__ import annotations

import base64
from hashlib import sha256, sha512
import json
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

from scripts.dev import build_capability_image as build
from scripts.dev import prepare_worker_wheels as wheels


IMAGES = Path("config/kubernetes/images")
BASE = "registry.invalid/runtime@sha256:" + "b" * 64


def test_offline_wheels_require_compatible_staged_files_even_with_warm_cache(tmp_path):
    cache, output = tmp_path / "staged", tmp_path / "warm"
    cache.mkdir()
    output.mkdir()
    good = "sample-1.0-py3-none-any.whl"
    body = b"locked"
    (output / good).write_bytes(body)
    (cache / "sample-1.0-cp27-cp27m-win32.whl").write_bytes(body)
    lock = tmp_path / "lock.txt"
    lock.write_text("sample==1.0 --hash=sha256:" + sha256(body).hexdigest())

    def prepare():
        return wheels.prepare(lock, [cache], output, offline=True, opener=lambda url: pytest.fail("network"))

    with pytest.raises(ValueError, match="local wheel for sample"):
        prepare()
    (cache / good).write_bytes(b"corrupt")
    with pytest.raises(ValueError, match="local wheel for sample"):
        prepare()
    (cache / good).write_bytes(body)
    assert prepare()[0]["source"] == "cache"


def test_offline_debian_requires_staged_archive_even_with_warm_cache(tmp_path, monkeypatch):
    cache, materials = tmp_path / "warm", tmp_path / "materials"
    cache.mkdir()
    materials.mkdir()
    data = b"example"
    pin = sha256(data).hexdigest()
    row = {"sha256": pin, "size": len(data), "name": "example", "url": "https://deb.debian.org/pool/example.deb"}
    (materials / "system.json").write_text(json.dumps({
        "distribution": "debian", "codename": "bookworm", "architecture": "amd64", "packages": [row]
    }))
    with pytest.raises(ValueError, match="example.deb"):
        build.debian_packages(materials, cache, offline=True)

    installer = runpy.run_path(str(build.ROOT / IMAGES / "install_native.py"))["system_packages"]
    (cache / (pin + ".deb")).write_bytes(data)
    release = tmp_path / "release"
    release.write_text("ID=debian\nVERSION_CODENAME=bookworm\n")
    paths = {"/etc/os-release": release, "/var/cache/sim-packages": cache,
             "/opt/native-build/system.json": materials / "system.json", "/opt/locked-debs": materials / "debs"}
    monkeypatch.setitem(installer.__globals__, "Path", paths.__getitem__)
    monkeypatch.setenv("SIM_BUILD_OFFLINE", "1")
    monkeypatch.setattr(subprocess, "check_output", lambda *args, **kwargs: "amd64")
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("package manager"))
    with pytest.raises(ValueError, match="missing a locked system package"):
        installer()


def test_offline_web_requires_target_tarballs_only(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    digest = sha512(b"linux")
    pin = digest.hexdigest()
    pkg = {"resolved": "https://registry.npmjs.org/test/-/test.tgz", "optional": True, "os": ["linux"],
           "cpu": ["x64"], "integrity": "sha512-" + base64.b64encode(digest.digest()).decode()}

    def stage(name, row):
        folder = tmp_path / name
        lock = folder / "apps/web/package-lock.json"
        lock.parent.mkdir(parents=True)
        lock.write_text(json.dumps({"packages": {"": {}, "node_modules/test": row}}))
        return build.web_packages(folder, cache, offline=True)

    assert stage("other-cpu", {**pkg, "cpu": ["arm64"]}) == []
    assert stage("other-os", {**pkg, "os": ["!linux"]}) == []
    with pytest.raises(ValueError, match="npm tarball"):
        stage("missing", pkg)
    with pytest.raises(ValueError, match="pinned npm source"):
        stage("unpinned", {"version": "2"})
    raw = cache / "_cacache/content-v2/sha512" / pin[:2] / pin[2:4] / pin[4:]
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"linux")
    assert stage("complete", pkg) == [pin]


def test_offline_web_installer_never_retries_the_registry(tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required to run the Web build helper")
    script = build.ROOT / IMAGES / "install_web_packages.cjs"
    probe = """
        const child = require('node:child_process')
        const calls = []
        child.spawnSync = (command, args) => {
            calls.push([command, ...args])
            return {status: 1, stdout: '', stderr: 'ENOTFOUND'}
        }
        process.env.SIM_BUILD_OFFLINE = '1'
        process.env.NPM_MIRROR = 'https://mirror.invalid'
        const path = process.argv[1]
        process.argv = ['node', path, 'cache', 'seed']
        process.on('exit', () => console.log(JSON.stringify(calls)))
        require('node:module').runMain()
    """
    result = subprocess.run([node, "-e", probe, str(script)], cwd=tmp_path, text=True, capture_output=True)
    assert result.returncode != 0 and "npm ci failed" in result.stderr
    (call,) = json.loads(result.stdout)
    assert call[:3] == ["npm", "ci", "--offline"] and "https://mirror.invalid" not in call


@pytest.mark.parametrize("action", ["check", "missing", "build", "other-builder", "wrong-arch"])
def test_offline_build_boundary(tmp_path, monkeypatch, action):
    receipt, cache = tmp_path / "receipt.json", tmp_path / "wheels"
    cache.mkdir()
    raw = b"example"
    if action != "missing":
        (cache / "sample-1.0-py3-none-any.whl").write_bytes(raw)
    calls = []

    def archive(root, commit, paths, target):
        locks = target / "config/requirements"
        locks.mkdir(parents=True)
        (locks / "local.lock.txt").write_text("sample==1.0 --hash=sha256:" + sha256(raw).hexdigest())
        (locks / "platform-roles.json").write_text(json.dumps({
            "runtime": ["sample"], "resource": ["extra"], "development": ["tools"]
        }))
        with (locks / "local.lock.txt").open("a") as stream:
            stream.write("\nextra==1 --hash=sha256:" + "1" * 64 + "\ntools==1 --hash=sha256:" + "2" * 64)
        (target / IMAGES).mkdir(parents=True)
        shutil.copyfile(root / IMAGES / "Dockerfile.platform", target / IMAGES / "Dockerfile.platform")

    def inspect(command, **kwargs):
        calls.append(command)
        if command[:3] == ["docker", "buildx", "inspect"]:
            assert len(command) == 3
            driver = "docker-container" if action == "other-builder" else "docker"
            return f"Name:          trial\nDriver:        {driver}\nNodes:\nName:          trial0\n"
        assert command[:3] == ["docker", "image", "inspect"]
        if command[-1] == BASE:
            return "linux/arm64" if action == "wrong-arch" else "linux/amd64"
        return "sha256:" + "1" * 64

    def fake_build(command, **kwargs):
        calls.append(command)
        assert command[:3] == ["docker", "buildx", "build"]
        assert {"--network=none", "--pull=false", "--platform=linux/amd64", "SIM_BUILD_OFFLINE=1"} <= set(command)
        assert (Path(command[-1]) / "platform-materials/runtime/sample-1.0-py3-none-any.whl").read_bytes() == raw
        Path(command[command.index("--metadata-file") + 1]).write_text(json.dumps({
            "containerimage.digest": "sha256:" + "2" * 64
        }))

    monkeypatch.setattr(build, "archive", archive)
    monkeypatch.setattr(build, "git", lambda root, *args: "a" * 40 if "rev-parse" in args else "2026-12-10")
    monkeypatch.setattr(subprocess, "check_output", inspect)
    monkeypatch.setattr(subprocess, "run", fake_build)
    flag = "--check-materials" if action == "check" else "--offline"
    monkeypatch.setattr(sys, "argv", ["builder", "cpu-data", flag, "--python-image", BASE,
                                     "--wheelhouse", str(cache), "--receipt", str(receipt)])
    failures = {"missing": "wheel for sample", "other-builder": "Docker driver", "wrong-arch": "linux/amd64"}
    if action in failures:
        with pytest.raises(ValueError, match=failures[action]):
            build.main()
        assert not receipt.exists()
        assert not any(cmd[1:3] == ["buildx", "build"] for cmd in calls)
        if action == "missing":
            assert not calls
        return
    build.main()
    row = json.loads(receipt.read_bytes())
    assert row["role"] == "worker-data" and row["target"] == "cpu-data"
    assert row["platform_lock_sha256"].keys() == {"runtime"}
    assert "build_mirrors" not in row
    if action == "check":
        assert not calls and row["schema"] == "sim-platform-staged-materials.v1"
        assert not row["base_images_checked"] and "manifest_digest" not in row
    else:
        assert calls[1][-1] == BASE and row["schema"] == "sim-platform-image-receipt.v1"
