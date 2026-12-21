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
from scripts.dev import local_build_inventory, offline_docker
from scripts.dev import prepare_worker_wheels as wheels
from scripts.dev import wheel_inputs


IMAGES = Path("config/kubernetes/images")
BASE = "registry.invalid/runtime@sha256:" + "b" * 64


def test_native_source_install_survives_application_edits_but_final_checks_see_them():
    body = (build.ROOT / IMAGES / "Dockerfile.native").read_text()
    setup = body.split(" AS native-dependencies\n", 1)[1].split("\nFROM ", 1)[0]
    assert setup.rstrip().endswith("install_native.py --install-sources")
    application = body.split("FROM native-dependencies AS native-runtime\n", 1)[1].split("\nFROM ", 1)[0]
    assert "native-materials/sources /app/.runtimes/sources" in setup
    copied, checks = application.split("USER 1000:1000\n")
    for directory in ("config", "scripts", "contracts", "docs/validation", "local_platform"):
        instruction = f"COPY {directory} /app/{directory}"
        assert instruction not in setup and instruction in copied
    assert "import local_platform.cluster_pod.handlers" in checks
    assert "install_native.py --verify-sources" in checks


def test_robotwin_compiles_before_app_changes_but_verifies_the_final_image():
    body = (build.ROOT / IMAGES / "Dockerfile.native").read_text()
    compiler = body.split("FROM native-dependencies AS robotwin-curobo-build\n", 1)[1].split("\nFROM ", 1)[0]
    assert "USER 1000:1000" in compiler and "RUN --network=none" in compiler
    assert "native_robotwin.py --build" in compiler
    assert "native-materials/robotwin-tools/" in compiler and "native-materials/robotwin-build.json" in compiler
    spec = "config/runtime-specs/robotwin/"
    assert set(path for line in compiler.splitlines() if line.startswith("COPY ")
               for path in line.split()[1:-1] if not path.startswith(("--", "native-materials/"))) == {
        "config/kubernetes/images/native_robotwin.py", spec + "source.json",
        spec + "image-inputs/evaluation.json", spec + "image-inputs/source.json",
    }
    worker = body.split("FROM native-runtime AS robotwin-bench\n", 1)[1].split("\nFROM ", 1)[0]
    assert worker.count("--from=robotwin-curobo-build") == 2
    assert worker.rindex("--from=robotwin-curobo-build") < worker.index("native_robotwin.py --verify")
    assert "/opt/robotwin-tools" not in worker


@pytest.mark.parametrize("dockerfile", ["Dockerfile.native", "Dockerfile.platform"])
def test_dependency_layer_runs_with_only_wheel_tools_and_ignores_host_builder_code(tmp_path, dockerfile):
    body = (build.ROOT / IMAGES / dockerfile).read_text()
    tools = [line.split()[1:-1] for line in body.splitlines() if line.endswith(" /opt/build-tools/scripts/dev/")]
    assert len(tools) == (2 if dockerfile == "Dockerfile.platform" else 1)
    for sources in tools:
        assert set(sources) == {"scripts/dev/prepare_worker_wheels.py", "scripts/dev/wheel_inputs.py"}
    for name in tools[0]:
        dest = tmp_path / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(build.ROOT / name, dest)
    local = tmp_path / "materials"
    local.mkdir()
    sample = local / "fixture-1.0-py3-none-any.whl"
    sample.write_bytes(b"test wheel bytes")
    lock = tmp_path / "requirements.txt"
    lock.write_text("fixture==1.0 --hash=sha256:" + sha256(sample.read_bytes()).hexdigest())
    output = tmp_path / "result"
    command = [sys.executable, "-I", "-B", "scripts/dev/prepare_worker_wheels.py",
               "--lock", str(lock), "--cache", str(local), "--output", str(output), "--offline"]
    subprocess.run(command, cwd=tmp_path, capture_output=True, check=True)
    assert (output / sample.name).read_bytes() == sample.read_bytes()
    sample.write_bytes(b"wrong input")
    assert subprocess.run(command, cwd=tmp_path, capture_output=True).returncode != 0


