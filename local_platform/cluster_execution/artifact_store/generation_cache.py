"""Publish verified, expanded generation inputs on a project-owned PVC."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

from ..artifacts import canonical, digest, ordinary
from ..generation_release import SHA


def tree_stamp(entry):
    """The publisher hashes bytes during transfer/expansion. Detect changes on the read-only replica."""
    checksum = hashlib.sha256()
    count = 0

    def visit(folder):
        nonlocal count
        with os.scandir(folder) as children:
            for child in sorted(children, key=lambda v: v.name):
                info = child.stat(follow_symlinks=False)
                if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                    raise ValueError("Prepared inputs contain a nonordinary filesystem entry")
                checksum.update(os.fsencode(child.name) + b"\0")
                checksum.update(("%d:%d:%d:%d:%d\n" % (info.st_ino, info.st_mode, info.st_size,
                                info.st_mtime_ns, info.st_ctime_ns)).encode())
                if stat.S_ISDIR(info.st_mode):
                    visit(child.path)
                    checksum.update(b"/\0")
                else:
                    count += 1

    for area in ("source", "model"):
        path = entry / area
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_dir():
                raise ValueError("Prepared input area is not an ordinary directory")
            checksum.update(area.encode())
            visit(path)
    return checksum.hexdigest(), count


def read_seal(entry, binding):
    path = ordinary(entry, "seal.json")
    if not path.is_file() or path.stat().st_size > 4096:
        raise ValueError("Prepared input seal is absent or invalid")
    value = json.loads(path.read_bytes())
    if (not isinstance(value, dict) or value.get("schema") != "generation-input-seal.v1"
            or value.get("key") != binding["key"] or not isinstance(value.get("tree_sha256"), str)
            or not SHA.fullmatch(value["tree_sha256"]) or type(value.get("files")) is not int or value["files"] < 0
            or "seal_sha256" in binding and digest(value) != binding["seal_sha256"]):
        raise ValueError("Prepared input seal differs from the published version")
    return value


@contextmanager
def pin(entry, binding, *, verify):
    fd = os.open(entry, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        if not os.path.samestat(os.fstat(fd), entry.stat(follow_symlinks=False)):
            raise ValueError("Prepared inputs were collected before the reader acquired them")
        seal = read_seal(entry, binding)
        if verify and tree_stamp(entry) != (seal["tree_sha256"], seal["files"]):
            raise ValueError("已准备输入的目录或文件已改变，须重新发布")
        yield seal
    finally:
        os.close(fd)


def reclaim(root, key):
    """Remove a retired cache version. The caller selects a version outside current publications."""
    if not SHA.fullmatch(key):
        raise ValueError("Invalid prepared input key")
    with writer_lock(root, key):
        entry = ordinary(root, key)
        fd = os.open(entry, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            read_seal(entry, {"key": key})
            shutil.rmtree(entry)
        finally:
            os.close(fd)


@contextmanager
def writer_lock(root, key):
    if not SHA.fullmatch(key):
        raise ValueError("Invalid prepared input key")
    fd = os.open(root / (key + ".lock"), os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def prepare(root, binding, payload, fill):
    key = binding["key"]
    contents = {area: (payload.get(area + "_inputs") or {}).get("content_sha256") for area in ("source", "model")}
    with writer_lock(root, key):
        entry = root / key
        if entry.exists():
            try:
                with pin(entry, binding, verify=True) as seal:
                    if any(seal.get(area) != expected for area, expected in contents.items()):
                        raise ValueError("Prepared content differs from the registered source or weights")
                    return seal, {"fixed_download_bytes": 0, "download_seconds": 0, "unpack_seconds": 0}
            except (ValueError, FileNotFoundError):
                # A new publication may repair a damaged replica from the authoritative objects.
                # Hold the old inode locked until it is unreachable by new readers.
                fd = os.open(entry, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    with tempfile.TemporaryDirectory(dir=root, prefix=key + ".retired-") as retired:
                        entry.rename(Path(retired) / "invalid")
                finally:
                    os.close(fd)
        # A killed initializer can leave only its own unpublished staging directory.
        staging = root / (key + ".partial")
        if staging.exists():
            shutil.rmtree(ordinary(root, staging.name))
        staging.mkdir(mode=0o700)
        try:
            metrics = fill(staging)
            stamp, count = tree_stamp(staging)
            seal = {"schema": "generation-input-seal.v1", "key": key, "tree_sha256": stamp, "files": count,
                    **contents}
            with (staging / "seal.json").open("xb") as stream:
                stream.write(canonical(seal))
                stream.flush()
                os.fsync(stream.fileno())
            staging.rename(entry)
            fd = os.open(root, os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            return seal, metrics
        finally:
            if staging.exists():
                shutil.rmtree(staging)
