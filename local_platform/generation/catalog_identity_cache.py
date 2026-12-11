"""Process-local catalog hints; execution validators never import this module.

Only successful identities are reused. Strict lookups hash dependency bytes;
advisory display children use file revisions and never authorize execution.
Worker validators remain independent and fresh at launch.
Unsupported watches fall back to the original reader, without caching its result.
"""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import stat
import threading

from local_platform.native.content import canonical

MAX_WATCH_ENTRIES = 30000
MAX_RAW_BYTES = 4 * 1024**2
_DISPLAY = ContextVar("catalog_display_hints", default=False)


@contextmanager
def display_hints():
    token = _DISPLAY.set(True)
    try:
        yield
    finally:
        _DISPLAY.reset(token)


def share_portable_assets(checks):
    """Reuse a successful explicit root check for a later portable pool read.

    A verified absolute registration already checks the path prefix, tree layout,
    relocation constraints and every byte of the same pinned manifest. The reverse
    is unsafe: a portable read cannot attest to a caller's expected old root.
    """
    for (root, checksum, registered, portable), result in tuple(checks.items()):
        if not portable and (registered is None or registered.is_absolute()):
            checks.setdefault((root, checksum, None, True), result)


class Uncacheable(Exception):
    """A complete bounded watch cannot be established; use the normal reader."""


def _stamp(value):
    return (value.st_dev, value.st_ino, value.st_mode, value.st_size,
            value.st_mtime_ns, value.st_ctime_ns)


def watch(*, trees=(), files=(), raw_files=(), anchors=()):
    """Observe complete trees, explicit resources and every ancestor link chain.

    Ancestor directories bind inode/mode, not unrelated sibling writes. Watched
    tree directories bind their full metadata and sorted names. Explicit resource
    parents also bind names, so additions/renames invalidate their closure.
    """
    records, chains, resolving, directories = {}, set(), set(), {}

    def record(key, value):
        records[key] = value
        if len(records) > MAX_WATCH_ENTRIES:
            raise Uncacheable('catalog watch exceeds entry budget')

    def chain(path, depth=0):
        path = Path(path).absolute()
        if depth > 40 or path in resolving:
            raise Uncacheable('catalog watch has a cyclic link chain')
        if path in chains:
            return
        resolving.add(path)
        try:
            for part in [*reversed(path.parents), path]:
                value = part.lstat()
                if stat.S_ISLNK(value.st_mode):
                    target = os.readlink(part)
                    record('link:' + str(part), [_stamp(value), target])
                    chain(part.parent / target if not os.path.isabs(target) else Path(target), depth + 1)
                elif stat.S_ISDIR(value.st_mode):
                    record('ancestor:' + str(part), [value.st_dev, value.st_ino, value.st_mode])
                elif part != path:
                    raise Uncacheable('catalog watch ancestor is not a directory')
            chains.add(path)
        finally:
            resolving.remove(path)

    def entry(path):
        path = Path(path).absolute()
        chain(path)
        resolved = path.resolve(strict=True)
        chain(resolved)
        value = path.stat()
        if not (stat.S_ISREG(value.st_mode) or stat.S_ISDIR(value.st_mode)):
            raise Uncacheable('catalog watch resource is not a regular file/directory')
        content_sha = None
        if stat.S_ISREG(value.st_mode) and not _DISPLAY.get():
            content = hashlib.sha256()
            with path.open('rb') as stream:
                if _stamp(os.fstat(stream.fileno())) != _stamp(value):
                    raise Uncacheable('catalog resource replaced before reading')
                for block in iter(lambda: stream.read(1024**2), b''):
                    content.update(block)
                if _stamp(os.fstat(stream.fileno())) != _stamp(value):
                    raise Uncacheable('catalog resource changed while reading')
            if _stamp(path.stat()) != _stamp(value):
                raise Uncacheable('catalog resource replaced while reading')
            content_sha = content.hexdigest()
        record('entry:' + str(path), [str(resolved), _stamp(value), content_sha])
        return path, value

    def directory(path):
        path = Path(path).absolute()
        if path in directories:
            return directories[path]
        path, value = entry(path)
        if not stat.S_ISDIR(value.st_mode):
            raise Uncacheable('catalog watch tree is not a directory')
        names = []
        with os.scandir(path) as entries:
            for item in entries:
                names.append(item.name)
                if len(names) + len(records) > MAX_WATCH_ENTRIES:
                    raise Uncacheable('catalog directory exceeds entry budget')
        names.sort()
        record('names:' + str(path), names)
        directories[path] = (path, value, names)
        return directories[path]

    def tree(path, ancestors=frozenset()):
        path, value, names = directory(path)
        inode = (value.st_dev, value.st_ino)
        if inode in ancestors:
            raise Uncacheable('catalog watch directory cycle')
        ancestors = ancestors | {inode}
        for name in names:
            child, child_stat = entry(path / name)
            if stat.S_ISDIR(child_stat.st_mode):
                tree(child, ancestors)

    try:
        for path in anchors:
            entry(path)
        for path in trees:
            tree(path)
        for path in files:
            path, value = entry(path)
            if not stat.S_ISREG(value.st_mode):
                raise Uncacheable('catalog resource must be a file')
            directory(path.parent)
        for path in raw_files:
            path, before = entry(path)
            if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_RAW_BYTES:
                raise Uncacheable('catalog raw metadata exceeds budget')
            with path.open('rb') as stream:
                raw = stream.read(MAX_RAW_BYTES + 1)
            if len(raw) > MAX_RAW_BYTES or _stamp(path.stat()) != _stamp(before):
                raise Uncacheable('catalog raw metadata changed while reading')
            record('raw:' + str(path), hashlib.sha256(raw).hexdigest())
        return hashlib.sha256(canonical(records)).hexdigest()
    except (OSError, RuntimeError, RecursionError) as exc:
        raise Uncacheable(str(exc)) from exc


