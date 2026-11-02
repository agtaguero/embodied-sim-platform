#!/usr/bin/env python3
"""Verify and install the fixed official archive offline; never qualify a model.

Default: full size/SHA and bounded tar preflight, without extraction. The shared
<archive>.lock is the only file a preflight may create. --execute publishes a new
installation atomically; failed staging directories are retained for diagnosis.
No download, package import, GPU access, cache deletion or settings mutation.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
from dataclasses import dataclass
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import sys
import tarfile


@dataclass(frozen=True)
class ArchiveSpec:
    """Internal small-fixture injection only; the CLI cannot override identity."""

    revision: str
    url: str
    top_level: str
    size: int
    sha256: str
    max_bytes: int = 64 * 1024**3
    max_members: int = 10000


OFFICIAL = ArchiveSpec(
    "a967b852afa21a9cbf19a198f7e653109042e87c",
    "https://huggingface.co/datasets/TianxingChen/RoboTwin2.0/resolve/"
    "a967b852afa21a9cbf19a198f7e653109042e87c/cotrain_ckpt/Pi_05/"
    "RoboTwin-lerobot_v30-aloha_agilex-joint-0.tar.gz",
    "RoboTwin-lerobot_v30-aloha_agilex-joint-0", 12443100901,
    "957b07d4319746c70ed5173c2b0ae11b96872410d139931de603d9b4c974ee1c",
)
BLOCK = 8 * 1024**2
MAX_EXTENSION_BYTES = 64 * 1024


class InstallError(RuntimeError):
    def __init__(self, message, *, report=None):
        super().__init__(message)
        self.report = report


def _absolute(path):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts or path != path.resolve():
        raise InstallError("Explicit canonical absolute paths without symlinks are required")
    return path


@contextmanager
def _directory(path):
    """Open each parent without following a symlink, including on a path race."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _regular(parent, name, flags):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=parent)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise InstallError("Archive and lock must be single-link regular files")
    return fd


def _exists(parent, name):
    try:
        os.stat(name, dir_fd=parent, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)


def _unchanged(fd, parent, name, initial):
    if (_fingerprint(os.fstat(fd)) != initial
            or _fingerprint(os.stat(name, dir_fd=parent, follow_symlinks=False)) != initial):
        raise InstallError("Archive changed during verification or extraction")


def _hash_archive(fd, spec):
    if os.fstat(fd).st_size != spec.size:
        raise InstallError("Archive size does not match the fixed official archive")
    os.lseek(fd, 0, os.SEEK_SET)
    digest, total = hashlib.sha256(), 0
    while data := os.read(fd, BLOCK):
        total += len(data)
        if total > spec.size:
            raise InstallError("Archive grew beyond its fixed size while hashing")
        digest.update(data)
    if digest.hexdigest() != spec.sha256:
        raise InstallError("Archive SHA256 does not match the fixed official archive")


