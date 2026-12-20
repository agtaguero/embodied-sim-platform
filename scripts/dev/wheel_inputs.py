"""Dependency-free checks shared by local staging and the image's Python wheel installer."""

from hashlib import sha256
import os
import re
import tempfile


def locked_wheel_requirements(content):
    lines = [
        line.strip() for line in content.decode().replace("\\\n", " ").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines or any(
        not re.fullmatch(
            r"[A-Za-z0-9_.-]+(?:\[[A-Za-z0-9_,.-]+\])?==[\w.+!-]+(?:\s+--hash=sha256:[a-f0-9]{64})+", line
        ) for line in lines
    ):
        raise ValueError("Native environments require exact, SHA-256 locked wheel requirements")
    return lines


def verify_existing_wheel(target, checksum):
    if target.is_symlink() or not target.is_file():
        raise ValueError("Wheel output must be an ordinary file: " + target.name)
    with target.open("rb") as existing:
        if copy_digest(existing) != checksum:
            raise ValueError("Wheel output already contains different bytes: " + target.name)


def copy_digest(stream, destination=None):
    digest = sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
        if destination is not None:
            destination.write(block)
    return digest.hexdigest()


def stage_wheel(stream, target, hashes):
    """Read once, then expose only a complete pinned wheel under its destination name."""
    with tempfile.NamedTemporaryFile(dir=target.parent) as pending:
        checksum = copy_digest(stream, pending)
        if checksum not in hashes:
            return None
        pending.flush()
        try:
            os.link(pending.name, target)
        except FileExistsError:
            verify_existing_wheel(target, checksum)
    return checksum


def stage_local_wheel(source, target, hashes):
    """Existing cache bytes do not replace validation of the supplied release."""
    if source.absolute() != source.resolve() or not source.is_file():
        raise ValueError("Wheel input must be an ordinary file: " + source.name)
    with source.open("rb") as stream:
        if not target.exists():
            return stage_wheel(stream, target, hashes)
        checksum = copy_digest(stream)
    if checksum not in hashes:
        return None
    if source != target:
        verify_existing_wheel(target, checksum)
    return checksum
