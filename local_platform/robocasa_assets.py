"""Complete, pinned RoboCasa / robosuite assets shared by evaluation and synthesis.

The manifest records the existing installation; it never copies or changes assets.
A manifest-only read is explicitly not proof of the current asset bytes. Fresh
verification hashes every native file, with stable tree / link snapshots around it.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

from .evaluation_protocols import digest


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


SCHEMA = 'robocasa-mimicgen-assets.v1'
MANIFEST = '.local-data/generation-inputs/robocasa-mimicgen/assets-manifest.json'
TREES = {
    'robocasa': '.runtimes/sources/robocasa-source/robocasa/models/assets',
    'robosuite': '.runtimes/sources/robocasa-robosuite-source/robosuite/models/assets',
}
MAX_MANIFEST_BYTES = 128 * 1024**2


def _stamp(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def _ignored(name):
    return name == '__pycache__' or name.endswith('.pyc')


def _snapshot(root):
    trees, files, links, stamps = {}, [], [], {}

    def visit(tree, base, path, ancestors):
        relative = path.relative_to(base).as_posix()
        try:
            initial = path.lstat()
            resolved = path.resolve(strict=True)
            value = path.stat()
        except (OSError, RuntimeError) as exc:
            raise ValueError(f'Broken or cyclic asset path: {path}') from exc
        if stat.S_ISLNK(initial.st_mode):
            links.append(dict(tree=tree, relative_path=relative,
                              target=os.readlink(path), resolved_path=str(resolved)))
        if stat.S_ISDIR(value.st_mode):
            inode = (value.st_dev, value.st_ino)
            if inode in ancestors:
                raise ValueError(f'Cyclic asset directory link: {path}')
            for child in sorted(path.iterdir(), key=lambda item: item.name):
                if not _ignored(child.name):
                    visit(tree, base, child, ancestors | {inode})
        elif stat.S_ISREG(value.st_mode):
            key = tree + '/' + relative
            files.append(dict(tree=tree, relative_path=relative,
                              resolved_path=str(resolved), size_bytes=value.st_size))
            stamps[key] = _stamp(value)
        else:
            raise ValueError(f'Asset is not a regular file or directory: {path}')

    for tree, relative in TREES.items():
        base = root / relative
        try:
            resolved = base.resolve(strict=True)
            if not base.is_dir():
                raise ValueError(f'Asset tree is not a directory: {base}')
        except (OSError, RuntimeError) as exc:
            raise ValueError(f'Missing or cyclic asset tree: {base}') from exc
        trees[tree] = dict(relative_path=relative, path=str(base), resolved_path=str(resolved))
        # Bind links above each tree as well as those visited below its root.
        for parent in reversed(base.parents):
            if parent.is_symlink():
                links.append(dict(tree=tree, ancestor_path=str(parent),
                                  target=os.readlink(parent), resolved_path=str(parent.resolve(strict=True))))
        visit(tree, base, base, frozenset())
    files.sort(key=lambda row: (row['tree'], row['relative_path']))
    links.sort(key=lambda row: (row['tree'], row.get('relative_path', ''), row.get('ancestor_path', '')))
    if any(not any(row['tree'] == tree for row in files) for tree in TREES):
        raise ValueError('Each native asset tree must contain files')
    return dict(trees=trees, files=files, links=links), stamps


def _hash_file(root, row, stamp):
    path = root / TREES[row['tree']] / row['relative_path']
    if str(path.resolve(strict=True)) != row['resolved_path'] or _stamp(path.stat()) != stamp:
        raise ValueError(f'Asset changed before hashing: {path}')
    result = hashlib.sha256()
    with path.open('rb') as stream:
        if _stamp(os.fstat(stream.fileno())) != stamp:
            raise ValueError(f'Asset replaced before hashing: {path}')
        for block in iter(lambda: stream.read(1024**2), b''):
            result.update(block)
        if _stamp(os.fstat(stream.fileno())) != stamp:
            raise ValueError(f'Asset changed while hashing: {path}')
    if _stamp(path.stat()) != stamp or str(path.resolve(strict=True)) != row['resolved_path']:
        raise ValueError(f'Asset replaced while hashing: {path}')
    return result.hexdigest()


def _collect(root, *, workers, expected=None):
    if type(workers) is not int or not 1 <= workers <= 4:
        raise ValueError('Asset hashing requires between one and four workers')
    before, stamps = _snapshot(root)
    if expected is not None:
        structure = dict(trees=expected['trees'], links=expected['links'],
                         files=[{k: v for k, v in row.items() if k != 'sha256'} for row in expected['files']])
        if before != structure:
            raise ValueError('Native asset leaf set, tree binding, or link target changed')
    def hashed(row):
        checksum = _hash_file(root, row, stamps[row['tree'] + '/' + row['relative_path']])
        return dict(row, sha256=checksum)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        rows = list(executor.map(hashed, before['files']))
    after, after_stamps = _snapshot(root)
    if before != after or stamps != after_stamps:
        raise ValueError('Native asset tree changed during complete hashing')
    if expected is not None and rows != expected['files']:
        raise ValueError('Native asset content SHA256 changed')
    return dict(before, files=rows)


def _content_digest(rows):
    return digest([{key: row[key] for key in ('tree', 'relative_path', 'size_bytes', 'sha256')}
                   for row in rows])


def _manifest_path(root):
    path = root / MANIFEST
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != root and root in parent.parents):
        raise ValueError('Asset manifest path must not traverse symlinks')
    return path


def _summary(root, payload, checksum, *, fresh):
    return dict(manifest_path=str(root / MANIFEST), manifest_sha256=checksum,
                trees=payload['trees'], file_count=payload['file_count'],
                size_bytes=payload['size_bytes'], content_digest=payload['content_digest'],
                assets_verified=fresh)


def prepare_manifest(runtime_root, *, workers=4):
    """Read all existing asset bytes once and create a new manifest, never replace it."""
    root = Path(runtime_root).resolve(strict=True)
    path = _manifest_path(root)
    if path.exists():
        raise FileExistsError(f'Asset manifest already exists: {path}')
    collected = _collect(root, workers=workers)
    payload = dict(schema_version=SCHEMA, **collected,
                   file_count=len(collected['files']),
                   size_bytes=sum(row['size_bytes'] for row in collected['files']),
                   content_digest=_content_digest(collected['files']),
                   ignored_names=['__pycache__', '*.pyc'])
    raw = canonical(payload)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError('Native asset manifest exceeds its size limit')
    path.parent.mkdir(parents=True, exist_ok=True)
    _manifest_path(root)
    # Exclusive creation also rejects a competing preparer; assets are read-only.
    with path.open('xb') as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return _summary(root, payload, hashlib.sha256(raw).hexdigest(), fresh=True)


def _read_manifest(root, expected_manifest_sha256, registered_root=None, *, portable=False):
    if not isinstance(expected_manifest_sha256, str) or not re.fullmatch(r'[0-9a-f]{64}', expected_manifest_sha256):
        raise ValueError('A pinned native asset manifest SHA256 is required')
    path = _manifest_path(root)
    with path.open('rb') as stream:
        before = _stamp(os.fstat(stream.fileno()))
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
        after = _stamp(os.fstat(stream.fileno()))
    if (len(raw) > MAX_MANIFEST_BYTES or before != after or _stamp(path.stat()) != after
            or hashlib.sha256(raw).hexdigest() != expected_manifest_sha256):
        raise ValueError('Native asset manifest differs from its pinned SHA256')
    payload = json.loads(raw)
    if (not isinstance(payload, dict) or payload.get('schema_version') != SCHEMA
            or payload.get('ignored_names') != ['__pycache__', '*.pyc']
            or not isinstance(payload.get('files'), list) or not payload['files']
            or not isinstance(payload.get('links'), list)
            or not isinstance(payload.get('trees'), dict) or set(payload['trees']) != set(TREES)):
        raise ValueError('Invalid native asset manifest schema')
    recorded = root if registered_root is None else registered_root
    if portable:
        # Only the already authenticated, link-free manifest can supply the original prefix.
        relative = Path(TREES["robocasa"])
        original = Path(payload["trees"]["robocasa"]["path"])
        if not original.is_absolute() or original.parts[-len(relative.parts):] != relative.parts:
            raise ValueError("Registered RoboCasa asset path differs from its frozen layout")
        recorded = original.parents[len(relative.parts) - 1]
    relocated = recorded != root
    if relocated and payload["links"]:
        raise ValueError("A relocated asset package requires ordinary, link-free registered trees")
    for tree, relative in TREES.items():
        binding = payload['trees'][tree]
        if (not isinstance(binding, dict) or set(binding) != {'relative_path', 'path', 'resolved_path'}
                or binding['relative_path'] != relative or binding['path'] != str(recorded / relative)
                or not isinstance(binding['resolved_path'], str) or not Path(binding['resolved_path']).is_absolute()):
            raise ValueError('Native asset manifest tree binding differs')
        if relocated:
            if binding['resolved_path'] != binding['path']:
                raise ValueError('Relocated native tree escapes its originally registered path')
            binding['path'] = binding['resolved_path'] = str(root / relative)
    keys = []
    for row in payload['files']:
        if not isinstance(row, dict) or set(row) != {'tree', 'relative_path', 'resolved_path', 'size_bytes', 'sha256'}:
            raise ValueError('Invalid native asset manifest file entry')
        relative = row['relative_path']
        if (row['tree'] not in TREES or not isinstance(relative, str) or '\\' in relative
                or PurePosixPath(relative).is_absolute() or any(part in {'', '.', '..'} for part in relative.split('/'))
                or any(_ignored(part) for part in relative.split('/'))
                or not isinstance(row['resolved_path'], str) or not Path(row['resolved_path']).is_absolute()
                or type(row['size_bytes']) is not int or row['size_bytes'] < 0
                or not isinstance(row['sha256'], str) or not re.fullmatch(r'[0-9a-f]{64}', row['sha256'])):
            raise ValueError('Invalid native asset manifest file binding')
        if relocated:
            logical = Path(TREES[row['tree']]) / relative
            if row['resolved_path'] != str(recorded / logical):
                raise ValueError('Relocated native file escapes its originally registered path')
            row['resolved_path'] = str(root / logical)
        keys.append((row['tree'], relative))
    if (keys != sorted(set(keys)) or {key[0] for key in keys} != set(TREES)
            or payload.get('file_count') != len(keys)
            or payload.get('size_bytes') != sum(row['size_bytes'] for row in payload['files'])
            or payload.get('content_digest') != _content_digest(payload['files'])):
        raise ValueError('Native asset manifest totals or content digest differ')
    canonical(payload)
    return payload


_catalog_checks = ContextVar("robocasa_catalog_asset_checks", default=None)


@contextmanager
def catalog_asset_checks():
    """Share a verified asset snapshot across recipes in a single catalog response."""
    token = _catalog_checks.set({})
    try:
        yield
    finally:
        _catalog_checks.reset(token)


def identity(runtime_root, *, expected_manifest_sha256, fresh=True, workers=4, registered_root=None, portable=False):
    """Return compact identity; fresh=False verifies only the manifest, never assets."""
    if type(fresh) is not bool:
        raise ValueError('fresh must be a boolean')
    root = Path(runtime_root).resolve(strict=True)
    checks = _catalog_checks.get() if fresh else None
    key = (root, expected_manifest_sha256, registered_root, portable)
    if checks is not None and key in checks:
        return deepcopy(checks[key])
    payload = _read_manifest(root, expected_manifest_sha256, registered_root, portable=portable)
    if fresh:
        _collect(root, workers=workers, expected=payload)
        # The small pinned manifest must still be the same after the long asset read.
        _read_manifest(root, expected_manifest_sha256, registered_root, portable=portable)
    result = _summary(root, payload, expected_manifest_sha256, fresh=fresh)
    if checks is not None:
        checks[key] = deepcopy(result)
    return result
