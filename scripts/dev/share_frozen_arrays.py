"""Share explicitly reviewed, immutable historical NPZ storage.

This is post-validation maintenance, never part of generation/publication.
Every alias remains an ordinary file (not a symlink), so strict dataset path
checks and historical report bytes remain valid. A host writer audit is required.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import uuid

from scripts.dev import compact_uv_cache as safe

SCHEMA = 'frozen-array-sharing.v1'


def location(root, name):
    path = safe.relative(root, name)
    if not name.startswith('.local-data/validation/') or path.suffix != '.npz':
        raise ValueError('Only historical validation NPZ files may share storage')
    safe.regular_directory(path.parent)
    return path


def validate(plan):
    if plan.get('schema_version') != SCHEMA:
        raise ValueError('Unsupported sharing plan')
    root = safe.regular_directory(Path(plan['root']))
    pairs = plan['pairs']
    sources = [p['source'] for p in pairs]
    if len(sources) != len(set(sources)) or set(sources) & {p['retain'] for p in pairs}:
        raise ValueError('Repeated source or retained file also scheduled for replacement')
    for pair in pairs:
        if not pair.get('reason'):
            raise ValueError('A frozen-data retention decision is required')
        source = location(root, pair['source'])
        keep = location(root, pair['retain'])
        if not os.access(source.parent, os.W_OK):
            raise ValueError('Source directory is read-only; review and restore directory permissions separately')
        left = safe.attested_fingerprint(source, pair['source_fingerprint'])
        right = safe.attested_fingerprint(keep, pair['retained_fingerprint'])
        if left['st_nlink'] != 1:
            raise ValueError('Source already has shared storage')
        if (left['st_dev'], left['st_ino']) == (right['st_dev'], right['st_ino']):
            raise ValueError('Paths already share an inode')
        if any(left[k] != right[k] for k in ('st_dev', 'st_size', 'sha256', 'st_mode', 'st_uid', 'st_gid')):
            raise ValueError('Bytes, filesystem or permissions differ')
    return root


def execute(plan, journal):
    root = validate(plan)  # Bind complete prior SHA audit before any mutation.
    retained = {}
    for pair in plan['pairs']:
        path = pair['retain']
        if path not in retained:
            actual = safe.fingerprint(location(root, path))
            if actual != pair['retained_fingerprint']:
                raise ValueError('Canonical array changed during final SHA readback')
            retained[path] = actual
    reclaimed = 0
    with safe.open_journal(Path(journal).absolute()) as log:
        safe.append(log, {'event': 'started', 'pairs': len(plan['pairs'])})
        for pair in plan['pairs']:
            source, keep = location(root, pair['source']), location(root, pair['retain'])
            expected = pair['source_fingerprint']
            safe.attested_fingerprint(source, expected)
            safe.attested_fingerprint(keep, retained[pair['retain']])
            temporary = '.sharing-' + uuid.uuid4().hex + '.npz'
            with safe.directory_fd(source.parent) as dst, safe.directory_fd(keep.parent) as src:
                source_fd = os.open(source.name, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dst)
                try:
                    current = os.fstat(source_fd)
                    if any(getattr(current, k) != expected[k] for k in safe.FIELDS):
                        raise ValueError('Source replaced before sharing')
                    safe.append(log, {'event': 'replace_intent', 'source': str(source),
                                      'retain': str(keep), 'temporary': temporary,
                                      'original': expected})
                    os.link(keep.name, temporary, src_dir_fd=src, dst_dir_fd=dst, follow_symlinks=False)
                    staged = os.stat(temporary, dir_fd=dst, follow_symlinks=False)
                    old = retained[pair['retain']]
                    stable = [k for k in safe.FIELDS if k not in ('st_nlink', 'st_ctime_ns')]
                    if any(getattr(staged, k) != old[k] for k in stable) or staged.st_nlink != old['st_nlink'] + 1:
                        raise ValueError('Canonical array changed while linking')
                    current = os.stat(source.name, dir_fd=dst, follow_symlinks=False)
                    if any(getattr(current, k) != expected[k] for k in safe.FIELDS):
                        raise ValueError('Source changed before atomic replacement')
                    os.replace(temporary, source.name, src_dir_fd=dst, dst_dir_fd=dst)
                    os.fsync(dst)
                    if os.fstat(source_fd).st_nlink != 0:
                        raise ValueError('Unexpected surviving source link')
                    linked = os.stat(source.name, dir_fd=dst, follow_symlinks=False)
                    if any(getattr(linked, k) != old[k] for k in stable) or linked.st_nlink != old['st_nlink'] + 1:
                        raise ValueError('Canonical array changed during replacement')
                    retained[pair['retain']] = {
                        **{k: getattr(linked, k) for k in safe.FIELDS}, 'sha256': old['sha256']}
                    reclaimed += expected['st_blocks'] * 512
                    safe.append(log, {'event': 'shared', 'source': str(source), 'retain': str(keep),
                                      'device': staged.st_dev, 'inode': staged.st_ino,
                                      'sha256': old['sha256']})
                finally:
                    os.close(source_fd)
                    # Interrupted plans are not retried blindly. Only our staged
                    # link to the known canonical inode can be removed here.
                    try:
                        info = os.stat(temporary, dir_fd=dst, follow_symlinks=False)
                    except FileNotFoundError:
                        pass
                    else:
                        known = retained[pair['retain']]
                        if (info.st_dev, info.st_ino) == (known['st_dev'], known['st_ino']):
                            os.unlink(temporary, dir_fd=dst)
                            os.fsync(dst)
        for name, expected in retained.items():
            actual = safe.fingerprint(location(root, name))
            if actual['sha256'] != expected['sha256'] or actual['st_size'] != expected['st_size']:
                raise ValueError('Final canonical array readback failed')
        for pair in plan['pairs']:
            if not os.path.samefile(location(root, pair['source']), location(root, pair['retain'])):
                raise ValueError('Historical reference does not share canonical storage')
        safe.append(log, {'event': 'completed', 'pairs': len(plan['pairs']),
                          'reclaimed_allocated_file_bytes': reclaimed})
    return {'shared_references': len(plan['pairs']), 'canonical_files': len(retained),
            'reclaimed_allocated_file_bytes': reclaimed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('plan', type=Path)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expect-plan-sha256')
    parser.add_argument('--journal', type=Path)
    args = parser.parse_args()
    raw = args.plan.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    plan = json.loads(raw)
    if args.apply:
        if digest != args.expect_plan_sha256 or not args.journal:
            parser.error('Apply requires the reviewed SHA and a new journal')
        result = execute(plan, args.journal)
    else:
        validate(plan)
        result = {'preview_only': True, 'pairs': len(plan['pairs'])}
    print(json.dumps({**result, 'plan_sha256': digest}))


if __name__ == '__main__':
    main()
