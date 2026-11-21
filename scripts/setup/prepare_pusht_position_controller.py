#!/usr/bin/env python3
"""Install two pinned official source files from the fixed upstream revision.

A supplied source directory supports offline installation.
"""
from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import shutil
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from local_platform.generation.maniskill_shared.pusht_position_ik import (
    REVISION, SOURCES, SOURCE_DIRECTORY, source_identity,
)
from scripts.setup.bootstrap_tools import directory_lock


def install(source_directory, runtime_root):
    source = Path(source_directory).absolute()
    root = Path(runtime_root).absolute()
    if root.resolve() != root or source.resolve() != source:
        raise ValueError('Controller source and runtime roots must not be linked')
    for name, expected in SOURCES.items():
        path = source / name
        if (path.is_symlink() or not path.is_file() or path.stat().st_size != expected['bytes']
                or hashlib.sha256(path.read_bytes()).hexdigest() != expected['sha256']):
            raise ValueError('Controller cache file differs from fixed official source: ' + name)
    target = root / SOURCE_DIRECTORY
    if target.exists() or target.is_symlink():
        return source_identity(root, fresh=True)
    if any(path.is_symlink() for path in target.parents):
        raise ValueError('Controller destination has a linked ancestor')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.pusht-controller-', dir=target.parent) as temporary:
        stage = Path(temporary) / 'source'
        stage.mkdir()
        for name, expected in SOURCES.items():
            copied = stage / name
            shutil.copyfile(source / name, copied)
            if hashlib.sha256(copied.read_bytes()).hexdigest() != expected['sha256']:
                raise ValueError('Controller cache changed during copy')
        with directory_lock(target.parent):
            if not target.exists() and not target.is_symlink():
                stage.rename(target)
    return source_identity(root, fresh=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-directory', type=Path)
    parser.add_argument('--runtime-root', type=Path, default=ROOT)
    args = parser.parse_args()
    if args.source_directory is None:
        if (args.runtime_root / SOURCE_DIRECTORY).is_dir():
            print(source_identity(args.runtime_root, fresh=True))
            return
        from scripts.setup.bootstrap_tools import download
        args.source_directory = args.runtime_root / '.cache/downloads/maniskill-controller' / REVISION
        for name, entry in SOURCES.items():
            url = f"https://raw.githubusercontent.com/mani-skill/ManiSkill/{REVISION}/{entry['upstream_path']}"
            download(url, args.source_directory / name, entry['sha256'])
    print(install(args.source_directory, args.runtime_root))


if __name__ == '__main__':
    main()
