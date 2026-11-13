"""Relocate a stopped platform instance without rewriting frozen history.

Plan and apply require a stopped service and an independent host process audit.
The old path remains a relative alias for historical absolute references.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3

from scripts.dev import compact_uv_cache as safe


def digest(path):
    return safe.fingerprint(path)['sha256']


def inventory(root, *, attested=None):
    def fail(error):
        raise error
    # os.walk otherwise silently skips unreadable subtrees.
    for _ in os.walk(root, followlinks=False, onerror=fail):
        pass
    return safe.inventory(root, attested=attested)


@contextmanager
def stopped_instance(source):
    """Refuse the running instance's owner lock; host audit is also required."""
    with (source / 'execution-capacity.owner.lock').open('rb') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def databases(root, *, allow_wal=False):
    result = {}
    for path in sorted(root.rglob('*.sqlite3')):
        wal = Path(str(path) + '-wal')
        if not allow_wal and wal.exists() and wal.stat().st_size:
            raise ValueError(f'Uncheckpointed SQLite WAL: {wal}')
        options = '?mode=ro' if allow_wal else '?mode=ro&immutable=1'
        with sqlite3.connect(path.as_uri() + options, uri=True) as db:
            if db.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                raise ValueError(f'SQLite integrity check failed: {path}')
            tables = {}
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
                identifier = '"' + name.replace('"', '""') + '"'
                rows = sorted(json.dumps(row, ensure_ascii=False, default=lambda b: {'blob_hex': b.hex()})
                              for row in db.execute('SELECT * FROM ' + identifier))
                tables[name] = {'rows': len(rows), 'sha256': hashlib.sha256('\n'.join(rows).encode()).hexdigest()}
            result[path.relative_to(root).as_posix()] = {'integrity': 'ok', 'tables': tables}
    return result


def locations(source, target):
    source, target = Path(source).absolute(), Path(target).absolute()
    safe.regular_directory(source)
    safe.regular_directory(target.parent)
    if source == target or target.is_relative_to(source) or source.is_relative_to(target):
        raise ValueError('Source and target must be disjoint')
    if os.path.lexists(target):
        raise FileExistsError(target)
    if source.stat().st_dev != target.parent.stat().st_dev:
        raise ValueError('Only same-filesystem rename is supported')
    return source, target


def make_plan(source, target):
    source, target = locations(source, target)
    with stopped_instance(source):
        database_state = databases(source)
        entries = inventory(source)
    # Relative links to outside the instance would change meaning after a move.
    # Refuse rather than rewriting historical payloads or silently breaking them.
    for entry in entries:
        if entry['kind'] == 'symlink' and not os.path.isabs(entry['target']):
            old = source / entry['path']
            lexical = Path(os.path.normpath(old.parent / entry['target']))
            if not lexical.is_relative_to(source):
                raise ValueError(f'Relative external link needs explicit migration: {old}')
    owner = source / 'resources/.blobs-resource-storage/owner.json'
    if owner.exists():
        blob = source / 'resources/blobs'
        expected = {'device': blob.stat().st_dev, 'inode': blob.stat().st_ino,
                    'database': str(source / 'resources/resources.sqlite3')}
        if owner.is_symlink() or json.loads(owner.read_bytes()) != expected:
            raise ValueError('Unexpected resource storage owner; do not adopt another volume')
    return {'schema_version': 'platform-data-relocation.v1', 'source': str(source),
            'target': str(target), 'root_inode': source.stat().st_ino,
            'root_device': source.stat().st_dev, 'entries': entries, 'databases': database_state}


