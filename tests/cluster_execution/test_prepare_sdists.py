"""Offline source checks never execute package code or switch to a network source."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from scripts.dev import prepare_mimicgen_sdists as prep


def forbidden(*args, **kwargs):
    pytest.fail("read-only or offline preparation attempted a build or a download")


@pytest.fixture(autouse=True)
def deny_external(monkeypatch):
    for option in ["UV_OFFLINE", "PIP_NO_INDEX", "SIM_BUILD_OFFLINE"]:
        monkeypatch.delenv(option, raising=False)
    monkeypatch.setattr(prep, "urlopen", forbidden)
    monkeypatch.setattr(subprocess, "check_output", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)


def arguments(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["prepare", *map(str, args)])
    return prep.main()


@pytest.mark.parametrize("recipe,expected", [
    ("robocasa-mimicgen", {"evdev", "gym"}),
    ("libero-replay", {"bddl", "easydict", "future", "gym"}),
])
def test_registered_inputs_match_runtime_lock_and_no_writes(tmp_path, monkeypatch, capsys, recipe, expected):
    assert arguments(monkeypatch, "--recipe", recipe, "--cache", tmp_path / "none",
                     "--output", tmp_path / "absent", "--check-materials") == 2
    report = json.loads(capsys.readouterr().out)
    assert {r["name"] for r in report["inputs"]} == expected
    assert {r["verified"] for r in report["inputs"]} == {"missing"}
    assert not report["builder_checked"] and len(report["missing"]) == len(expected)
    assert list(tmp_path.iterdir()) == []


DATA = b"verified input"
WHEEL = b"reproducible target"


@pytest.fixture
def source(tmp_path, monkeypatch):
    spec = prep.registered("libero-replay")
    row = spec["sdists"][0]
    row.update(source_bytes=len(DATA), source_sha256=sha256(DATA).hexdigest(), wheel_sha256=sha256(WHEEL).hexdigest())
    monkeypatch.setattr(prep, "registered", lambda recipe: {**spec, "sdists": [row]})
    return row


def build_args(root):
    return ["--uv", "uv-test", "--python", "target", "--cache", root, "--uv-cache", root / "uv-cache",
            "--output", root / "output", "--recipe", "libero-replay"]


def test_existing_wheel_and_verified_source_are_distinct(tmp_path, monkeypatch, source, capsys):
    path = tmp_path / source["source"]
    path.write_bytes(DATA)
    args = ["--check-materials", *build_args(tmp_path)]
    assert arguments(monkeypatch, *args) == 0
    assert json.loads(capsys.readouterr().out)["inputs"][0]["verified"] == "source"
    assert not (tmp_path / "output").exists()
    path.write_bytes(b"!" * len(DATA))
    with pytest.raises(SystemExit):
        arguments(monkeypatch, *args)
    assert "registered checksum" in capsys.readouterr().err
    output = tmp_path / "output"
    output.mkdir()
    wheel = output / source["wheel"]
    wheel.write_bytes(WHEEL)
    assert arguments(monkeypatch, *args) == 0
    assert json.loads(capsys.readouterr().out)["inputs"][0]["verified"] == "wheel"
    wheel.write_bytes(b"not enrolled")
    with pytest.raises(SystemExit):
        arguments(monkeypatch, *args)
    assert "different bytes" in capsys.readouterr().err


@pytest.mark.parametrize("switch", ["--offline", "UV_OFFLINE", "SIM_BUILD_OFFLINE", "PIP_NO_INDEX"])
def test_offline_never_downloads_or_retries_a_failed_backend(tmp_path, monkeypatch, source, capsys, switch):
    opts = build_args(tmp_path)
    if switch == "--offline":
        opts.append(switch)
    else:
        monkeypatch.setenv(switch, "1")
    with pytest.raises(SystemExit):
        arguments(monkeypatch, *opts)
    assert "Missing offline source" in capsys.readouterr().err and not (tmp_path / "output").exists()
    (tmp_path / source["source"]).write_bytes(DATA)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "3.10.12\n")
    monkeypatch.setenv("UV_INDEX", "https://example.invalid")
    monkeypatch.setenv("PIP_FIND_LINKS", "https://example.invalid")
    calls = []
    def build(cmd, env, umask):
        calls.append(cmd)
        assert "--offline" in cmd and "--no-config" in cmd and "--no-python-downloads" in cmd
        assert "--default-index" not in cmd and "PIP_FIND_LINKS" not in env and "UV_INDEX" not in env
        assert env["PIP_NO_INDEX"] == env["UV_OFFLINE"] == "1" and env["UV_PYTHON_DOWNLOADS"] == "never"
        assert Path(cmd[2]).read_bytes() == DATA and umask == 0o22
        return subprocess.CompletedProcess(cmd, 1)
    monkeypatch.setattr(subprocess, "run", build)
    with pytest.raises(SystemExit):
        arguments(monkeypatch, *opts)
    assert len(calls) == 1 and not any((tmp_path / "output").iterdir())


@pytest.mark.parametrize("contents", [WHEEL, b"changed"])
def test_build_exposes_only_the_locked_output(tmp_path, monkeypatch, source, contents):
    (tmp_path / source["source"]).write_bytes(DATA)
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "3.10.12")
    def build(cmd, **kw):
        assert "--offline" in cmd
        stage = Path(cmd[cmd.index("--out-dir") + 1])
        assert "packaging==26.3" in (stage / "constraints.txt").read_text()
        (stage / source["wheel"]).write_bytes(contents)
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(subprocess, "run", build)
    target = tmp_path / "output" / source["wheel"]
    if contents == WHEEL:
        assert arguments(monkeypatch, *build_args(tmp_path), "--offline") == 0
        assert target.read_bytes() == WHEEL
    else:
        with pytest.raises(SystemExit):
            arguments(monkeypatch, *build_args(tmp_path), "--offline")
        assert not target.exists()


@pytest.mark.parametrize("fault", ["path", "lock", "abi", "output", "source", "duplicate",
                                   "toolchain", "compiler", "header", "umask"])
def test_broken_source_mapping_fails_before_reading_the_cache(tmp_path, monkeypatch, fault):
    here = tmp_path / "robocasa"
    here.mkdir()
    def change(path):
        doc = json.loads((prep.ROOT / "robocasa" / path).read_bytes())
        return doc
    desc = change("mimicgen-image-build.json")
    runtime = desc["runtimes"][0]
    (here / runtime["lock"]).write_bytes((prep.ROOT / "robocasa" / runtime["lock"]).read_bytes())
    spec = change("mimicgen-build-sdists.json")
    row = spec["sdists"][0]
    if fault == "lock":
        runtime["lock_sha256"] = "0" * 64
    elif fault == "abi":
        row["wheel"] = row["wheel"].replace("cp311", "cp310")
    elif fault == "output":
        row["wheel_sha256"] = "0" * 64
    elif fault == "path":
        row["source"] = "../escape.tar.gz"
    elif fault == "source":
        row["source_sha256"] = "unknown"
    elif fault == "toolchain":
        del row["toolchain"]
    elif fault == "compiler":
        row["toolchain"]["compiler"] = "../gcc-11"
    elif fault == "header":
        del row["toolchain"]["sha256"]["linux/input.h"]
    elif fault == "umask":
        spec["wheel_umask"] = "008"
    else:
        spec["sdists"].append(row)
    (here / "mimicgen-image-build.json").write_text(json.dumps(desc))
    (here / "mimicgen-build-sdists.json").write_text(json.dumps(spec))
    monkeypatch.setattr(prep, "ROOT", tmp_path)
    with pytest.raises(ValueError):
        prep.registered("robocasa-mimicgen")


def test_evdev_only_requires_compiler_when_building_from_source(tmp_path, monkeypatch, capsys):
    spec = prep.registered("robocasa-mimicgen")
    row = spec["sdists"][0]
    row.update(source_bytes=len(DATA), source_sha256=sha256(DATA).hexdigest(), wheel_sha256=sha256(WHEEL).hexdigest())
    monkeypatch.setattr(prep, "registered", lambda recipe: {**spec, "sdists": [row]})
    args = [*build_args(tmp_path)[:-2], "--offline"]
    (tmp_path / row["source"]).write_bytes(DATA)
    monkeypatch.setattr(prep.shutil, "which", lambda *a, **kw: None)
    assert arguments(monkeypatch, *args, "--check-materials") == 0
    assert json.loads(capsys.readouterr().out)["inputs"][0]["verified"] == "source"
    with pytest.raises(SystemExit):
        arguments(monkeypatch, *args)
    assert "Missing evdev build tool" in capsys.readouterr().err
    output = tmp_path / "output"
    output.mkdir()
    (output / row["wheel"]).write_bytes(WHEEL)
    monkeypatch.setattr(prep.shutil, "which", forbidden)
    assert arguments(monkeypatch, *args) == 0


def test_evdev_pins_programs_headers_and_normalizes_paths(tmp_path, monkeypatch):
    pin = prep.registered("robocasa-mimicgen")["sdists"][0]["toolchain"]
    include = tmp_path / "include" / "python3.11"
    include.mkdir(parents=True)
    header = include / "Python.h"
    header.write_bytes(DATA)
    digest = sha256(DATA).digest()
    for key in pin["sha256"]:
        pin["sha256"][key] = digest.hex()
    pin["sha256"]["python_headers"] = sha256(b"Python.h\0" + digest).hexdigest()
    gcc = tmp_path / pin["compiler"]
    gcc.write_bytes(DATA)
    monkeypatch.setattr(prep.shutil, "which", lambda name, path: str(tmp_path / name))
    for name in (*prep.GCC_TOOLS, "python", "uv"):
        (tmp_path / name).write_bytes(DATA)
    monkeypatch.setattr(prep, "SYSTEM_INCLUDE", tmp_path)
    (tmp_path / "linux").mkdir()
    for name in prep.INPUT_HEADERS:
        (tmp_path / name).write_bytes(DATA)

    def query(cmd, env, text):
        assert env["PATH"] == "/usr/bin:/bin"
        if cmd[0] == gcc:
            return {"-dumpfullversion": pin["version"], "-dumpmachine": pin["target"]}.get(
                cmd[1], cmd[1].removeprefix("-print-prog-name="))
        assert cmd[0] == tmp_path / "python"
        return str(include)
    monkeypatch.setattr(subprocess, "check_output", query)
    for key in ("CC", "CFLAGS", "LDSHARED", "CPATH", "GCC_EXEC_PREFIX", "LD_PRELOAD"):
        monkeypatch.setenv(key, "untrusted")
    args = SimpleNamespace(uv="uv", python="python")
    python, uv, env = prep.evdev_toolchain(args, pin)
    assert (python, uv) == (tmp_path / "python", tmp_path / "uv")
    assert env["CC"] == f"{gcc} -pthread" and "untrusted" not in env.values()
    assert env["CFLAGS"] == f"-g0 -ffile-prefix-map={include}=/py/include/python3.11"
    (include / "extra.h").write_bytes(DATA)
    with pytest.raises(ValueError, match="python_headers"):
        prep.evdev_toolchain(args, pin)
    (tmp_path / "ld").write_bytes(b"other")
    with pytest.raises(ValueError, match="mismatch: ld"):
        prep.evdev_toolchain(args, pin)
    gcc.write_bytes(b"other")
    monkeypatch.setattr(subprocess, "check_output", forbidden)
    with pytest.raises(ValueError, match="mismatch: gcc"):
        prep.evdev_toolchain(args, pin)


@pytest.mark.parametrize("recipe", prep.SPECS)
def test_backend_lock_complete_even_with_an_empty_verified_store(tmp_path, recipe):
    spec = prep.registered(recipe)
    wheels = prep.backend_inputs(spec, tmp_path, None)
    assert {name.split("-")[0] for name in wheels} == {"setuptools", "packaging", "wheel"}
    assert all(source is None for source, _ in wheels.values())
    spec["build_constraints"]["packaging"] = "0.0"
    with pytest.raises(ValueError, match="conflicts"):
        prep.backend_inputs(spec, tmp_path, None)


def offline_backend(tmp_path, monkeypatch):
    lock = tmp_path / "native-builder.lock.txt"
    monkeypatch.setattr(prep, "BACKEND_LOCK", lock)
    wheels = tmp_path / "links"
    wheels.mkdir()
    lines = []
    for name, version in (("setuptools", "80.9.0"), ("packaging", "26.3"), ("wheel", "0.45.1")):
        body = name.encode()
        lines.append(f"{name}=={version} --hash=sha256:{sha256(body).hexdigest()}")
        (wheels / f"{name}-{version}-py3-none-any.whl").write_bytes(body)
    lock.write_text("\n".join(lines))
    return wheels


def test_offline_build_has_only_pinned_wheels_and_no_shared_uv_cache(tmp_path, monkeypatch, source, capsys):
    (tmp_path / source["source"]).write_bytes(DATA)
    wheels = offline_backend(tmp_path, monkeypatch)
    names = sorted(p.name for p in wheels.iterdir())
    (wheels / "packaging-99-py3-none-any.whl").write_bytes(b"not an input")
    args = build_args(tmp_path)
    del args[args.index("--uv-cache"):args.index("--uv-cache") + 2]
    args.extend(["--build-wheelhouse", wheels])
    monkeypatch.setenv("UV_NO_BUILD_ISOLATION", "1")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "other"))
    monkeypatch.setenv("PIP_FIND_LINKS", "https://invalid.example")
    assert arguments(monkeypatch, *args, "--check-materials") == 0
    check = json.loads(capsys.readouterr().out)
    assert not check["builder_checked"] and check["missing_build_wheels"] == []
    assert sorted(check["build_wheels"]) == names
    assert not (tmp_path / "output").exists()
    calls = []
    monkeypatch.setattr(subprocess, "check_output", lambda *a, **kw: "3.10.12")
    def build(cmd, env, **kw):
        calls.append(cmd)
        links = Path(cmd[cmd.index("--find-links") + 1])
        assert sorted(p.name for p in links.iterdir()) == names and links != wheels
        assert (links / names[0]).read_bytes() == b"packaging"
        assert {"--offline", "--no-index", "--no-cache", "--no-python-downloads"} <= set(cmd)
        assert "--cache-dir" not in cmd and "--default-index" not in cmd
        assert {"UV_NO_BUILD_ISOLATION", "PIP_FIND_LINKS", "UV_CACHE_DIR"}.isdisjoint(env)
        stage = Path(cmd[cmd.index("--out-dir") + 1])
        (stage / source["wheel"]).write_bytes(WHEEL)
        return subprocess.CompletedProcess(cmd, 0)
    monkeypatch.setattr(subprocess, "run", build)
    assert arguments(monkeypatch, *args) == 0
    assert len(calls) == 1
    assert (tmp_path / "output" / source["wheel"]).read_bytes() == WHEEL


@pytest.mark.parametrize("case", ["missing", "changed", "symlink", "substituted"])
def test_source_never_builds_with_missing_or_changed_backend(tmp_path, monkeypatch, source, capsys, case):
    (tmp_path / source["source"]).write_bytes(DATA)
    wheels = offline_backend(tmp_path, monkeypatch)
    args = [*build_args(tmp_path), "--build-wheelhouse", wheels]
    body = wheels / "wheel-0.45.1-py3-none-any.whl"
    if case == "missing":
        body.unlink()
        assert arguments(monkeypatch, *args, "--check-materials") == 2
        check = json.loads(capsys.readouterr().out)
        assert check["missing"] == [] and check["missing_build_wheels"] == [body.name]
    elif case == "symlink":
        body.rename(tmp_path / "other")
        body.symlink_to(tmp_path / "other")
    elif case == "changed":
        body.write_bytes(b"other")
    else:
        def swap(*a, **kw):
            body.write_bytes(b"swap!")
            return "3.10.12"
        monkeypatch.setattr(subprocess, "check_output", swap)
    with pytest.raises(SystemExit):
        arguments(monkeypatch, *args)
    assert not (tmp_path / "output" / source["wheel"]).exists()
