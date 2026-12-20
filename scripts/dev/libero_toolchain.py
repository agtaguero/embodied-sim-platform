"""Capture or read the pinned LIBERO host compiler inputs without executing the tools."""

from argparse import ArgumentParser
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

LOCK = Path(__file__).resolve().parents[2] / "config/runtime-specs/libero/image-inputs/egl-toolchain.lock.json"
SYSTEM_ROOT = Path("/usr")
GROUPS = {"programs", "compiler", "headers", "startup", "runtime", "libraries"}
TOOL_DIR = Path("usr/lib/gcc/x86_64-linux-gnu/11")
LIB = Path("usr/lib/x86_64-linux-gnu")
MAX_BYTES = 128 * 1024**2


def locked(read=Path.read_bytes):
    pin = json.loads(read(LOCK))
    if (pin["schema"] != "sim-platform-libero-toolchain.v1" or pin["role"] != "bench-libero"
            or pin["target"] != "x86_64-linux-gnu" or pin["compiler"] != "gcc-11"
            or pin["version"] != "11.4.0" or pin["make"] != "4.3" or pin["groups"].keys() != GROUPS):
        raise ValueError("Unexpected compiler target")
    for part in [pin["archive"], *pin["groups"].values()]:
        if (type(part["bytes"]) is not int or not 0 < part["bytes"] <= MAX_BYTES
                or not re.fullmatch("[0-9a-f]{64}", part["sha256"])):
            raise ValueError("Invalid compiler identity")
    if any(type(g["files"]) is not int or not 0 < g["files"] <= 4096 for g in pin["groups"].values()):
        raise ValueError("Invalid compiler input count")
    return pin


def _inputs():
    """The archive has no host paths or links. Filename, size and bytes are locked per group."""
    for name in ("gcc-11", "g++-11", "as", "ld", "ar", "ranlib", "make"):
        yield "programs", "usr/bin/" + name, Path("/usr/bin") / name
    for name in ("cc1", "cc1plus", "collect2", "lto-wrapper", "liblto_plugin.so", "crtbeginS.o", "crtendS.o",
                 "libgcc.a", "libgcc_s.so", "libstdc++.so"):
        yield "compiler", str(TOOL_DIR / name), Path("/") / TOOL_DIR / name
    for name in ("libm.so", "libc.so", "libdl.a", "libpthread.a", "Scrt1.o", "crti.o", "crtn.o", "libc_nonshared.a"):
        yield "startup", str(LIB / name), Path("/") / LIB / name
    for name in ("libgcc_s.so.1", "libc.so.6", "libm.so.6", "libmvec.so.1"):
        yield "runtime", "lib/x86_64-linux-gnu/" + name, Path("/") / LIB / name
    yield "runtime", "lib64/ld-linux-x86-64.so.2", Path("/") / LIB / "ld-linux-x86-64.so.2"
    for name in ("libbfd-2.38-system.so", "libctf.so.0", "libopcodes-2.38-system.so", "libgmp.so.10",
                 "libisl.so.23", "libmpfr.so.6", "libmpc.so.3", "libz.so.1", "libzstd.so.1"):
        yield "libraries", "support/" + name, Path("/") / LIB / name
    files = subprocess.check_output(
        ["/usr/bin/dpkg-query", "-L", "libgcc-11-dev", "libstdc++-11-dev", "libc6-dev", "linux-libc-dev"],
        text=True, env={"LC_ALL": "C"}, timeout=20)
    for name in sorted(set(files.splitlines())):
        path = Path(name)
        if path.is_relative_to("/usr/include") or path.is_relative_to(Path("/") / TOOL_DIR / "include"):
            if not path.is_dir():
                yield "headers", str(path.relative_to("/")), path


def _relative(name):
    path = Path(name)
    if (path.is_absolute() or ".." in path.parts or not path.parts or str(path) != name
            or not re.fullmatch(r"[A-Za-z0-9./_+~-]+", name)):
        raise ValueError("Invalid compiler path")
    return path


def _summary(files):
    raw = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    return dict(files=len(files), bytes=sum(v[0] for v in files.values()), sha256=sha256(raw).hexdigest())


