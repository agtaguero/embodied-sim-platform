"""Exercise sealed LeRobot products with inert payloads and a fake container transport."""

import base64
from contextlib import nullcontext
from hashlib import sha256
from io import BytesIO
import json
from zipfile import ZipFile, ZipInfo

import pytest

from scripts.dev import build_openpi_lerobot as worker


PROJECT = {"requires-python": ">=3.10", "dependencies": ["dep[cli]>=2", "other; sys_platform == 'win32'"]}
CHECKOUT = {"lerobot/__init__.py": b"raise AssertionError('never import')", "lerobot/templates/a.html": b"code",
            "LICENSE": b"license"}
SCRIPT = b"raise AssertionError('never run')"
PLAN = {"image": {"config": "sha256:" + "a" * 64, "diff_ids": ["sha256:" + "e" * 64]},
        "scripts": {worker.WORKER: sha256(SCRIPT).hexdigest()}, "python": "3.11.16",
        "backend": {"version": "2.1.3", "sha256": "c" * 64}, "source": {"content_sha256": "d" * 64}}


def wheel(fault=None):
    folder = "lerobot-0.1.0.dist-info/"
    record = folder + "RECORD"
    payload = dict(CHECKOUT)
    payload[folder + "LICENSE"] = payload.pop("LICENSE")
    payload[folder + "WHEEL"] = (b"Wheel-Version: 1.0\nGenerator: poetry-core 2.1.3\n"
                                  b"Root-Is-Purelib: true\nTag: py3-none-any\n")
    payload[folder + "METADATA"] = (
        b"Metadata-Version: 2.1\nName: lerobot\nVersion: 0.1.0\nRequires-Python: >=3.10\n"
        b"Requires-Dist: dep[cli] (>=2)\nRequires-Dist: docs @ git+https://invalid.invalid/a ; extra == 'docs'\n")
    if fault == "source":
        payload["lerobot/templates/a.html"] += b"changed"
    elif fault == "extra":
        payload["payload.pth"] = b"import unwanted"
    elif fault == "deps":
        payload[folder + "METADATA"] = payload[folder + "METADATA"].replace(b"[cli]", b"")
    elif fault == "url":
        payload[folder + "METADATA"] += b"Requires-Dist: pkg @ https://invalid.invalid/a\n"
    elif fault == "generator":
        payload[folder + "WHEEL"] = payload[folder + "WHEEL"].replace(b"2.1.3", b"2.1.4")
    data, rows = BytesIO(), []
    with ZipFile(data, "w") as archive:
        for name, content in payload.items():
            digest = base64.urlsafe_b64encode(sha256(content).digest()).decode().rstrip("=")
            rows.append(f"{name},sha256={digest},{len(content)}")
            archive.writestr(ZipInfo(name), content)
        if fault == "record":
            rows.pop()
        archive.writestr(ZipInfo(record), "\n".join(rows + [record + ",,"]))
    return data.getvalue()


def checkout(root):
    for name, data in CHECKOUT.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


@pytest.mark.parametrize("fault", ["source", "extra", "deps", "url", "generator", "record"])
def test_rejects_even_self_consistent_product_drift(tmp_path, fault):
    checkout(tmp_path)
    path = tmp_path / worker.WHEEL
    path.write_bytes(wheel(fault))
    with pytest.raises(ValueError):
        worker.validate(path, tmp_path, PROJECT, PLAN)


def test_native_spec_requires_committed_system_packages():
    actual = worker.native_spec(lambda p: (worker.build.ROOT / p).read_bytes())
    assert actual["runtime_python_image"].startswith("docker.io/library/python@sha256:")
    with pytest.raises(ValueError):
        worker.native_spec(lambda p: b"{}" if p == worker.shared.SYSTEM else (worker.build.ROOT / p).read_bytes())


def test_worker_binding_and_cleanup_on_timeout(tmp_path, monkeypatch):
    commands = []
    container = "a" * 64

    def fake(args, **opts):
        commands.append(args)
        return container

    def fail(cid):
        assert cid == container
        raise TimeoutError()

    monkeypatch.setattr(worker.subprocess, "check_output", fake)
    monkeypatch.setattr(worker, "capture", fail)
    with pytest.raises(ValueError):
        worker.run(tmp_path, PLAN, SCRIPT + b"changed")
    with pytest.raises(TimeoutError):
        worker.run(tmp_path, PLAN, SCRIPT)
    create, cleanup = commands
    assert cleanup == ["docker", "container", "rm", "--force", container]
    assert {"--network=none", "--read-only", "--pull=never", "--cap-drop=ALL", "--user=1000:1000", "--cpus=1",
            "--memory=1g", "--pids-limit=128", "--security-opt=no-new-privileges", PLAN["image"]["config"],
            f"type=bind,src={tmp_path},dst=/input,readonly"} <= set(create)
    assert create.count("--mount") == 1


@pytest.fixture
def build(tmp_path, monkeypatch):
    def prepare(store, read, base, limit, directory, reserve):
        checkout(directory / "project")
        return PROJECT, PLAN

    store = type("Catalog", (), {"scratch": tmp_path, "checksum": "a" * 64})()
    revision = "1" * 40
    target = tmp_path / "output"
    calls = []

    def run(*, build=True, repeat=None, second="b", bad_image=False):
        def fake_run(*args):
            calls.append(args)
            if len(calls) == 1:
                return "a" * 64, wheel()
            return second * 64, repeat if repeat is not None else wheel()

        monkeypatch.setattr(worker, "prepare", prepare)
        monkeypatch.setattr(worker.os, "getuid", lambda: 1000)
        monkeypatch.setattr(worker.build, "git", lambda root, cmd, opt: "" if cmd == "status" else revision)
        monkeypatch.setattr(worker.docker, "engine_lock", nullcontext)
        monkeypatch.setattr(worker.docker, "require_local_engine", lambda: None)
        layers = [] if bad_image else PLAN["image"]["diff_ids"]
        monkeypatch.setattr(worker.docker, "inspect_local", lambda tag: (tag, "linux/amd64", layers))
        monkeypatch.setattr(worker, "run", fake_run)
        return worker.execute(store, lambda _: SCRIPT, revision, ("receipt", "a" * 64), 100, target, 0,
                              compile_wheel=build)

    return run, target, calls


def test_preview_never_invokes_worker_or_persists_products(build):
    run, target, calls = build
    assert not run(build=False)["built"] and not target.exists() and not calls


def test_writes_only_byte_identical_validated_product_and_review(build):
    run, target, calls = build
    result = run()
    assert result["built"] and not result["qualified"] and not result["release_eligible"]
    assert len(calls) == 2 and (target / worker.WHEEL).read_bytes() == wheel()
    report = json.loads((target / "review.json").read_bytes())
    assert report["product"]["sha256"] == sha256(wheel()).hexdigest()
    assert result["review_sha256"] == sha256((target / "review.json").read_bytes()).hexdigest()
    assert worker.build.locked_wheel_requirements((target / "proposed.lock").read_bytes()) == [
        "lerobot==0.1.0 --hash=sha256:" + report["product"]["sha256"]]
    with pytest.raises(ValueError):
        run()
    assert len(calls) == 2


@pytest.mark.parametrize("options", [{"repeat": b"other"}, {"second": "a"}, {"bad_image": True}])
def test_rejects_mismatched_builds_or_unverified_engine_layers(build, options):
    run, target, calls = build
    with pytest.raises(ValueError):
        run(**options)
    assert not target.exists()
    if options.get("bad_image"):
        assert not calls
