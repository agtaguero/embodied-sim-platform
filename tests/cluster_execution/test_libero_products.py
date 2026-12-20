"""Only synthetic archives, data-only ELF headers and wheel bytes. No installer, compiler or probe."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import tarfile
from zipfile import ZipFile

import pytest

from scripts.dev import check_libero_products as check, libero_products as lib


SHARED = {"build_constraints": {"setuptools": "80.9.0"}, "source_date_epoch": 1700000000,
          "python_version": "3.10.12", "wheel_umask": "022"}
EPOCH = SHARED["source_date_epoch"]
VERSIONS = {**dict.fromkeys(lib.TAGS, "1.0"), "numpy": "1.26.0"}
HEADER = b"\x7fELF\x02\x01\x01".ljust(16, b"\0") + b"\x03\0\x3e\0" + bytes(48)


def source(name, extra=None):
    module = lib.MODULES[name]
    root = name.replace("-", "_") + "-1.0"
    files = {"setup.py": b"raise AssertionError('must not execute')\nsetup(install_requires=[])"}
    if name == "antlr4-python3-runtime":
        files.update({"setup.py": b"setup(install_requires=[\"typing; python_version < '3.5'\"])",
                      "bin/pygrun": b"#!python\n", "src/antlr4/__init__.py": b""})
    else:
        files.update({"LICENSE": b"terms", module + "/__init__.py": b""})
        if name == "egl-probe":
            files.update({"egl_probe/CMakeLists.txt": b"cmake_minimum_required(VERSION 2.8.12)",
                          "egl_probe/get_available_devices.py": b"# query_devices test_device"})
            files["setup.py"] += b"\n# cmake ..; make -j"
        else:
            files["setup.py"] = b"setup(install_requires=['numpy>=1.2'])"
    files.update(extra or {})
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as out:
        for key, content in files.items():
            member = tarfile.TarInfo(root + "/" + key)
            member.size = len(content)
            out.addfile(member, BytesIO(content))
    raw = stream.getvalue()
    row = {"name": name, "filename": root + ".tar.gz", "version": "1.0", "bytes": len(raw),
           "sha256": sha256(raw).hexdigest()}
    return row, raw, files


def sample(name, scratch=b"/home/ignored/build"):
    row, raw, original = source(name)
    profile = lib.source_profile(row, raw)
    stem = name.replace("-", "_") + "-1.0"
    info = stem + ".dist-info/"
    pure = name != "egl-probe"
    files = {k.removeprefix("src/"): (v, False) for k, v in original.items()
             if k.removeprefix("src/").startswith(lib.MODULES[name] + "/")}
    if "LICENSE" in original:
        files[info + "licenses/LICENSE"] = original["LICENSE"], False
    else:
        files[stem + ".data/scripts/pygrun"] = original["bin/pygrun"], True
    files[info + "WHEEL"] = (
        f"Wheel-Version: 1.0\nGenerator: setuptools (80.9.0)\nRoot-Is-Purelib: {str(pure).lower()}\n"
        f"Tag: {lib.TAGS[name]}\n".encode(), False
    )
    meta = "Metadata-Version: 2.4\nName: " + name + "\nVersion: 1.0\n"
    files[info + "METADATA"] = (meta + "".join("Requires-Dist: " + r + "\n" for r in profile["requires"])).encode(), False
    files[info + "top_level.txt"] = (lib.MODULES[name] + "\n").encode(), False
    if not pure:
        files[info + "top_level.txt"] = b"EGLProbe\negl_probe\n", False
        files[lib.BUILD + "CMakeCache.txt"] = scratch, False
        files[lib.BUILD + "CMakeFiles/4.0.2/CMakeCCompiler.cmake"] = scratch, False
        for path in lib.PROGRAMS:
            files[path] = HEADER, True
    if name == "robomimic":
        files[info + "eager_resources.txt"] = b"*\n", False
    return stem, profile, files


@pytest.mark.parametrize("name", list(lib.TAGS))
def test_canonical_runtime_keeps_source_bytes_and_rechecks_records(name):
    stem, profile, files = sample(name)
    raw = lib._write(files, stem, EPOCH + 60)
    frozen, receipt = lib.product(raw, profile, VERSIONS, "80.9.0", EPOCH)
    assert receipt["raw_sha256"] != receipt["sha256"]
    assert lib.product(frozen, profile, VERSIONS, "80.9.0", EPOCH)[0] == frozen
    expected = {p: v for p, v in files.items() if "CMake" not in p or p.endswith("CMakeLists.txt")}
    assert lib._read(frozen, stem) == expected
    assert receipt["excluded_build_files"] == (2 if name == "egl-probe" else 0)
    assert b"/home/ignored/" not in frozen


@pytest.mark.parametrize("case", ["payload", "license", "alias", "device", "machine", "mode", "host",
                                  "missing", "version", "backend", "dependencies", "python", "duplicate", "tag",
                                  "unknown", "script", "eager", "cmake", "record", "name"])
def test_malformed_or_nonportable_wheels_cannot_be_proposed(case):
    name = {"script": "antlr4-python3-runtime", "eager": "robomimic", "dependencies": "robomimic"}.get(case, "egl-probe")
    stem, profile, files = sample(name)
    info = stem + ".dist-info/"
    program = sorted(lib.PROGRAMS)[0]
    wheel, meta = info + "WHEEL", info + "METADATA"
    versions = dict(VERSIONS)
    if case == "dependencies":
        del versions["numpy"]
    elif case == "missing":
        del files[program]
    elif case == "script":
        files[stem + ".data/scripts/pygrun"] = b"#!python\n", False
    elif case == "eager":
        del files[info + "eager_resources.txt"]
    elif case == "name":
        profile["wheel"] = "another-1.0-py3-none-any.whl"
    else:
        bad = {
            "payload": ("egl_probe/__init__.py", b"extra", False),
            "license": (info + "licenses/LICENSE", b"changed", False),
            "alias": ("egl_probe/../foo", b"a", False),
            "device": (program, b"x", True),
            "machine": (program, HEADER.replace(b"\x3e", b"\xb7"), True),
            "mode": (program, HEADER, False),
            "host": (program, HEADER + b"/tmp/build", True),
            "version": (meta, files[meta][0].replace(b"1.0", b"1.1"), False),
            "backend": (wheel, files[wheel][0].replace(b"80.9.0", b"90.1.0"), False),
            "duplicate": (meta, files[meta][0] + b"Name: other\n", False),
            "tag": (wheel, files[wheel][0] + b"Tag: py3-none-any\n", False),
            "python": (meta, files[meta][0] + b"Requires-Python: >=3.11\n", False),
            "unknown": ("egl_probe/hidden.py", b"", False),
            "cmake": (lib.BUILD + "CMakeFiles/hidden.py", b"", False),
        }
        if case in bad:
            path, data, mode = bad[case]
            files[path] = data, mode
    raw = lib._write(files, stem, EPOCH)
    if case == "record":
        output = BytesIO(raw)
        with ZipFile(output, "a") as archive:
            archive.writestr("extra", b"a")
        raw = output.getvalue()
    with pytest.raises(ValueError):
        lib.product(raw, profile, versions, "80.9.0", EPOCH)


@pytest.mark.parametrize("extra", [{"../entry": b"a"}, {"egl_probe/build/test_device": HEADER},
                                   {"setup.py": b"setup(install_requires=read())"}])
def test_source_never_evaluates_dynamic_setup_or_trusts_prebuilt_egl(extra):
    pin, raw, _ = source("egl-probe", extra)
    with pytest.raises(ValueError):
        lib.source_profile(pin, raw)
    with pytest.raises(ValueError, match="lock"):
        lib.source_profile(pin, raw + b"x")


@pytest.fixture
def pair(tmp_path, monkeypatch):
    first, repeat, output = (tmp_path / k for k in ("first", "repeat", "out"))
    profiles = {}
    for i, folder in enumerate([first, repeat]):
        folder.mkdir()
        for name in lib.TAGS:
            stem, profile, files = sample(name, str(i).encode())
            profiles[name] = profile
            (folder / profile["wheel"]).write_bytes(lib._write(files, stem, EPOCH))
    inputs = dict(packages=4, wheels={"numpy==1.26.0": {"sha256": "d" * 64}}, role="bench-libero",
                  catalog_sha256="c" * 64, source_revision="e" * 40, lock_sha256="b" * 64, unique_files=4, missing=[])
    monkeypatch.setattr(check, "inspect", lambda store, read, verify: (
        dict(inputs, payloads_checked=verify), profiles, SHARED, {}, VERSIONS))
    monkeypatch.setattr(check.libero_recipe, "inspect", lambda *args: {
        "spec": json.loads(check.libero_recipe.LOCK.read_bytes()), "sources": [], "enrolled": False,
    })
    return dict(first=first, repeat=repeat, output=output, min_free=0)


def review(**kwargs):
    return check.review(None, "a" * 40, read=Path.read_bytes, **kwargs)


def test_proposed_hashes_are_separate_and_not_qualification(pair):
    report = review()
    assert not report["payloads_checked"] and not report["compared"]
    original = {p: p.read_bytes() for key in ("first", "repeat") for p in pair[key].iterdir()}
    report = review(**pair)
    output = pair["output"]
    assert report["compared"] and report["payloads_checked"]
    assert not any(report[key] for key in ("qualified", "provenance_verified", "built", "installed"))
    assert not report["products"]["egl-probe"]["raw_identical"]
    assert report["products"]["robomimic"]["raw_identical"]
    assert json.loads((output / "review.json").read_bytes()) == report
    raw = (output / "proposed.lock").read_bytes()
    assert sha256(raw).hexdigest() == report["proposed_lock_sha256"]
    assert len(raw.splitlines()) == 4
    draft = json.loads((output / "candidate-image-build.json").read_bytes())
    runtime, tool = draft["runtimes"]
    assert runtime["lock_sha256"] == report["proposed_lock_sha256"]
    assert tool["install_ffmpeg_tool"] and tool["name"] != runtime["name"]
    assert not report["image_inputs"]["enrolled"]
    for filename, pin in report["additional_files"].items():
        assert sha256((output / filename).read_bytes()).hexdigest() == pin
    for item in output.glob("*.whl"):
        assert sha256(item.read_bytes()).hexdigest().encode() in raw
    assert all(path.read_bytes() == before for path, before in original.items())
    with pytest.raises(ValueError, match="separate"):
        review(**pair)


@pytest.mark.parametrize("fault", ["hardlink", "symlink", "missing", "extra", "same", "nested", "reserve",
                                   "partial", "drift"])
def test_cannot_issue_partial_or_stale_proposals(pair, fault):
    stem, profile, files = sample("egl-probe")
    path = pair["repeat"] / profile["wheel"]
    if fault in {"hardlink", "symlink", "missing"}:
        path.unlink()
        original = pair["first"] / path.name
        if fault == "hardlink":
            path.hardlink_to(original)
        if fault == "symlink":
            path.symlink_to(original)
    elif fault == "extra":
        (pair["repeat"] / "extra").touch()
    elif fault == "same":
        pair["repeat"] = pair["first"]
    elif fault == "nested":
        pair["output"] = pair["first"] / "nested"
    elif fault == "reserve":
        pair["min_free"] = 2**60
    elif fault == "partial":
        del pair["first"]
    else:
        files[sorted(lib.PROGRAMS)[0]] = HEADER + b"different", True
        path.write_bytes(lib._write(files, stem, EPOCH))
    with pytest.raises(ValueError):
        review(**pair)
    assert not pair["output"].exists()