class IdentityCache:
    def __init__(self, max_entries=256, max_bytes=64 * 1024**2):
        self.max_entries, self.max_bytes = max_entries, max_bytes
        self._guard = threading.Lock()
        self._entries, self._locks = OrderedDict(), {}
        self._bytes, self._epoch = 0, 0

    def clear(self):
        with self._guard:
            self._entries.clear()
            self._bytes = 0
            self._epoch += 1  # An in-flight pre-refresh read cannot repopulate it.

    @contextmanager
    def _singleflight(self, key):
        with self._guard:
            lock, count = self._locks.get(key, (threading.Lock(), 0))
            self._locks[key] = (lock, count + 1)
        try:
            with lock:
                yield
        finally:
            with self._guard:
                _, count = self._locks[key]
                if count == 1:
                    del self._locks[key]
                else:
                    self._locks[key] = (lock, count - 1)

    def _remove(self, key):
        old = self._entries.pop(key, None)
        if old is not None:
            self._bytes -= old[2]

    def read(self, kind, parameters, snapshot, loader, *, validator=None):
        token = None if validator is None else [validator.__module__, validator.__qualname__, id(validator)]
        key = hashlib.sha256(canonical([kind, parameters, token, _DISPLAY.get()])).hexdigest()
        with self._singleflight(key):
            try:
                before = snapshot()
            except Uncacheable:
                with self._guard:
                    self._remove(key)
                return loader()
            with self._guard:
                epoch = self._epoch
                cached = self._entries.get(key)
                if cached is not None and cached[0] == before:
                    self._entries.move_to_end(key)
                    value = deepcopy(cached[1])
                else:
                    self._remove(key)
                    cached = None
            try:
                if cached is None:
                    value = loader()
                after = snapshot()
                if after != before:
                    raise ValueError('Catalog dependencies changed during identity verification')
            except Uncacheable:
                with self._guard:
                    self._remove(key)
                return loader()
            except BaseException:
                with self._guard:
                    self._remove(key)
                raise
            if cached is None:
                # Some native snapshot readers legitimately return infinite
                # joint limits in intermediate metadata. This is only a size
                # estimate; keep the exact Python value, never re-encode it.
                try:
                    size = len(json.dumps(value, ensure_ascii=False).encode()) + len(canonical(parameters))
                except (TypeError, ValueError):
                    return deepcopy(value)  # Unsupported result type: no cache.
                if size <= self.max_bytes:
                    with self._guard:
                        if epoch == self._epoch:
                            self._entries[key] = (before, deepcopy(value), size)
                            self._bytes += size
                            while len(self._entries) > self.max_entries or self._bytes > self.max_bytes:
                                self._remove(next(iter(self._entries)))
            return deepcopy(value)


CACHE = IdentityCache()