def rebind_resource_owner(plan, output):
    """Update only the live ownership locator, preserving the same DB and volume."""
    source, target = Path(plan['source']), Path(plan['target'])
    name = 'resources/.blobs-resource-storage/owner.json'
    entries = {row['path']: row for row in plan['entries']}
    if name not in entries:
        return None
    path = target / name
    safe.attested_fingerprint(path, entries[name]['fingerprint'])
    blob = target / 'resources/blobs'
    safe.regular_directory(blob)
    original_blob = entries['resources/blobs']
    if (blob.stat().st_dev, blob.stat().st_ino) != (original_blob['device'], original_blob['inode']):
        raise ValueError('Resource volume identity changed')
    db = target / 'resources/resources.sqlite3'
    # Opening an unchanged database may create WAL sidecars, so verify actual
    # bytes and the original inode here rather than adopting changed contents.
    original_db = entries['resources/resources.sqlite3']['fingerprint']
    if db.stat().st_ino != original_db['st_ino'] or digest(db) != original_db['sha256']:
        raise ValueError('Resource metadata database changed')
    before = path.read_bytes()
    expected = {'device': blob.stat().st_dev, 'inode': blob.stat().st_ino,
                'database': str(source / 'resources/resources.sqlite3')}
    if json.loads(before) != expected:
        raise ValueError('Unexpected resource owner binding')
    after = {**expected, 'database': str(db)}
    with (output / 'resource-owner.before.json').open('xb') as handle:
        handle.write(before)
        handle.flush()
        os.fsync(handle.fileno())
    temp = path.with_name('owner.json.relocation')
    with temp.open('xb') as handle:
        handle.write(json.dumps(after, sort_keys=True, separators=(',', ':')).encode())
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)
    with safe.directory_fd(path.parent) as fd:
        os.fsync(fd)
    return {'path': name, 'before': expected, 'after': after, 'sha256': digest(path)}


def apply(plan, journal_dir):
    if plan['schema_version'] != 'platform-data-relocation.v1':
        raise ValueError('Unexpected plan schema')
    source, target = locations(plan['source'], plan['target'])
    output = Path(journal_dir).absolute()
    safe.regular_directory(output.parent)
    if output.is_relative_to(source) or output.is_relative_to(target):
        raise ValueError('Recovery journal must be outside the instance')
    if (source.stat().st_dev, source.stat().st_ino) != (plan['root_device'], plan['root_inode']):
        raise ValueError('Source directory changed')
    with stopped_instance(source):
        if inventory(source, attested=plan['entries']) != plan['entries']:
            raise ValueError('Instance changed after planning')
        if databases(source) != plan['databases']:
            raise ValueError('Database contents changed after planning')
        output.mkdir()
        with (output / 'operations.jsonl').open('x') as log:
            def record(event, **fields):
                log.write(json.dumps({'event': event, **fields}) + '\n')
                log.flush()
                os.fsync(log.fileno())
            backup = output / 'database-backups'
            backup.mkdir()
            for path in sorted(source.rglob('*.sqlite3')) + [source / 'settings.json']:
                if not path.exists():
                    continue
                copied = backup / path.relative_to(source)
                copied.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, copied)
                if digest(copied) != digest(path):
                    raise ValueError('Recovery copy mismatch')
                with copied.open('rb') as handle:
                    os.fsync(handle.fileno())
                record('recovery_copy', source=str(path), backup=str(copied), sha256=digest(copied))
            record('rename_intent', source=str(source), target=str(target))
            # Linux renameat2(RENAME_NOREPLACE) prevents overwriting a new target.
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
                error = ctypes.get_errno()
                raise OSError(error, os.strerror(error))
            source.symlink_to(os.path.relpath(target, source.parent), target_is_directory=True)
            for parent in [source.parent, target.parent]:
                with safe.directory_fd(parent) as fd:
                    os.fsync(fd)
            actual = inventory(target)
            if actual != plan['entries'] or databases(target) != plan['databases']:
                raise ValueError('Post-move bytes, identities or database records changed')
            if source.resolve(strict=True) != target:
                raise ValueError('Historical alias failed readback')
            record('resource_owner_rebind_intent')
            owner = rebind_resource_owner(plan, output)
            record('resource_owner_rebound', result=owner)
            record('completed', entries=len(actual), databases=plan['databases'],
                   historical_alias=str(source), canonical_data=str(target))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--target', type=Path)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expect-plan-sha256')
    parser.add_argument('--journal', type=Path)
    args = parser.parse_args()
    if args.apply:
        raw = args.plan.read_bytes()
        if not args.journal or hashlib.sha256(raw).hexdigest() != args.expect_plan_sha256:
            parser.error('Apply requires the reviewed plan SHA256 and a new journal directory')
        apply(json.loads(raw), args.journal)
    else:
        if not args.source or not args.target:
            parser.error('Plan requires --source and --target')
        raw = (json.dumps(make_plan(args.source, args.target), indent=2) + '\n').encode()
        with args.plan.open('xb') as handle:
            handle.write(raw)
        print(hashlib.sha256(raw).hexdigest())


if __name__ == '__main__':
    main()
