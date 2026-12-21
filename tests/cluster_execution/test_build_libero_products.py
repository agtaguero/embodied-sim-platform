"""Exercise only synthetic double-build outputs. Never start Docker or an upstream setup.py."""

import base64
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from scripts.dev import build_libero_products as driver, libero_wheel_worker as worker
from .test_libero_products import EPOCH, SHARED, VERSIONS, lib, sample, source


def sample_inspection():
    profiles = {name: sample(name)[1] for name in lib.TAGS}
    rows = {name: dict(wheel=profile["wheel"]) for name, profile in profiles.items()}
    return dict(inputs=dict(payloads_checked=True, missing=[], wheels={"numpy==1.26.0": {"sha256": "8" * 64}},
                            packages=4, source_revision="a" * 40, lock_sha256="9" * 64, catalog_sha256="b" * 64),
                profiles=profiles, settings=SHARED, versions=VERSIONS,
                image={"spec": json.loads(driver.libero_recipe.LOCK.read_bytes()), "sources": []},
                plan=dict(config={"sources": rows}, image={"config": "sha256:" + "3" * 64}))


@pytest.fixture
def inspected():
    return sample_inspection()


def encoded(index=0):
    result = {}
    for name in lib.TAGS:
        stem, _, files = sample(name, str(index).encode())
        result[name] = base64.b64encode(lib._write(files, stem, EPOCH)).decode()
    return result


@pytest.mark.parametrize("case", ["ok", "missing", "timeout", "bytes", "exit", "cleanup"])
def test_one_container_per_run_is_always_removed(tmp_path, monkeypatch, inspected, case):
    actions = []
    container = "a" * 64

    def request(args, **kwargs):
        actions.append(args)
        if args[:2] == ["docker", "create"]:
            return container
        assert args == ["docker", "container", "rm", "--force", container]
        return "other" if case == "cleanup" else container

    def capture(identity):
        assert identity == container
        if case == "timeout":
            raise TimeoutError
        if case == "exit":
            raise SystemExit(143)
        data = encoded()
        if case == "missing":
            data.pop("egl-probe")
        if case == "bytes":
            data["egl-probe"] = ""
        return data

    monkeypatch.setattr(driver.subprocess, "check_output", request)
    monkeypatch.setattr(driver, "_capture", capture)
    target = tmp_path / "first"
    args = tmp_path, "c" * 64, inspected["plan"], "first", target
    if case == "ok":
        assert driver.run(*args) == container
        assert {f.name for f in target.iterdir()} == {p["wheel"] for p in inspected["profiles"].values()}
    else:
        with pytest.raises({"timeout": TimeoutError, "exit": SystemExit}.get(case, ValueError)):
            driver.run(*args)
    create, _ = actions
    assert {"--pull=never", "--network=none", "--cap-drop=ALL", "--user=1000:1000", "--read-only",
            "--security-opt=no-new-privileges", "--memory=3g", "--memory-swap=3g", "--cpus=2", "--pids-limit=128",
            f"type=bind,src={tmp_path},dst=/input,readonly"} <= set(create)
    assert create.count("--mount") == 1 and "--gpus" not in create
    assert create[-5:] == ["sha256:" + "3" * 64, "-ISB", "/input/worker.py", "first", "c" * 64]


def test_container_and_raw_hashes_bound_but_cmake_paths_do_not_enter_portable_lock(tmp_path, inspected):
    for index, name in enumerate(driver.RUNS):
        (tmp_path / name).mkdir()
        for pkg, data in encoded(index).items():
            path = tmp_path / name / inspected["profiles"][pkg]["wheel"]
            path.write_bytes(base64.b64decode(data))
    output = tmp_path / "draft"
    ids = {"first": "1" * 64, "repeat": "2" * 64}
    with pytest.raises(ValueError, match="independent"):
        driver.compare(tmp_path, inspected, "a" * 40, dict(ids, repeat=ids["first"]), output, 0)
    report = driver.compare(tmp_path, inspected, "a" * 40, ids, output, 0)
    assert json.loads((output / "review.json").read_bytes()) == report
    assert report["containers"] == ids and not report["release_eligible"]
    assert not report["products"]["egl-probe"]["raw_identical"]
    lock = driver.product_lock(report)
    assert "containers" not in lock and "raw_sha256" not in json.dumps(lock)
    assert lock["wheel_lock_sha256"] == sha256((output / "proposed.lock").read_bytes()).hexdigest()
    for name, record in lock["wheels"].items():
        data = (output / inspected["profiles"][name]["wheel"]).read_bytes()
        assert record == dict(bytes=len(data), sha256=sha256(data).hexdigest())


@pytest.mark.parametrize("case", ["ok", "digest", "size", "escape"])
def test_worker_extracts_only_locked_regular_source_files(tmp_path, case):
    pin, data, _ = source("egl-probe", {"../outside": b"unsafe"} if case == "escape" else {})
    path = tmp_path / pin["filename"]
    path.write_bytes(data + b"x" if case == "digest" else data)
    target = tmp_path / "source"
    if case == "ok":
        worker.extract(pin, path, target, driver.LIMIT)
        assert (target / "setup.py").read_bytes().startswith(b"raise AssertionError")
    else:
        with pytest.raises(ValueError):
            worker.extract(pin, path, target, 1 if case == "size" else driver.LIMIT)
        assert not (tmp_path / "outside").exists()


def test_worker_has_no_unconfined_execution_path(monkeypatch):
    monkeypatch.setattr(worker.sys, "argv", ["worker", "first", "a" * 64])
    monkeypatch.setattr(worker.sys, "flags", SimpleNamespace(isolated=False))
    with pytest.raises(ValueError, match="unprivileged"):
        worker.main()


def test_dry_run_does_not_call_docker_or_execute_wheels(tmp_path, monkeypatch, inspected):
    monkeypatch.setattr(driver, "inspect", lambda *args: inspected)
    monkeypatch.setattr(driver, "stage", lambda *args: "1" * 64)
    monkeypatch.setattr(driver.docker, "engine_lock", lambda: pytest.fail("Unexpected Docker action"))
    monkeypatch.setattr(driver.shutil, "disk_usage", lambda _: SimpleNamespace(free=512 * 1024**2))
    args = None, None, "a" * 40, None, 100, None, tmp_path / "products"
    with pytest.raises(ValueError, match="space"):
        driver.execute(*args, 1, compile_wheels=False)
    assert driver.execute(*args, 0, compile_wheels=False) == {"plan": inspected["plan"], "built": False}
    assert not list(tmp_path.iterdir())


def test_tool_stage_rejects_unsafe_member_and_unpinned_archive(tmp_path, inspected, monkeypatch):
    monkeypatch.setattr(driver.libero_toolchain, "prepare", lambda *a, **kw: None)
    tool = tmp_path / "tool"
    stream = BytesIO()
    with ZipFile(stream, "w") as out:
        out.writestr("../outside", b"not executable")
    tool.write_bytes(stream.getvalue())
    inspected["compiler"] = {}
    inspected["plan"]["tools"] = {"cmake": {"sha256": sha256(tool.read_bytes()).hexdigest()}}
    args = SimpleNamespace(blob=lambda _: tool), Path.read_bytes, inspected, None, tmp_path, 0
    with pytest.raises(ValueError, match="tool entry"):
        driver.stage(*args)
    tool.write_bytes(b"changed")
    with pytest.raises(ValueError, match="build wheel"):
        driver.stage(*args)
    assert list(tmp_path.iterdir()) == [tool]
