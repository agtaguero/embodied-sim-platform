"""Stage the hash-locked compiler and CUDA redistributables without executing them."""

from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re
import shutil
import tarfile

if __package__:
    from . import check_robotwin_inputs as inputs, libero_toolchain
else:
    import check_robotwin_inputs as inputs
    import libero_toolchain


SPACE = 640 * 1024**2
LIMIT = 384 * 1024**2
COMPRESSED = 96 * 1024**2
LINKS = {
    "lib/libcudart.so": "libcudart.so.12", "lib/libcudart.so.12": "libcudart.so.12.8.90",
    "nvvm/lib64/libnvvm.so": "libnvvm.so.4", "nvvm/lib64/libnvvm.so.4": "libnvvm.so.4.0.0",
}
REQUIRED = {
    "bin/nvcc", "bin/nvlink", "bin/ptxas", "nvvm/bin/cicc", "nvvm/libdevice/libdevice.10.bc",
    "include/cuda.h", "include/cuda_runtime.h", "include/cuda/std/version", "include/thrust/version.h",
    "lib/libcudart.so.12.8.90", "lib/libcudart_static.a", "nvvm/lib64/libnvvm.so.4.0.0",
}


def _write(path, content, *, executable=False):
    # Use exclusive creation and set the mode at creation time, as for the GCC archive.
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = 0o500 if executable else 0o600
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as stream:
        stream.write(content)
    if path.read_bytes() != content or (executable and not os.access(path, os.X_OK)):
        raise ValueError("Compiler input readback failed")


def _unpack(filename, data, output, files, links, budget):
    prefix = filename.removesuffix(".tar.xz")
    seen = set()
    with tarfile.open(fileobj=BytesIO(data), mode="r|xz") as archive:
        for member in archive:
            root, _, key = member.name.partition("/")
            if (root != prefix or key in seen or len(seen) >= 4096 or member.sparse is not None
                    or not 0 <= member.size <= budget or member.mode & 0o7000
                    or (key and (not Path(key).parts or Path(key).as_posix() != key or Path(key).is_absolute()
                                 or ".." in Path(key).parts or not re.fullmatch(r"[a-zA-Z0-9_./+-]+", key)))):
                raise ValueError("Unexpected CUDA archive member")
            seen.add(key)
            if member.isdir() and member.size == 0:
                continue
            if not key or key in links or key in files and key != "LICENSE":
                raise ValueError("Duplicate CUDA tool")
            if member.issym() and LINKS.get(key) == member.linkname and member.size == 0:
                links[key] = member.linkname
                continue
            if not member.isfile():
                raise ValueError("Unexpected CUDA alias or member type")
            budget -= member.size
            with archive.extractfile(member) as stream:
                payload = stream.read()
            if key == "LICENSE" and key in files:
                if payload != (output / key).read_bytes():
                    raise ValueError("Inconsistent CUDA license")
                continue
            _write(output / key, payload, executable=bool(member.mode & 0o111))
            files.add(key)
    return budget


def cuda(directory, pins, output, *, store=None):
    if ((directory is None) == (store is None) or output.resolve() != output or output.exists()
            or (directory is not None and (directory.resolve() != directory or not directory.is_dir()))):
        raise ValueError("Choose one ordinary CUDA input directory or catalog and a new target")
    sizes, files, links = {}, set(), {}
    budget = LIMIT
    for filename, checksum in sorted(pins.items()):
        path = store.blob(checksum) if store is not None else directory / filename
        if path.resolve() != path or not path.is_file() or not 0 < path.stat().st_size <= COMPRESSED:
            raise ValueError("Missing, oversized or indirect CUDA input: " + filename)
        with path.open("rb") as stream:
            data = stream.read(COMPRESSED + 1)
        if len(data) > COMPRESSED or sha256(data).hexdigest() != checksum:
            raise ValueError("CUDA input differs from its compiler lock: " + filename)
        budget = _unpack(filename, data, output, files, links, budget)
        sizes[filename] = dict(sha256=checksum, bytes=len(data))
    if not REQUIRED <= files or LINKS != links:
        raise ValueError("Incomplete CUDA compiler, headers or runtime")
    # All archive members have now been read. Never write through a link while unpacking.
    for key, relative in links.items():
        (output / key).symlink_to(relative)
    (output / "lib64").symlink_to("lib", target_is_directory=True)
    return dict(archives=sizes, files=len(files), expanded_bytes=LIMIT - budget)


def stage(read, archive, directory, output, reserve, *, store=None):
    if (output != output.resolve() or output.exists() or reserve < 0
            or shutil.disk_usage(output.parent).free < reserve + SPACE):
        raise ValueError("Use a new private tool directory with sufficient space")
    output.mkdir(mode=0o700)
    compiler = libero_toolchain.locked(lambda path: read(path.relative_to(inputs.build.ROOT).as_posix()))
    libero_toolchain.prepare(compiler, archive=archive, stage=output / "gcc", reserve=reserve)
    pins = inputs.cuda_inputs(read("scripts/setup/cuda_build.py"))
    toolkit = cuda(directory, pins, output / "cuda", store=store)
    # NVCC and torch's linker both invoke the host compiler by its ordinary command name.
    for cmd in ("gcc", "g++"):
        script = ("#!/bin/sh\nexport LD_LIBRARY_PATH=/opt/robotwin-tools/gcc/support\n"
                  f'exec /opt/robotwin-tools/gcc/usr/bin/{cmd}-11 --sysroot=/opt/robotwin-tools/gcc "$@" -g0\n')
        _write(output / "bin" / cmd, script.encode(), executable=True)
    if shutil.disk_usage(output).free < reserve:
        raise ValueError("Insufficient space after compiler staging")
    return dict(compiler_archive=compiler["archive"], compiler_version=compiler["version"], cuda=toolkit)
