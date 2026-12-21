"""Only synthetic archives, data-only ELF headers and wheel bytes. No installer, compiler or probe."""

from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from struct import pack_into
import tarfile
from zipfile import ZipFile

import pytest

from scripts.dev import check_libero_products as check, libero_products as lib


SHARED = {"build_constraints": {"setuptools": "80.9.0"}, "source_date_epoch": 1700000000,
          "python_version": "3.10.12", "wheel_umask": "022"}
EPOCH = SHARED["source_date_epoch"]
VERSIONS = {**dict.fromkeys(lib.TAGS, "1.0"), "numpy": "1.26.0"}


def probe_fixture():
    """Data-only ELF with a PT_INTERP, one load mapping and a dynamic version requirement."""
    buf = bytearray(768)
    pack_into("<16sHHIQQQIHHHHHH", buf, 0, b"\x7fELF\x02\x01\x01", 3, 62, 1, 253, 64, 0, 0, 64, 56, 3, 0, 0, 0)
    loader = b"/lib64/ld-linux-x86-64.so.2\0"
    buf[256:256 + len(loader)] = loader
    strings = b"\0libc.so.6\0GLIBC_2.34\0"
    buf[512:512 + len(strings)] = strings
    segments = [(3, 4, 256, len(loader)), (1, 5, 0, len(buf)), (2, 4, 320, 112)]
    for i, (kind, flags, offset, size) in enumerate(segments):
        pack_into("<IIQQQQQQ", buf, 64 + i * 56, kind, flags, offset, offset, 0, size, size, 8)
    for i, pair in enumerate([(1, 1), (5, 512), (10, len(strings)), (0x6ffffffe, 640), (0x6fffffff, 1)]):
        pack_into("<qQ", buf, 320 + i * 16, *pair)
    pack_into("<HHIII", buf, 640, 1, 1, 1, 16, 0)
    pack_into("<IHHII", buf, 656, 0, 0, 2, 11, 0)
    return bytes(buf)


HEADER = probe_fixture()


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


@pytest.mark.parametrize("case", ["glibc", "absent-version", "loader", "misbound", "lookup", "rpath",
                                  "table", "entry", "segment", "unmapped", "trailing", "unterminated",
                                  "duplicate", "truncated", "provider"])
def test_egl_binary_must_target_the_recorded_base(case):
    stem, profile, files = sample("egl-probe")
    program = sorted(lib.PROGRAMS)[0]
    payload = bytearray(HEADER)
    if case == "glibc":
        payload = payload.replace(b"GLIBC_2.34", b"GLIBC_2.38")
    elif case == "absent-version":
        payload = payload.replace(b"GLIBC_2.34", b"GLIBC_2.21")
    elif case == "loader":
        payload[257:262] = b"local"
    elif case == "misbound":
        payload = payload.replace(b"libc.so.6", b"libm.so.6")
    elif case == "provider":
        payload = payload.replace(b"libc.so.6", b"libz.so.1")
    elif case == "lookup":
        pack_into("<I", payload, 664, 250)
    elif case == "rpath":
        pack_into("<qQ", payload, 400, 29, 1)
    elif case == "table":
        pack_into("<Q", payload, 32, 756)
    elif case == "entry":
        pack_into("<Q", payload, 24, 1000)
    elif case == "segment":
        pack_into("<Q", payload, 64 + 2 * 56 + 8, 328)
    elif case == "unmapped":
        pack_into("<Q", payload, 344, 768)
    elif case == "trailing":
        pack_into("<I", payload, 668, 16)
    elif case == "unterminated":
        payload[533] = 0x41
    elif case == "duplicate":
        pack_into("<qQ", payload, 400, 5, 512)
    else:
        del payload[380:]
    files[program] = bytes(payload), True
    with pytest.raises(ValueError, match="EGL"):
        lib.product(lib._write(files, stem, EPOCH), profile, VERSIONS, "80.9.0", EPOCH)


def test_egl_dynamic_requirements_are_reported_per_program():
    stem, profile, files = sample("egl-probe")
    _, rec = lib.product(lib._write(files, stem, EPOCH), profile, VERSIONS, "80.9.0", EPOCH)
    assert rec["required_versions"] == {p: {"libc.so.6": ["GLIBC_2.34"]} for p in lib.PROGRAMS}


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
    runtime, = draft["runtimes"]
    assert runtime["lock_sha256"] == report["proposed_lock_sha256"]
    assert not runtime.get("install_ffmpeg_tool") and "media.lock" not in report["additional_files"]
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


@pytest.mark.parametrize("change", ["atime", "mtime", "replacement"])
def test_wheel_read_allows_only_access_time_changes(tmp_path, monkeypatch, change):
    import os
    from types import SimpleNamespace

    path = tmp_path / "input.whl"
    path.write_bytes(b"input")
    original = path.stat()
    calls = 0
    fstat = os.fstat

    def after_read(fd):
        nonlocal calls
        row = fstat(fd)
        calls += 1
        if calls != 2:
            return row
        if change == "replacement":
            other = tmp_path / "other.whl"
            other.write_bytes(b"input")
            other.replace(path)
        fields = {name: getattr(row, name) for name in dir(row) if name.startswith("st_")}
        fields["st_atime"] = original.st_atime + 5
        if change == "mtime":
            fields["st_mtime_ns"] += 1
        return SimpleNamespace(**fields)

    monkeypatch.setattr(check.os, "fstat", after_read)
    if change == "atime":
        assert check._read_wheel(path, set()) == b"input"
    else:
        with pytest.raises(ValueError, match="changed"):
            check._read_wheel(path, set())
