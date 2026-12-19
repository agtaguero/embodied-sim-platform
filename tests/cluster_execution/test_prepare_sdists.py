"""Offline source checks never execute package code or switch to a network source."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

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


@pytest.mark.parametrize("fault", ["path", "lock", "abi", "output", "source", "duplicate"])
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
    else:
        spec["sdists"].append(row)
    (here / "mimicgen-image-build.json").write_text(json.dumps(desc))
    (here / "mimicgen-build-sdists.json").write_text(json.dumps(spec))
    monkeypatch.setattr(prep, "ROOT", tmp_path)
    with pytest.raises(ValueError):
        prep.registered("robocasa-mimicgen")