def test_offline_export_requires_both_interpreters_even_when_locks_share_hashes(tmp_path):
    cache = tmp_path / "wheels"
    cache.mkdir()
    hashes = []
    for abi in ("cp310", "cp311"):
        body = abi.encode()
        hashes.append("--hash=sha256:" + sha256(body).hexdigest())
    lines = ["demo==1.0 " + " ".join(hashes)]

    def stage(target):
        output = tmp_path / target
        output.mkdir(exist_ok=True)
        return build.stage_wheels(cache, lines, output, linux_python=target)

    for abi, platform in [("cp310", "manylinux_2_28_x86_64"), ("cp311", "manylinux_2_28_aarch64")]:
        (cache / f"demo-1.0-{abi}-{abi}-{platform}.whl").write_bytes(abi.encode())
    assert len(stage("3.10")) == 1
    with pytest.raises(ValueError, match="CPython 3.11"):
        stage("3.11")
    good = "demo-1.0-cp311-cp311-manylinux_2_28_x86_64.whl"
    (cache / good).write_bytes(b"cp311")
    assert list(stage("3.11")) == [good]
    assert build.linux_wheel_candidate("demo-1-cp38-abi3-manylinux2014_x86_64.whl", "3.10")
    assert not build.linux_wheel_candidate("demo-1-cp312-abi3-manylinux2014_x86_64.whl", "3.10")
    assert build.linux_wheel_candidate("demo-1-py2.py3-none-any.whl", "3.11")


def test_native_inventory_records_the_selected_runtime_wheels(tmp_path):
    descriptor = tmp_path / "config/runtime-specs/example/image-build.json"
    descriptor.parent.mkdir(parents=True)
    wheelhouse = tmp_path / "wheels"
    wheelhouse.mkdir()
    name = "sample-1.0-cp312-cp312-linux_x86_64.whl"
    (wheelhouse / name).write_bytes(b"cp312")
    digest = sha256(b"cp312").hexdigest()
    lock = descriptor.parent / "requirements.txt"
    lock.write_text("sample==1.0 --hash=sha256:" + digest)
    descriptor.write_text(json.dumps({
        "schema": "sim-platform-runtime-build.v1", "base_image": BASE, "sources": [],
        "runtimes": [{"name": "example", "version": "3.12", "python": "/python",
                      "imports": ["sample"], "lock": lock.name, "lock_sha256": sha256(lock.read_bytes()).hexdigest()}],
    }))
    _, inventory = build.native_materials(descriptor, tmp_path, wheelhouse=wheelhouse, offline=True)
    assert inventory["runtimes"][0]["staged_wheels"] == {name: digest}
    assert json.loads((tmp_path / "native-materials/inventory.json").read_bytes()) == inventory


@pytest.mark.parametrize("target_runtime", [False, True])
def test_staging_reads_one_pinned_release_once_and_never_publishes_bad_bytes(tmp_path, monkeypatch, target_runtime):
    cache, output = tmp_path / "wheels", tmp_path / "output"
    cache.mkdir()
    output.mkdir()
    release = cache / "sample-1.0-py3-none-any.whl"
    payload = b"one pass" * 262144
    release.write_bytes(payload)
    target = output / release.name
    unrelated = cache / "other-1.0-py3-none-any.whl"
    unrelated.write_bytes(b"unrelated")
    line = "sample==1.0 --hash=sha256:" + sha256(payload).hexdigest()
    lock = tmp_path / "lock.txt"
    lock.write_text(line)
    digest = wheel_inputs.copy_digest
    reads = []

    def count(reader, destination=None):
        reads.append(Path(reader.name))
        return digest(reader, destination)

    def stage():
        if target_runtime:
            return wheels.prepare(lock, [cache], output, offline=True)
        return build.stage_wheels(cache, [line], output, linux_python="3.10")

    monkeypatch.setattr(wheel_inputs, "copy_digest", count)
    stage()
    assert reads == [release] and target.read_bytes() == payload
    assert release.stat().st_ino != target.stat().st_ino
    target.write_bytes(b"cache mismatch")
    with pytest.raises(ValueError, match="different bytes"):
        stage()
    assert target.read_bytes() == b"cache mismatch"
    target.unlink()
    release.write_bytes(b"damaged")
    with pytest.raises(ValueError, match="Missing"):
        stage()
    assert not list(output.iterdir())
    release.write_bytes(payload)
    target.symlink_to(unrelated)
    with pytest.raises(ValueError, match="ordinary"):
        stage()
    assert unrelated.read_bytes() == b"unrelated"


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


