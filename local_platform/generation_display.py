"""Durable advisory recipe display; execution retains GenerationService's checks.

This module lives outside generation/ so display changes do not invalidate the
frozen worker or provider code. Cached availability never authorizes a plan.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import threading
import time
import uuid

from .generation.catalog_snapshot import public_catalog
from .generation.service import GenerationService

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = 'generation-display-cache.v1'
MAX_BYTES = 4 * 1024**2
MAX_BINDING_BYTES = 64 * 1024**2
COVERAGE_FIELDS = frozenset({'benchmark_id', 'total_tasks', 'implemented_script_tasks',
    'validated_script_tasks', 'validated_augmentation_tasks', 'implemented_source_replay_tasks',
    'validated_source_replay_tasks', 'remaining_reason'})


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def projection(value):
    result = public_catalog(value)
    if result['schema_version'] != 'generation-catalog.v1':
        raise ValueError('Invalid catalog display schema')
    if len(result['items']) > 4096 or not isinstance(result['coverage'], list) or len(result['coverage']) > 100:
        raise ValueError('Catalog display exceeds its record budget')
    ids = set()
    for item in result['items']:
        if (not isinstance(item.get('id'), str) or not item['id'] or item['id'] in ids
                or type(item.get('available')) is not bool
                or any(type(v) not in (str, int, bool) for v in item.values())):
            raise ValueError('Invalid catalog display recipe')
        ids.add(item['id'])
    result['coverage'] = [{k: v for k, v in row.items() if k in COVERAGE_FIELDS}
                          for row in result['coverage'] if isinstance(row, dict)]
    if any(type(v) not in (str, int) for row in result['coverage'] for v in row.values()):
        raise ValueError('Invalid catalog display coverage')
    if len(encoded(result)) > MAX_BYTES - 4096:
        raise ValueError('Catalog display exceeds its byte budget')
    return result


def display_context(config, data_root, *, root=ROOT):
    """Hash bounded repository metadata, never native assets/HDF5/interpreters.

    Actual installed package/asset changes are revalidated in the background and
    on the original strict selected execution path, not inferred from this key.
    """
    from .generation import catalog, provider_registry as providers
    root = Path(root)
    paths = {root / 'local_platform/benchmark_catalog.py', root / 'local_platform/generation_display.py',
             root / 'docs/validation/validation-generation-capabilities.json'}
    paths.update((root / 'local_platform/generation').rglob('*.py'))
    paths.update((root / 'config/generation').rglob('*.json'))
    paths.update((root / 'config/runtime-specs').rglob('*.json'))
    for entry in sorted((root / 'local_platform/generation/providers').glob('*.json')):
        registration = providers.registration(entry.stem, root)
        paths.add(entry)
        for source in (*providers.COMMON_SOURCES, *registration['sources']):
            paths.update(providers._files(providers._source(root, source)))
        paths.update(providers._files(providers._module_source(registration['module'], root)))
    hashes, size = {}, 0
    for path in sorted(paths):
        if path.is_symlink() or not path.is_file():
            raise ValueError('Catalog display binding is not a regular repository file')
        with path.open('rb') as stream:
            raw = stream.read(MAX_BINDING_BYTES - size + 1)
        size += len(raw)
        if size > MAX_BINDING_BYTES:
            raise ValueError('Catalog display binding exceeds its byte budget')
        hashes[path.relative_to(root).as_posix()] = hashlib.sha256(raw).hexdigest()
    return {'schema': SCHEMA, 'config': deepcopy(config),
            'runtime_root': str(catalog.runtime_root().resolve()),
            'data_root': str(Path(data_root).absolute()), 'code_and_evidence_sha256': digest(hashes)}


class DisplayStore:
    """One bounded regular JSON file, accessed through no-follow directory FDs."""
    def __init__(self, directory):
        self.directory = Path(directory).absolute()

    @contextmanager
    def _directory(self, *, create=False):
        fd = os.open('/', os.O_RDONLY | os.O_DIRECTORY)
        try:
            parts = self.directory.parts[1:]
            for index, part in enumerate(parts):
                if part in ('.', '..'):
                    raise ValueError('Invalid catalog display directory')
                if create and index == len(parts) - 1:
                    try: os.mkdir(part, mode=0o700, dir_fd=fd)
                    except FileExistsError: pass
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                os.close(fd)
                fd = child
            yield fd
        finally:
            os.close(fd)

    def read(self, key):
        try:
            with self._directory() as directory:
                fd = os.open('last-success.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(fd, 'rb') as stream:
                    metadata = os.fstat(stream.fileno())
                    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_BYTES:
                        return None
                    raw = stream.read(MAX_BYTES + 1)
                if len(raw) > MAX_BYTES:
                    return None
                record = json.loads(raw)
                if (record['schema_version'] != SCHEMA or record['key'] != key
                        or record['sha256'] != digest(record['catalog'])):
                    return None
                checked = datetime.fromisoformat(record['checked_at'])
                if checked.tzinfo is None or checked > datetime.now(timezone.utc):
                    return None
                value = projection(record['catalog'])
                if value != record['catalog']:
                    return None
                return value, record['checked_at']
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return None

    def write(self, key, catalog, checked_at, *, publish=None):
        catalog = projection(catalog)
        record = dict(schema_version=SCHEMA, key=key, checked_at=checked_at,
                      catalog=catalog, sha256=digest(catalog))
        raw = encoded(record)
        if len(raw) > MAX_BYTES:
            raise ValueError('Catalog display file exceeds its byte budget')
        with self._directory(create=True) as directory:
            # Refuse existing links/special files; replacement never writes into them.
            try:
                old = os.stat('last-success.json', dir_fd=directory, follow_symlinks=False)
                if not stat.S_ISREG(old.st_mode):
                    raise ValueError('Catalog display target is not a regular file')
            except FileNotFoundError:
                pass
            name = '.snapshot-' + uuid.uuid4().hex + '.tmp'
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(raw); stream.flush(); os.fsync(stream.fileno())
                def replace():
                    os.replace(name, 'last-success.json', src_dir_fd=directory, dst_dir_fd=directory)
                # Payload preparation and both fsyncs stay outside the display
                # state lock. The caller guards only the atomic publication.
                if publish is None:
                    replace()
                    published = True
                else:
                    published = publish(replace)
                if published:
                    os.fsync(directory)
            finally:
                try: os.unlink(name, dir_fd=directory)
                except FileNotFoundError: pass


class DurableCatalogDisplay:
    def __init__(self, loader, context, directory, *, ttl_seconds=60., clock=time.monotonic):
        self._loader, self._context = loader, context
        self._store = DisplayStore(directory)
        self._ttl, self._clock = ttl_seconds, clock
        self._lock = threading.Lock()
        self._key = self._value = self._checked_at = self._last_attempt = None
        self._error = self._storage_error = None
        self._epoch = 0
        self._restoring = None
        self._closed = self._running = self._cached = False

    def _reset(self, key):
        self._epoch += 1
        self._key = key
        self._value = self._checked_at = self._last_attempt = None
        self._error = self._storage_error = None
        self._cached = False
        self._restoring = None

    def invalidate(self):
        with self._lock:
            self._reset(None)

    def _snapshot(self):
        """Caller holds _lock; this method performs no storage or context I/O."""
        expired = self._last_attempt is None or self._clock() - self._last_attempt >= self._ttl
        result = deepcopy(self._value) if self._value is not None else {
            'schema_version': 'generation-catalog.v1', 'items': [], 'coverage': []}
        message = '生成能力目录服务已停止' if self._closed else self._error
        refreshing = (self._running or self._restoring is not None) and not self._closed
        result['catalog_status'] = {
            'state': 'error' if message else 'ready' if self._value is not None else 'loading',
            'checked_at': self._checked_at, 'error': message,
            'refreshing': refreshing, 'cached': self._cached,
            'stale': self._cached or expired or bool(message) or refreshing,
            'storage_error': self._storage_error,
        }
        return result

    def read(self, *, refresh=False):
        # Context remains exact and synchronous. Only one caller restores a new
        # key; concurrent reads can report loading without waiting for its disk.
        for _ in range(3):
            with self._lock:
                if self._closed:
                    return self._snapshot()
                observed_epoch = self._epoch
            try:
                context = self._context()
                key, error = digest(context), None
            except Exception as exc:
                context, key, error = None, None, str(exc)[:1000] or type(exc).__name__
            restore = None
            with self._lock:
                if self._closed:
                    return self._snapshot()
                if observed_epoch != self._epoch:
                    continue
                if error:
                    self._reset(None)
                    self._error = error
                elif self._key != key:
                    self._reset(key)
                    restore = self._restoring = (self._epoch, key)
                epoch = self._epoch
            if restore is not None:
                saved = self._store.read(key)
                with self._lock:
                    if self._closed:
                        return self._snapshot()
                    if self._restoring != restore or self._epoch != epoch:
                        continue
                    self._restoring = None
                    if saved is not None:
                        self._value, self._checked_at = saved
                        self._cached = True
            with self._lock:
                if self._closed:
                    return self._snapshot()
                if self._epoch != epoch:
                    continue
                expired = self._last_attempt is None or self._clock() - self._last_attempt >= self._ttl
                if (not error and not self._running and self._restoring is None
                        and (refresh or expired)):
                    self._running = True
                    self._last_attempt = self._clock()
                    self._error = None
                    try:
                        threading.Thread(target=self._refresh, args=(epoch, key, context),
                                         daemon=True, name='generation-catalog-display').start()
                    except RuntimeError as exc:
                        self._running, self._error = False, str(exc)
                return self._snapshot()
        return {'schema_version': 'generation-catalog.v1', 'items': [], 'coverage': [],
                'catalog_status': {'state': 'error', 'checked_at': None, 'error': '目录配置正在变化，请重试',
                    'refreshing': False, 'cached': False, 'stale': True, 'storage_error': None}}

    def _matches(self, epoch, key):
        return not self._closed and epoch == self._epoch and key == self._key

    def _refresh(self, epoch, key, context):
        try:
            value, error = projection(self._loader(deepcopy(context['config']))), None
        except BaseException as exc:
            value, error = None, str(exc)[:1000] or type(exc).__name__
        try:
            matches = digest(self._context()) == key
        except Exception:
            matches = False
        with self._lock:
            if not self._matches(epoch, key) or not matches:
                self._running = False
                return
            self._last_attempt = self._clock()
            self._error = error
            if error is not None:
                self._running = False
                return
            self._value, self._cached = value, False
            self._checked_at = checked_at = datetime.now(timezone.utc).isoformat()
            self._storage_error = None

        def publish(replace):
            # Recheck after potentially slow preparation/fsync. Invalidation or
            # close wins over an old writer, including a same-key A→B→A change.
            try:
                current = digest(self._context()) == key
            except Exception:
                current = False
            with self._lock:
                if not current or not self._matches(epoch, key):
                    return False
                replace()
                return True

        try:
            self._store.write(key, value, checked_at, publish=publish)
        except (OSError, ValueError) as exc:
            with self._lock:
                if self._matches(epoch, key):
                    self._storage_error = str(exc)[:1000]
        finally:
            with self._lock:
                # Keep one worker through persistence; a new key will start its
                # own refresh on the next read after this worker exits.
                self._running = False

    def close(self):
        with self._lock:
            self._closed = True
            self._epoch += 1
            self._restoring = None


class DisplayGenerationService(GenerationService):
    """Override presentation/lifecycle only; strict generation methods inherited."""
    def __init__(self, manager, recipe_catalog, *, recipe_resolver=None, display_loader=None):
        super().__init__(manager, recipe_catalog, recipe_resolver=recipe_resolver)
        self.display = DurableCatalogDisplay(
            display_loader or (lambda config: self.catalog()),
            lambda: display_context(manager.config(), manager.directory),
            Path(manager.directory) / 'catalog-display')

    def catalog_snapshot(self, *, refresh=False):
        return self.display.read(refresh=refresh)

    def close(self):
        self.display.close()
        super().close()