def robocasa_source_identity(reader, source_id, runtime_root):
    """Fresh fixed-index bytes without importing Parquet/YAML runtime parsers.

    The existing reader checks the approved index and semantic binding. Its
    stat-keyed hash cache is insufficient for same-tick writes, so independently
    check every indexed source and asset byte against the fixed SHA afterward.
    This result is never cached across catalog requests.
    """
    from . import robocasa_sources as source_module
    from local_platform.data_assets.dataset import read_json
    from local_platform.native.content import digest
    from .source_replay import checked_file
    is_registry = reader.__module__ == 'local_platform.generation.robocasa_registry_sources'
    if is_registry:
        from . import robocasa_registry_sources as source_module
    if reader.__module__ != source_module.__name__:
        return reader(source_id, runtime_root)  # Unknown reader: unchanged behavior.
    root = Path(runtime_root)
    directory = root / '.local-data/source-replay' / source_id
    selected_definition = source_module.definition(source_id)
    registry = (source_module.REGISTRY if is_registry else
                source_module.ROOT / 'config/generation/robocasa-sources.json')
    bootstrap_path = (source_module.BOOTSTRAP_DIRECTORY / selected_definition['bootstrap_manifest']
                      if is_registry else source_module.SEMANTIC_ASSETS)
    semantic_key = 'bootstrap_assets_sha256' if is_registry else 'semantic_assets_sha256'
    metadata_paths = [registry, directory / 'manifest.json', bootstrap_path]

    def metadata():
        values, hashes = [], []
        for path in metadata_paths:
            value = read_json(path)
            with path.open('rb') as stream:
                raw = stream.read(MAX_RAW_BYTES + 1)
            if len(raw) > MAX_RAW_BYTES or json.loads(raw) != value:
                raise ValueError('RoboCasa catalog metadata changed during reading')
            values.append(value)
            hashes.append(hashlib.sha256(raw).hexdigest())
        return values, hashes

    values, before = metadata()
    registry_data, manifest, bootstrap = values
    selected = [s for s in registry_data['sources'] if s['id'] == source_id]
    if len(selected) != 1:
        raise ValueError('Unregistered or repeated RoboCasa catalog source')
    source, index = selected[0], manifest['index']
    if (source != selected_definition or manifest.get('source') != source
            or digest(index) != source['source_index_sha256']
            or before[2] != source[semantic_key] or index[semantic_key] != before[2]):
        raise ValueError('RoboCasa catalog index differs from its fixed binding')
    def source_inventory():
        expected_files = sorted(item['path'] for item in index['files'])
        files = []
        for count, path in enumerate((directory / 'data').rglob('*'), start=1):
            if count > MAX_WATCH_ENTRIES or path.is_symlink():
                raise ValueError('RoboCasa catalog source inventory is linked or exceeds its budget')
            if path.is_file():
                files.append(path.relative_to(directory / 'data').as_posix())
        episode_names = sorted(path.name for path in (directory / 'data/extras').glob('episode_*'))
        if (sorted(files) != expected_files or
                episode_names != sorted(item['key'] for item in index['episodes'])):
            raise ValueError('RoboCasa catalog source inventory differs from the fixed index')

    source_inventory()
    actual = reader(source_id, root)
    if metadata()[1] != before:
        raise ValueError('RoboCasa catalog metadata changed during identity reading')
    for item in index['files']:
        checked_file(directory / 'data' / source_module.relative_path(item['path']), item, fresh=True)
    bindings, resolved_paths = [], []
    for item in index['assets']:
        path = (source_module.resource_path(item['path'], root) if is_registry else
                source_module.asset_path(str(root / item['path']), root))
        if source_module.asset_logical_path(path, root) != item['path']:
            raise ValueError('RoboCasa catalog asset mapping changed')
        resolved = path.resolve(strict=True)
        checked_file(resolved, item, fresh=True)
        if path.resolve(strict=True) != resolved:
            raise ValueError('RoboCasa catalog asset link changed during verification')
        bindings.append({'path': item['path'], 'resolved_path': str(resolved), 'sha256': item['sha256']})
        resolved_paths.append((path, resolved))
    for item in bootstrap['resources']:
        path = source_module.manifest_asset_path(item['path'], root)
        resolved = path.resolve(strict=True)
        checked_file(resolved, item, fresh=True)
        if path.resolve(strict=True) != resolved:
            raise ValueError('RoboCasa catalog bootstrap link changed during verification')
        resolved_paths.append((path, resolved))
    source_inventory()
    # A later file read must not hide a rebind of an earlier resource.
    if any(path.resolve(strict=True) != resolved for path, resolved in resolved_paths):
        raise ValueError('RoboCasa catalog resource link changed during complete verification')
    expected = dict(source=source, directory=str(directory), episodes=index['episodes'],
                    source_index_sha256=digest(index), **{semantic_key: before[2]},
                    asset_bindings_sha256=digest(bindings), manifest_sha256=before[1])
    if metadata()[1] != before or actual != expected:
        raise ValueError('RoboCasa catalog identity differs from freshly verified bytes')
    return actual