def _capture(pin):
    inputs = {group: {} for group in GROUPS}
    seen = set()
    for group, rel, path in _inputs():
        src = path.resolve(strict=True)
        if (rel in seen or not src.is_relative_to(SYSTEM_ROOT) or not src.is_file()
                or src.stat().st_mode & 0o002 or src.stat().st_size > pin["groups"][group]["bytes"]):
            raise ValueError("Unexpected compiler source in " + group)
        _relative(rel)
        inputs[group][rel] = src
        seen.add(rel)
    buf = BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for group in sorted(inputs):
            manifest = {}
            for rel, src in sorted(inputs[group].items()):
                with src.open("rb") as stream:
                    payload = stream.read(MAX_BYTES + 1)
                if buf.tell() + len(payload) > pin["archive"]["bytes"]:
                    raise ValueError("Compiler content exceeds its size limit")
                manifest[rel] = [len(payload), sha256(payload).hexdigest()]
                item = tarfile.TarInfo(rel)
                item.size = len(payload)
                program = group == "programs" or Path(rel).name in {"cc1", "cc1plus", "collect2", "lto-wrapper"}
                item.mode = 0o555 if program else 0o444
                archive.addfile(item, BytesIO(payload))
            if _summary(manifest) != pin["groups"][group]:
                raise ValueError("Compiler input differs in " + group)
    return buf.getvalue()


def _check(raw, pin):
    if len(raw) != pin["archive"]["bytes"] or sha256(raw).hexdigest() != pin["archive"]["sha256"]:
        raise ValueError("Wrong compiler archive")


def _archive(source, pin):
    if not source.is_absolute() or source.resolve() != source or not source.is_file():
        raise ValueError("Expected an ordinary compiler archive")
    with source.open("rb") as stream:
        raw = stream.read(pin["archive"]["bytes"] + 1)
    _check(raw, pin)
    return raw


def _output(target, needed, reserve):
    if (not target.is_absolute() or not target.parent.is_dir() or target.resolve() != target
            or os.path.lexists(target) or type(reserve) is not int or reserve < 0):
        raise ValueError("Expected a new absolute path and an explicit free space reserve")
    if shutil.disk_usage(target.parent).free < needed + reserve:
        raise ValueError("Insufficient space for compiler inputs")


def _stage(raw, output, count):
    with tarfile.open(fileobj=BytesIO(raw), mode="r:") as archive:
        members = archive.getmembers()
        if (len(members) != count or len({m.name for m in members}) != count
                or any(not m.isfile() or m.mode not in (0o555, 0o444) for m in members)):
            raise ValueError("Invalid compiler members")
        targets = [output / _relative(member.name) for member in members]
        output.mkdir(mode=0o700)
        for member, target in zip(members, targets, strict=True):
            target.parent.mkdir(parents=True, exist_ok=True)
            data = archive.extractfile(member).read()
            with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, member.mode & 0o700), "wb") as out:
                out.write(data)
            if target.read_bytes() != data or (member.mode == 0o555 and not os.access(target, os.X_OK)):
                raise ValueError("Compiler input readback failed")


def prepare(pin, *, capture=None, archive=None, stage=None, reserve=None):
    count = sum(g["files"] for g in pin["groups"].values())
    size = pin["archive"]["bytes"]
    if (archive is None) == (capture is None):
        raise ValueError("Choose a capture or an existing archive")
    if capture is not None:
        if stage is not None:
            raise ValueError("Verify the captured archive separately before staging")
        _output(capture, size + 2**20, reserve)
        raw = _capture(pin)
        _check(raw, pin)
        with capture.open("xb") as out:
            out.write(raw)
        _archive(capture, pin)
    else:
        raw = _archive(archive, pin)
        if stage is not None:
            _output(stage, size + 8192 * count, reserve)
            _stage(raw, stage, count)
        elif reserve is not None:
            raise ValueError("A reserve applies only to a new output")
    return dict(role=pin["role"], archive=pin["archive"], files=count, captured=capture is not None,
                staged=stage is not None, executed=False, installed=False, enrolled=False)


def main(argv=None):
    parser = ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--capture", type=Path, help="New local archive from the pinned system packages")
    source.add_argument("--archive", type=Path, help="Read back a previously captured archive")
    parser.add_argument("--stage", type=Path, help="New directory for a read-only compiler mount")
    parser.add_argument("--min-free-bytes", type=int)
    args = parser.parse_args(argv)
    try:
        result = prepare(locked(), capture=args.capture, archive=args.archive, stage=args.stage,
                         reserve=args.min_free_bytes)
    except (OSError, KeyError, ValueError, TypeError, AttributeError, subprocess.SubprocessError, tarfile.TarError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