def _bounded_info(spec):
    class BoundedInfo(tarfile.TarInfo):
        # TarInfo processes GNU/PAX headers recursively before yielding the
        # visible member. Count and bound those headers before their bodies are
        # read, so neither hidden metadata nor sparse records evade the limits.
        def _proc_member(self, archive):
            count = getattr(archive, "_robotwin_members", 0) + 1
            archive._robotwin_members = count
            if count > spec.max_members:
                raise InstallError("Archive member count exceeds its bound, including extension headers")
            ordinary = (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
            extensions = (tarfile.GNUTYPE_LONGNAME, tarfile.XHDTYPE, tarfile.XGLTYPE)
            if self.type not in ordinary + extensions:
                raise InstallError("Archive links, sparse records and special files are forbidden")
            if self.size < 0 or self.size > spec.max_bytes:
                raise InstallError("Archive member size exceeds its bound")
            if self.type in extensions and self.size > MAX_EXTENSION_BYTES:
                raise InstallError("Archive extension header exceeds its byte bound")
            result = super()._proc_member(archive)
            if result.sparse is not None or any("sparse" in key.lower() for key in result.pax_headers):
                raise InstallError("Sparse archive metadata is forbidden")
            return result

        def _reject_sparse(self, *args, **kwargs):
            raise InstallError("Sparse archive metadata is forbidden")

        _proc_gnusparse_00 = _reject_sparse
        _proc_gnusparse_01 = _reject_sparse
        _proc_gnusparse_10 = _reject_sparse

    return BoundedInfo


@contextmanager
def _tar(fd, spec):
    os.lseek(fd, 0, os.SEEK_SET)
    with os.fdopen(os.dup(fd), "rb") as stream:
        with tarfile.open(fileobj=stream, mode="r:gz", tarinfo=_bounded_info(spec)) as archive:
            yield archive


def _member(member, spec):
    name = member.name
    path = PurePosixPath(name)
    if (not name or not path.parts or path.is_absolute() or str(path) != name or ".." in path.parts
            or "\\" in name or any(ord(char) < 32 for char in name)
            or len(name.encode("utf-8")) > 4096 or len(path.parts) > 64
            or path.parts[0] != spec.top_level
            or (len(path.parts) == 1 and not member.isdir())):
        raise InstallError(f"Unsafe or wrong-root archive member: {name!r}")
    if member.isdir() and member.size:
        raise InstallError("Archive directories must not have data bodies")
    if member.size < 0 or member.size > spec.max_bytes:
        raise InstallError("Archive member size exceeds its bound")
    return {"path": name, "size": member.size, "directory": member.isdir()}


def _preflight(fd, spec):
    members, seen, files, directories = [], set(), set(), set()
    total = 0
    with _tar(fd, spec) as archive:
        for member in archive:
            item = _member(member, spec)
            name = item["path"]
            ancestors = {str(parent) for parent in PurePosixPath(name).parents if str(parent) != "."}
            if name in seen:
                raise InstallError("Duplicate archive member path")
            if ancestors & files or (not item["directory"] and name in directories):
                raise InstallError("Archive file/directory paths conflict")
            directories.update(ancestors)
            (directories if item["directory"] else files).add(name)
            seen.add(name)
            total += item["size"]
            if total > spec.max_bytes:
                raise InstallError("Archive uncompressed bytes exceed their bound")
            members.append(item)
        raw_members = getattr(archive, "_robotwin_members", 0)
    if not files:
        raise InstallError("Archive contains no ordinary checkpoint files")
    return members, total, raw_members


@contextmanager
def _relative_directory(root, parts, *, create=False):
    fd = os.dup(root)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _copy_member(archive, member, parent, name):
    digest, written = hashlib.sha256(), 0
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
    with os.fdopen(fd, "wb") as output, archive.extractfile(member) as source:
        while data := source.read(BLOCK):
            written += len(data)
            if written > member.size:
                raise InstallError("Extracted member exceeds its declared size")
            output.write(data)
            digest.update(data)
        if written != member.size:
            raise InstallError("Extracted member is truncated")
        output.flush()
        os.fsync(output.fileno())
    return {"path": member.name, "size": written, "sha256": digest.hexdigest()}


def _extract(fd, stage, spec, members):
    inventory, directories = [], {()}
    with _tar(fd, spec) as archive:
        count = 0
        for member in archive:
            if count >= len(members) or _member(member, spec) != members[count]:
                raise InstallError("Archive member inventory changed after preflight")
            count += 1
            parts = PurePosixPath(member.name).parts
            directory_parts = parts if member.isdir() else parts[:-1]
            directories.update(directory_parts[:index] for index in range(len(directory_parts) + 1))
            with _relative_directory(stage, directory_parts, create=True) as parent:
                if member.isfile():
                    inventory.append(_copy_member(archive, member, parent, parts[-1]))
        if count != len(members):
            raise InstallError("Archive member inventory became incomplete")
    return inventory, directories


def _sync_directories(stage, directories):
    for parts in sorted(directories, key=len, reverse=True):
        with _relative_directory(stage, parts) as directory:
            os.fsync(directory)


def _manifest(stage, spec, inventory):
    value = {"schema": "robotwin-pi05-installation.v1", "source_url": spec.url,
             "revision": spec.revision, "archive_size": spec.size, "archive_sha256": spec.sha256,
             "files": inventory, "model_ready": False, "validation": "not_run"}
    fd = os.open("installation.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                 0o600, dir_fd=stage)
    with os.fdopen(fd, "w") as stream:
        json.dump(value, stream, indent=2, sort_keys=True, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


def _publish(parent, stage, destination):
    # os.rename may overwrite an empty destination directory. Linux's atomic
    # no-replace operation keeps even a concurrently created destination intact.
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is None:
        raise InstallError("Atomic no-replace directory publication is unavailable")
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(parent, os.fsencode(stage), parent, os.fsencode(destination), 1):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)


def run(archive, destination, *, execute=False, spec=OFFICIAL):
    report = {"schema": "robotwin-pi05-offline-install.v1", "status": "blocked", "execute": execute,
              "model_ready": False, "real_model_forward": False, "installation_complete": False,
              "official_archive_identity": spec == OFFICIAL, "archive_verified": False,
              "published": False, "stage_retained": False}
    try:
        archive, destination = _absolute(archive), _absolute(destination)
        stage_name = f".{destination.name}-{spec.revision}.staging"
        report.update(archive=str(archive), destination=str(destination),
                      stage_path=str(destination.parent / stage_name))
        with _directory(archive.parent) as archive_parent, _directory(destination.parent) as parent:
            lock = _regular(archive_parent, archive.name + ".lock", os.O_RDWR | os.O_CREAT)
            try:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    raise InstallError("Archive lock is held by another process") from exc
                report["stage_retained"] = _exists(parent, stage_name)
                if _exists(parent, destination.name) or report["stage_retained"]:
                    raise InstallError("Destination or diagnostic staging path already exists; refusing overwrite")
                fd = _regular(archive_parent, archive.name, os.O_RDONLY)
                try:
                    initial = _fingerprint(os.fstat(fd))
                    _hash_archive(fd, spec)
                    _unchanged(fd, archive_parent, archive.name, initial)
                    report["archive_verified"] = True
                    members, total, raw_members = _preflight(fd, spec)
                    _unchanged(fd, archive_parent, archive.name, initial)
                    report.update(members=len(members), members_including_extensions=raw_members,
                                  uncompressed_bytes=total, status="preflight_passed")
                    if not execute:
                        return report
                    space = os.fstatvfs(parent)
                    if space.f_bavail * space.f_frsize < total + 16 * 1024**2:
                        raise InstallError("Insufficient free space for verified extraction and metadata")
                    os.mkdir(stage_name, mode=0o700, dir_fd=parent)
                    report["stage_retained"] = True
                    os.fsync(parent)
                    with _relative_directory(parent, (stage_name,)) as stage:
                        stage_identity = _fingerprint(os.fstat(stage))[:2]
                        inventory, directories = _extract(fd, stage, spec, members)
                        _unchanged(fd, archive_parent, archive.name, initial)
                        _sync_directories(stage, directories)
                        _manifest(stage, spec, inventory)
                        os.fsync(stage)
                        if _fingerprint(os.stat(stage_name, dir_fd=parent, follow_symlinks=False))[:2] != stage_identity:
                            raise InstallError("Staging directory changed before publication")
                        _publish(parent, stage_name, destination.name)
                        report.update(published=True, stage_retained=False)
                        os.fsync(parent)
                    report.update(status="installed_not_ready", installation_complete=True, files=len(inventory))
                    return report
                finally:
                    os.close(fd)
            finally:
                os.close(lock)
    except (OSError, ValueError, tarfile.TarError, EOFError, RecursionError, InstallError) as exc:
        report.update(status="blocked", reason=str(exc))
        raise InstallError(str(exc), report=report) from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = run(args.archive, args.destination, execute=args.execute, spec=OFFICIAL)
    except InstallError as exc:
        print(json.dumps(exc.report, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
