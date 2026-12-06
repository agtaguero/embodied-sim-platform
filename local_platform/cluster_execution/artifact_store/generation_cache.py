"""Publish verified, expanded generation inputs on a project-owned PVC."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil

from local_platform.native.input_stamp import input_tree_stamp

from ..artifacts import canonical, digest, ordinary
from ..generation_release import SHA


def tree_stamp(entry):
    """The publisher hashes bytes during transfer/expansion. Detect changes on the read-only replica."""
    return input_tree_stamp((area, entry / area) for area in ("source", "model"))


def _document(entry, name):
    path = ordinary(entry, name)
    if not path.is_file() or path.stat().st_size > 4096:
        raise ValueError("Prepared input seal is absent or invalid")
    return json.loads(path.read_bytes())


def _legacy(entry, current):
    legacy = _document(entry, "legacy-seal.json")
    if (not isinstance(legacy, dict) or legacy.get("schema") != "generation-input-seal.v1"
            or not SHA.fullmatch(str(legacy.get("tree_sha256")))
            or any(legacy.get(k) != current[k] for k in ("key", "files", "source", "model"))):
        raise ValueError("Historical seal differs from the verified fixed inputs")
    return legacy


@contextmanager
def pin(entry, binding, *, verify):
    fd = os.open(entry, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        if not os.path.samestat(os.fstat(fd), entry.stat(follow_symlinks=False)):
            raise ValueError("Prepared inputs were collected before the reader acquired them")
        seal = _document(entry, "seal.json")
        if (not isinstance(seal, dict) or seal.get("schema") not in {"generation-input-seal.v1", "generation-input-seal.v2"}
                or seal.get("key") != binding["key"] or type(seal.get("files")) is not int or seal["files"] < 0):
            raise ValueError("Prepared input seal differs from the published version")
        if verify:
            if seal["schema"] == "generation-input-seal.v1":
                stamp = seal.get("tree_sha256")
            else:
                stamp = ordinary(entry, "tree.sha256").read_text("ascii")
            if tree_stamp(entry) != (stamp, seal["files"]):
                raise ValueError("已准备输入的目录或文件已改变，须重新发布")
        expected = binding.get("seal_sha256")
        if expected and digest(seal) != expected:
            if seal["schema"] != "generation-input-seal.v2":
                raise ValueError("Prepared input seal differs from the published version")
            seal = _legacy(entry, seal)
            if digest(seal) != expected:
                raise ValueError("Prepared input seal differs from the published version")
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
        entry = ordinary(root, key, exists=False)
        retired = ordinary(root, key + ".retiring", exists=False)
        if retired.exists():
            if entry.exists():
                shutil.rmtree(retired)
            else:
                retired.rename(entry)
        for abandoned in root.glob(key + ".retired-*"):
            shutil.rmtree(ordinary(root, abandoned.name))
        legacy = None
        if entry.exists():
            try:
                with pin(entry, binding, verify=True) as seal:
                    if any(seal.get(area) != expected for area, expected in contents.items()):
                        raise ValueError("Prepared content differs from the registered source or weights")
                    return seal, {"fixed_download_bytes": 0, "download_seconds": 0, "unpack_seconds": 0}
            except (ValueError, FileNotFoundError):
                # Keep the old version available until its replacement has passed verification.
                try:
                    old = _document(entry, "seal.json")
                    if isinstance(old, dict) and old.get("schema") == "generation-input-seal.v1":
                        legacy = old
                    elif (entry / "legacy-seal.json").is_file():
                        legacy = _document(entry, "legacy-seal.json")
                except (ValueError, FileNotFoundError):
                    pass
        # A killed initializer can leave only its own unpublished staging directory.
        staging = root / (key + ".partial")
        if staging.exists():
            shutil.rmtree(ordinary(root, staging.name))
        staging.mkdir(mode=0o750)
        try:
            metrics = fill(staging)
            for directory, _, files in os.walk(staging):
                folder = Path(directory)
                folder.chmod(folder.stat().st_mode | 0o050)
                for name in files:
                    file = ordinary(folder, name)
                    mode = file.stat().st_mode
                    shared = 0o040 | ((mode & 0o100) >> 3)
                    if mode & shared != shared:
                        file.chmod(mode | shared)
            stamp, count = tree_stamp(staging)
            record = staging / "tree.sha256"
            record.write_text(stamp, encoding="ascii")
            record.chmod(0o640)
            # The immutable object inventories survive replica reconstruction. Inodes do not.
            seal = {"schema": "generation-input-seal.v2", "key": key, "files": count, **contents}
            with (staging / "seal.json").open("xb") as stream:
                os.fchmod(stream.fileno(), 0o640)
                stream.write(canonical(seal))
                stream.flush()
                os.fsync(stream.fileno())
            if isinstance(legacy, dict) and all(legacy.get(k) == seal[k] for k in ("key", "files", "source", "model")):
                saved = staging / "legacy-seal.json"
                saved.write_bytes(canonical(legacy))
                saved.chmod(0o640)
            if entry.exists():
                fd = os.open(entry, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    entry.rename(retired)
                    try:
                        staging.rename(entry)
                    except OSError:
                        retired.rename(entry)
                        raise
                    shutil.rmtree(retired)
                finally:
                    os.close(fd)
            else:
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
