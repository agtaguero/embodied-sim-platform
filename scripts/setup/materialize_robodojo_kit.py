#!/usr/bin/env python3
"""Move two verified Kit extensions from runtime-home into RoboDojo's own env.

Plan first, then apply its digest while the host is idle. The existing link and
source remain recoverable until the final verified move. Internal relative
library links stay internal; no installed file borrows a cache or runtime-home.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.dev.isolate_runtime_environments import _require_idle
from scripts.dev.compact_uv_cache import load_exemptions

EXTENSIONS = (
    'omni.kit.pip_archive-0.0.0+69cbf6ad.lx64.cp311',
    'isaacsim.asset.importer.urdf-2.4.31+107.3.3.lx64.r.cp311',
)


def inventory(root):
    rows = []
    for folder, dirs, files in os.walk(root, followlinks=False):
        for name in sorted(dirs + files):
            path = Path(folder) / name
            st = path.lstat()
            row = {'path': str(path.relative_to(root)), 'mode': stat.S_IMODE(st.st_mode)}
            if stat.S_ISLNK(st.st_mode):
                target = os.readlink(path)
                if os.path.isabs(target) or not path.resolve(strict=True).is_relative_to(root):
                    raise ValueError('Extension contains an external symbolic link')
                row['link'] = target
            elif stat.S_ISREG(st.st_mode):
                row.update(bytes=st.st_size, sha256=hashlib.sha256(path.read_bytes()).hexdigest())
            elif stat.S_ISDIR(st.st_mode):
                row['directory'] = True
            else:
                raise ValueError('Unexpected extension file type')
            rows.append(row)
    return sorted(rows, key=lambda r: r['path'])


def plan(root):
    root = root.resolve(strict=True)
    env = root / '.runtimes/envs/robodojo'
    base = env / 'lib/python3.11/site-packages/isaacsim/kit/data/Kit/Isaac-Sim/5.1/exts/3'
    allowed = root / '.local-data/runtime-home/.local/share/ov/data/exts/v2'
    items = []
    for name in EXTENSIONS:
        link = base / name
        if not link.is_symlink():
            if not link.is_dir():
                raise ValueError('Missing Kit extension: ' + str(link))
            continue
        source = link.resolve(strict=True)
        if source.parent != allowed or source.stat().st_dev != base.stat().st_dev:
            raise ValueError('Expected extension in the existing same-filesystem runtime-home')
        items.append({'destination': str(link), 'source': str(source), 'link': os.readlink(link),
                      'source_inode': source.stat().st_ino, 'files': inventory(source)})
    return {'schema_version': 'robodojo-kit-materialization.v1', 'root': str(root), 'extensions': items}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def execute(value, checksum, journal, exemptions=None):
    if digest(value) != checksum or digest(plan(Path(value['root']))) != checksum:
        raise ValueError('Kit materialization plan changed')
    paths = [Path(value['root']) / '.runtimes/envs/robodojo', *[Path(r['source']) for r in value['extensions']]]
    host = _require_idle(paths, exemptions)
    with Path(journal).open('x') as stream:
        def record(row):
            stream.write(json.dumps(row, sort_keys=True)+'\n'); stream.flush(); os.fsync(stream.fileno())
        record({'event': 'start', 'plan_sha256': checksum, 'host': host})
        for row in value['extensions']:
            destination, source = Path(row['destination']), Path(row['source'])
            if os.readlink(destination) != row['link'] or source.stat().st_ino != row['source_inode'] or inventory(source) != row['files']:
                raise ValueError('Kit extension changed before move')
            # rename preserves every byte/inode and avoids manufacturing another
            # 173 MiB copy. A durable intent explains the two-operation window.
            record({'event': 'move-intent', 'source': str(source), 'destination': str(destination), 'old_link': row['link']})
            destination.unlink()
            try:
                source.rename(destination)
            except BaseException:
                destination.symlink_to(row['link'])
                raise
            if inventory(destination) != row['files']:
                raise RuntimeError('Post-move Kit inventory mismatch; retain journal for recovery')
            record({'event': 'verified', 'destination': str(destination), 'files': len(row['files'])})
    return {'changed': len(value['extensions']), 'plan_sha256': checksum}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--expect-plan-sha256')
    parser.add_argument('--journal', type=Path)
    parser.add_argument('--process-exemptions', type=Path)
    parser.add_argument('--expect-process-exemptions-sha256')
    args = parser.parse_args()
    if args.execute:
        value = json.loads(args.plan.read_text())
        if Path(value['root']) != args.root.resolve():
            raise ValueError('Plan root mismatch')
        ex = load_exemptions(args.process_exemptions, args.expect_process_exemptions_sha256)
        result = execute(value, args.expect_plan_sha256, args.journal, ex)
    else:
        value = plan(args.root)
        with args.plan.open('x') as stream:
            json.dump(value, stream, indent=2); stream.write('\n')
        result = {'plan_sha256': digest(value), 'extensions': len(value['extensions'])}
    print(json.dumps(result))


if __name__ == '__main__':
    main()