@pytest.mark.parametrize("mode", ["normal", "reader", "corrupt", "no-input", "multiple", "pip-failure", "online"])
def test_direct_install_keeps_the_read_only_wheels_and_target_hash_checks(tmp_path, monkeypatch, mode):
    staged, cache, lock = tmp_path / "staged", tmp_path / "warm", tmp_path / "lock.txt"
    staged.mkdir()
    filename = "sample-1.0-py3-none-any.whl"
    pin = sha256(b"verified").hexdigest()
    lock.write_text("sample==1.0 --hash=sha256:" + pin)
    wheel = staged / filename
    wheel.write_bytes(b"corrupt" if mode == "corrupt" else b"verified")
    before = wheel.stat()
    calls = []

    def invoke(cmd, *, check):
        assert check
        calls.append(cmd)
        if mode == "pip-failure":
            raise subprocess.CalledProcessError(1, cmd)

    flags = ["--install"] + (["--no-deps"] if mode == "reader" else [])
    if mode != "no-input":
        flags.extend(["--cache", str(staged)])
    if mode == "multiple":
        flags.extend(["--cache", str(tmp_path)])
    monkeypatch.setenv("SIM_BUILD_OFFLINE", "0" if mode == "online" else "1")
    monkeypatch.setattr(subprocess, "run", invoke)
    monkeypatch.setattr(sys, "argv", ["prepare", "--lock", str(lock), "--output", str(cache), *flags])
    if mode in {"multiple", "no-input", "corrupt"}:
        with pytest.raises(ValueError if mode == "corrupt" else SystemExit):
            wheels.main()
        assert not calls and not cache.exists()
        return
    if mode == "pip-failure":
        with pytest.raises(subprocess.CalledProcessError):
            wheels.main()
    else:
        wheels.main()
    command, = calls
    assert command[:4] == [sys.executable, "-m", "pip", "install"]
    assert {"--no-index", "--no-cache-dir", "--only-binary=:all:", "--require-hashes"} <= set(command)
    assert ("--no-deps" in command) == (mode == "reader")
    assert command[-2:] == ["-r", str(lock)]
    assert command[command.index("--find-links") + 1] == str(cache if mode == "online" else staged)
    assert cache.exists() == (mode == "online") and wheel.stat().st_mtime_ns == before.st_mtime_ns
    assert list(staged.iterdir()) == [wheel]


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
    seed = tmp_path / "seed/example"
    old = tmp_path / "cache/_cacache/content-v2/example"
    for path, content in ((seed, b"verified"), (old, b"corrupt")):
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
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
    assert old.read_bytes() == seed.read_bytes()
    assert call[:3] == ["npm", "ci", "--offline"] and "https://mirror.invalid" not in call


@pytest.mark.parametrize("action", ["check", "missing", "build", "cache", "other-builder", "wrong-arch"])
def test_offline_build_boundary(tmp_path, monkeypatch, action, isolated_engine_lock):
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
    def git(root, *args):
        if "rev-parse" in args:
            return "a" * 40
        return "123456789" if "--format=%ct" in args else "2026-12-10"

    tags = {}
    monkeypatch.setattr(build, "git", git)
    monkeypatch.setattr(offline_docker, "inspect_local", tags.get)
    monkeypatch.setattr(subprocess, "check_output", inspect)
    monkeypatch.setattr(subprocess, "run", fake_build)
    flag = "--check-materials" if action == "check" else "--offline"
    if action == "cache":
        for mode in ("cold", "warm"):
            path = tmp_path / (mode + ".json")
            flags = ["--cold"] if mode == "cold" else []
            args = ["cpu-data", "--offline", "--python-image", BASE, "--wheelhouse", str(cache),
                    "--cache-check", "bench", *flags, "--receipt"]
            with offline_docker.engine_lock(), pytest.raises(BlockingIOError):
                build.main([*args, str(path)])
            assert not path.exists()
            build.main([*args, str(path)])
            row = json.loads(path.read_bytes())
            tag = row["local_tag"]
            assert tag.startswith("sim-platform-build/worker-data:check-bench-" + mode + "-")
            assert local_build_inventory.TAG.fullmatch(tag.split(":")[1])
            tags[tag] = (row["local_id"], "linux/amd64", [])
            assert row["build_check"]["layers_disabled"] is (mode == "cold")
            attempt = tmp_path / ("again-" + mode)
            with pytest.raises(ValueError, match="already exists"):
                build.main([*args, str(attempt)])
            assert not attempt.exists()
        assert len(tags) == len([c for c in calls if c[1:3] == ["buildx", "build"]]) == 2
        return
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
        assert not row["base_images_checked"] and not row["target_interpreter_checked"]
        assert "manifest_digest" not in row
    else:
        assert calls[1][-1] == BASE and row["schema"] == "sim-platform-image-receipt.v1"
