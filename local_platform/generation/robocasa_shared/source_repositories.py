"""Bind the exact clean frozen source repositories without importing native engines."""
from pathlib import Path
import subprocess

from local_platform.runtime_paths import runtime_source
from local_platform.native.environment import allowed_environment


def frozen_sources(root, records):
    sources = {}
    for name, record in records.items():
        path = runtime_source(Path(root), record['directory']).resolve(strict=True)

        def git(*args):
            return subprocess.check_output(['git', '-C', str(path), *args],
                text=True, stderr=subprocess.PIPE, timeout=15, env=allowed_environment()).strip()

        if (git('rev-parse', 'HEAD') != record['revision'] or
                git('status', '--porcelain', '--untracked-files=no', '--ignore-submodules=untracked')):
            raise ValueError('MimicGen requires clean frozen official source: ' + name)
        sources[name] = dict(path=str(path), revision=record['revision'])
    return sources
