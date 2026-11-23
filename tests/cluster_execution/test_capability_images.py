"""Verify registered image inputs without a network or a running Docker daemon."""

from hashlib import sha256
import json
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace

import pytest

from local_platform.cluster_pod.catalog_worker import image_runtimes

ROOT = Path(__file__).resolve().parents[2]
build = runpy.run_path(str(ROOT / "scripts/dev/build_capability_image.py"))


def test_native_checkout_keeps_commit_and_only_requested_blob_contents(tmp_path):
    upstream = tmp_path / "upstream"
    upstream.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(upstream), *args], text=True).strip()

    git("init", "--quiet", "--template=")
    (upstream / "sim.py").write_text("ENGINE = 'fixture'\n")
    (upstream / "withheld.bin").write_bytes(b"unselected fixture")
    git("add", "sim.py", "withheld.bin")
    git(
        "-c",
        "user.name=Test",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "-m",
        "test: native source",
    )
    commit = git("rev-parse", "HEAD")
    packed = tmp_path / "image-source"
    build["sparse_source"](upstream, commit, ["sim.py"], packed)
    assert (packed / "sim.py").read_bytes() == (upstream / "sim.py").read_bytes()
    assert build["git"](packed, "rev-parse", "HEAD") == commit
    assert not build["git"](packed, "status", "--porcelain", "--untracked-files=no")
    assert not build["git"](packed, "remote") and not (packed / "withheld.bin").exists()
    assert (
        subprocess.run(["git", "-C", str(packed), "cat-file", "-e", git("rev-parse", "HEAD:withheld.bin")]).returncode
        != 0
    )
    with pytest.raises(ValueError, match="ordinary native code"):
        build["sparse_source"](upstream, commit, ["withheld.bin"], tmp_path / "wrong")


def test_registered_capture_build_checks_wheel_and_os_locks(tmp_path):
    descriptor = ROOT / "config/runtime-specs/capture-mujoco/image-build.json"
    image, inventory = build["native_materials"](descriptor, tmp_path)
    assert "@sha256:" in image and inventory["catalog_bindings"] == {"generation-mujoco": "capture-mujoco"}
    system = tmp_path / "native-materials/system.json"
    assert sha256(system.read_bytes()).hexdigest() == inventory["system_sha256"]
    assert {"libegl1", "libgl1-mesa-dri"} <= {p["name"] for p in json.loads(system.read_bytes())["packages"]}
    wheel_lock = tmp_path / "native-materials/locks/capture-mujoco.txt"
    assert sha256(wheel_lock.read_bytes()).hexdigest() == inventory["runtimes"][0]["lock_sha256"]


def test_image_catalog_uses_only_the_built_interpreter(tmp_path):
    ctx = SimpleNamespace(runtime_root=tmp_path)
    assert image_runtimes(ctx) == {}
    interpreter = tmp_path / ".runtimes/envs/sim/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_text("#!/bin/sh\n")
    interpreter.chmod(0o700)
    bindings = tmp_path / "config/kubernetes/runtime-bindings.json"
    bindings.parent.mkdir(parents=True)
    doc = {"runtimes": {"generation-mujoco": {"python": str(interpreter)}}}
    bindings.write_text(json.dumps(doc))
    assert image_runtimes(ctx) == doc
    bindings.write_text(json.dumps({"runtimes": {"generation-mujoco": {"python": "/outside/python"}}}))
    with pytest.raises(ValueError, match="immutable runtime image"):
        image_runtimes(ctx)
