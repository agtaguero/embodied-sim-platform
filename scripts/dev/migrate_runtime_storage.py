#!/usr/bin/env python3
"""Preview/apply the local storage layout migration without reinstalling packages.

Stop platform workers and installers before applying. This moves only the listed
paths on the same filesystem, preserves file inodes and fixes existing wheel
links. Environments, pinned sources, uv/JIT caches and model files stay in place.
No cleanup is performed; the command defaults to a read-only preview.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import stat


MOVES = (
    (".cache/groot17-wheelhouse", ".cache/wheels/groot17"),
    (".cache/pi05-wheelhouse", ".cache/wheels/pi05"),
    (".cache/pi05-extra-wheelhouse", ".cache/wheels/pi05-extra"),
    (".runtimes/robotwin-wheels", ".cache/wheels/robotwin"),
    (".runtimes/simpler-wheels", ".cache/wheels/simpler"),
    (".runtimes/robotwin-verified-wheels", ".cache/wheels/robotwin-verified"),
    (".runtimes/oft-wheel-downloads", ".cache/downloads/oft-wheels"),
    (".runtimes/groot17-wheel-downloads", ".cache/downloads/groot17-wheels"),
    (".runtimes/groot17-downloads", ".cache/downloads/groot17"),
    (".runtimes/groot17-downloads-parallel", ".cache/downloads/groot17-parallel"),
    (".runtimes/groot17-cosmos-downloads", ".cache/downloads/groot17-cosmos"),
    (".runtimes/oft-downloads", ".cache/downloads/oft"),
    (".runtimes/isaaclab-assets", ".runtimes/assets/isaaclab"),
    (".cache/maniskill/data", ".runtimes/assets/maniskill/data"),
    (".cache/maniskill/physx", ".runtimes/assets/maniskill/physx"),
    (".cache/maniskill/downloads", ".cache/downloads/maniskill"),
    (".cache/maniskill/huggingface", ".cache/huggingface/maniskill"),
    (".cache/maniskill/unitree_h1_metadata", ".cache/downloads/maniskill/metadata"),
    (".runtimes/simpler-package-args.txt", ".local-data/logs/setup/simpler-package-args.txt"),
    (".runtimes/robotwin-native-status.json", ".local-data/logs/setup/robotwin-native-status.json"),
)


def _exists(path):
    return os.path.lexists(path)


def _destination(path, moves):
    for source, destination in sorted(moves, key=lambda pair: len(pair[0].parts), reverse=True):
        if path == source or source in path.parents:
            return destination / path.relative_to(source)
    return path


def _entries(path):
    yield path
    if path.is_dir():
        for parent, directories, files in os.walk(path, followlinks=False):
            for name in directories + files:
                yield Path(parent) / name


def _safe_parents(path, root):
    for parent in [path, *path.parents]:
        if parent == root:
            break
        if parent.is_symlink():
            raise ValueError(f"Migration path traverses a symlink: {parent}")
        if parent != path and parent.exists() and not parent.is_dir():
            raise ValueError(f"Migration parent is not a directory: {parent}")


def migrate(root, *, apply=False):
    root = Path(root).resolve()
    if not (root / ".sim-platform-root").is_file():
        raise ValueError("Project root marker is missing")
    pending, states, inspected = [], [], []
    complete_mapping = [(root / old, root / new) for old, new in MOVES]
    for old, new in MOVES:
        source, destination = root / old, root / new
        _safe_parents(source, root)
        _safe_parents(destination, root)
        if _exists(source) and _exists(destination):
            raise ValueError(f"Both paths exist; refusing to overwrite: {old}, {new}")
        state = "pending" if _exists(source) else "already_migrated" if _exists(destination) else "absent"
        states.append({"old": old, "new": new, "state": state})
        if state != "absent":
            inspected.append((source if state == "pending" else destination, state))
        if state == "pending":
            ancestor = next(p for p in destination.parents if p.exists())
            if source.stat().st_dev != ancestor.stat().st_dev:
                raise ValueError(f"Cross-filesystem migration is not supported: {old}")
            pending.append((source, destination))

    files, links = [], []
    for source, state in inspected:
        for path in _entries(source):
            info = path.lstat()
            new_path = _destination(path, pending)
            if stat.S_ISREG(info.st_mode) and state == "pending":
                files.append((new_path, (info.st_dev, info.st_ino, info.st_size,
                                         info.st_mtime_ns, info.st_mode)))
            elif stat.S_ISLNK(info.st_mode):
                raw_target = Path(os.path.abspath(path.parent / os.readlink(path)))
                try:
                    target = raw_target.resolve(strict=True)
                except FileNotFoundError:
                    # A previous attempt may have renamed the target directory
                    # before reaching the final link-repair phase.
                    target = _destination(raw_target, complete_mapping).resolve(strict=True)
                new_target = _destination(target, complete_mapping)
                # Keep already-relative links within the same moved subtree.
                relative = os.path.relpath(new_target, new_path.parent)
                links.append((new_path, relative, target.stat().st_dev, target.stat().st_ino))
            elif not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError(f"Unsupported entry in migration: {path}")

    # Detect collisions caused by nesting one destination inside another move.
    for source, destination in pending:
        for other_source, other_destination in pending:
            if destination != other_destination and other_destination in destination.parents:
                existing = other_source / destination.relative_to(other_destination)
                if _exists(existing):
                    raise ValueError(f"Nested destination already exists: {existing}")

    result = {"applied": apply, "moves": states, "pending_moves": len(pending),
              "regular_files": len(files), "existing_links": len(links)}
    if not apply:
        return result
    for source, destination in pending:
        destination.parent.mkdir(parents=True, exist_ok=True)
        source.rename(destination)
    changed_links = 0
    for path, target, device, inode in links:
        if os.readlink(path) != target:
            path.unlink()
            path.symlink_to(target)
            changed_links += 1
        info = path.stat()
        if (info.st_dev, info.st_ino) != (device, inode):
            raise RuntimeError(f"Link no longer reaches its original file: {path}")
    for path, expected in files:
        info = path.stat()
        actual = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_mode)
        if actual != expected:
            raise RuntimeError(f"Moved file changed: {path}")
    old_maniskill = root / ".cache/maniskill"
    if old_maniskill.is_dir() and not any(old_maniskill.iterdir()):
        old_maniskill.rmdir()
    result.update(regular_files_unchanged=True, retargeted_links=changed_links)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--apply", action="store_true", help="Apply after stopping workers/installers")
    parser.add_argument("--report", type=Path, help="Save the migration result as JSON")
    args = parser.parse_args()
    result = migrate(args.root, apply=args.apply)
    output = json.dumps(result, indent=2) + "\n"
    if args.report:
        args.report.write_text(output)
    print(output, end="")


if __name__ == "__main__":
    main()
