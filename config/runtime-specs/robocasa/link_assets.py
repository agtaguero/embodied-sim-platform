"""Copy existing RoboCasa assets without retaining dependencies on their source."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile


ASSET_GROUPS = {"textures", "generative_textures", "fixtures", "objects"}


def _sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _signature(path):
    info = path.lstat()
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _check_parents(path):
    for parent in reversed((path, *path.parents)):
        if parent.is_symlink():
            raise ValueError(f"Refusing a symlink directory: {parent}")
        if parent.exists() and not parent.is_dir():
            raise ValueError(f"Expected a directory: {parent}")


def _walk(root):
    def fail(error):
        raise error

    return os.walk(root, followlinks=False, onerror=fail)


def link_assets(source, destination, *, dry_run=False):
    """Keep the historical entry point, but install independent regular files.

    Validate the entire copy plan before writing. Existing identical files are
    retained; a legacy file link is replaced only when it points at the exact
    corresponding source. Other conflicts and directory links are rejected.
    Source files are never changed. Re-running a completed copy is a no-op.
    """
    source = Path(os.path.abspath(source))
    destination = Path(os.path.abspath(destination))
    _check_parents(source)
    _check_parents(destination)
    if not source.is_dir() or source == destination or source in destination.parents or destination in source.parents:
        raise ValueError("Expected separate, non-overlapping asset directories")

    plan = []
    planned_links = set()
    result = {"copied": 0, "materialized": 0, "unchanged": 0,
              "bytes_copied": 0, "dry_run": dry_run}
    for directory, dirs, files in _walk(source):
        directory = Path(directory)
        if directory == source:
            dirs[:] = [name for name in dirs if name in ASSET_GROUPS]
            files = [name for name in files if name in ASSET_GROUPS]
        for name in dirs:
            if (directory / name).is_symlink():
                raise ValueError(f"Refusing a source directory link: {directory / name}")
        for name in files:
            path = directory / name
            resolved = path.resolve(strict=True)
            if source not in resolved.parents or not resolved.is_file():
                raise ValueError(f"Source asset escapes its directory or is not a file: {path}")
            relative = path.relative_to(source)
            target = destination / relative
            _check_parents(target.parent)
            source_signature = _signature(resolved)
            digest = _sha256(resolved)
            target_signature = _signature(target) if os.path.lexists(target) else None
            if target.is_symlink():
                if target.resolve(strict=True) != resolved:
                    raise ValueError(f"Conflicting asset link: {target}")
                action = "materialized"
                planned_links.add(target)
            elif target_signature is not None:
                if not stat.S_ISREG(target_signature[2]) or _sha256(target) != digest:
                    raise ValueError(f"Conflicting asset file: {target}")
                result["unchanged"] += 1
                continue
            else:
                action = "copied"
            plan.append((path, resolved, target, source_signature, target_signature, digest))
            result[action] += 1
            result["bytes_copied"] += source_signature[3]

    # A partial source must not leave other legacy external links behind.
    for directory, dirs, files in _walk(destination) if destination.exists() else ():
        for name in dirs + files:
            path = Path(directory) / name
            if not path.is_symlink():
                continue
            if name in dirs:
                raise ValueError(f"Refusing a destination directory link: {path}")
            resolved = path.resolve(strict=True)
            if destination not in resolved.parents and path not in planned_links:
                raise ValueError(f"Uncovered external asset link: {path}")

    if dry_run:
        return result
    for path, resolved, target, source_signature, target_signature, digest in plan:
        _check_parents(target.parent)
        if path.resolve(strict=True) != resolved or _signature(resolved) != source_signature:
            raise ValueError(f"Source asset changed during localization: {path}")
        current = _signature(target) if os.path.lexists(target) else None
        if current != target_signature:
            raise ValueError(f"Destination asset changed during localization: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.copy-", dir=target.parent)
        temporary = Path(temporary_name)
        try:
            with os.fdopen(fd, "wb") as output, resolved.open("rb") as input_stream:
                shutil.copyfileobj(input_stream, output, length=1024 * 1024)
                output.flush()
                os.fsync(output.fileno())
            shutil.copystat(resolved, temporary)
            if _signature(resolved) != source_signature or _sha256(temporary) != digest:
                raise ValueError(f"Source asset changed while copying: {path}")
            _check_parents(target.parent)
            current = _signature(target) if os.path.lexists(target) else None
            if current != target_signature:
                raise ValueError(f"Destination asset changed while copying: {target}")
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("destination")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(json.dumps(link_assets(args.source, args.destination, dry_run=args.dry_run), indent=2))
