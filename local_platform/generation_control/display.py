"""Durable advisory recipe display; execution retains GenerationService's checks.

This module lives outside generation/ so display changes do not invalidate the
frozen worker or provider code. Cached availability never authorizes a plan.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
import selectors
import signal
import subprocess
import sys
from pathlib import Path
import stat
import threading
import time
import uuid

# A fixed absolute script entry preserves the parent's cwd (relative runtime
# settings) while importing this exact checkout, not a different cwd checkout.
if __name__ == '__main__' and not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = 'local_platform.generation_control'

from local_platform.native.environment import allowed_environment
from local_platform.native.file_changes import FileChanges
from local_platform.execution_errors import AttemptFenced
from local_platform.read_cache import ReadCache, file_stamp
from local_platform.generation.catalog import get_catalog as _native_catalog_loader
from local_platform.generation.catalog_snapshot import public_catalog
from local_platform.generation_control.service import GenerationService
from local_platform.generation_control.cluster_catalog import ClusterCatalogReader, EVIDENCE_UNAVAILABLE

ROOT = Path(__file__).resolve().parents[2]
SCHEMA = 'generation-display-cache.v1'
MAX_BYTES = 4 * 1024**2
# The persisted envelope also holds one small evidence digest per recipe.
MAX_STORE_BYTES = MAX_BYTES + 1024**2
MAX_BINDING_BYTES = 128 * 1024**2
_GATE_BINDINGS = ReadCache(max_entries=8, max_loaders=None)
SCAN_PROTOCOL = 'generation-display-scan.v1'
STRICT_SCAN_PROTOCOL = 'generation-strict-scan.v1'
MAX_STRICT_SCAN_BYTES = 16 * 1024**2
MAX_SCAN_INPUT = 64 * 1024
MAX_SCAN_STDERR = 64 * 1024
SCAN_TIMEOUT_SECONDS = 900.
DISPLAY_SCAN_TIMEOUT_SECONDS = 1800.
# Catalog scans are control-plane reads outside the execution resource pool:
# strict scans run during plan verification inside leased jobs, so a scan lease
# could deadlock a full pool. Background display scans yield CPU instead.
DISPLAY_SCAN_NICENESS = 10
SCAN_TERMINATE_SECONDS = 1.
SCAN_REAP_SECONDS = 5.
COVERAGE_FIELDS = frozenset({'benchmark_id', 'total_tasks', 'implemented_script_tasks',
    'validated_script_tasks', 'implemented_policy_tasks', 'validated_policy_tasks',
    'validated_augmentation_tasks', 'implemented_source_replay_tasks',
    'validated_source_replay_tasks', 'remaining_reason'})


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
                      allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def _recipe_display_value(key, value):
    if type(value) in (str, int, bool):
        return True
    # MultiAgent recipes keep each real robot UID, including repeated instances.
    return (key == 'robot_id' and type(value) is list and 1 <= len(value) <= 16
            and all(type(uid) is str and 1 <= len(uid) <= 128 for uid in value))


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
                or any(not _recipe_display_value(k, v) for k, v in item.items())):
            raise ValueError('Invalid catalog display recipe')
        ids.add(item['id'])
    result['coverage'] = [{k: v for k, v in row.items() if k in COVERAGE_FIELDS}
                          for row in result['coverage'] if isinstance(row, dict)]
    if any(type(v) not in (str, int) for row in result['coverage'] for v in row.values()):
        raise ValueError('Invalid catalog display coverage')
    if len(encoded(result)) > MAX_BYTES - 4096:
        raise ValueError('Catalog display exceeds its byte budget')
    return result


def strict_catalog(value):
    """Validate the raw transport shape without projecting away execution fields."""
    if (not isinstance(value, dict) or value.get('schema_version') != 'generation-catalog.v1'
            or not isinstance(value.get('items'), list) or len(value['items']) > 4096
            or not isinstance(value.get('coverage'), list) or len(value['coverage']) > 100):
        raise ValueError('Invalid strict catalog response')
    ids = set()
    for item in value['items']:
        if (not isinstance(item, dict) or not isinstance(item.get('id'), str)
                or not item['id'] or item['id'] in ids or type(item.get('available')) is not bool):
            raise ValueError('Invalid strict catalog recipe')
        ids.add(item['id'])
    if any(not isinstance(row, dict) for row in value['coverage']):
        raise ValueError('Invalid strict catalog coverage')
    return value


def _binding_bytes(path, stamp):
    with path.open('rb') as stream:
        raw = stream.read(stamp[2] + 1)
    if len(raw) != stamp[2] or path.is_symlink() or file_stamp(path) != stamp:
        raise ValueError('Catalog display binding changed during reading')
    return raw


def _gate_bindings(raw, checksum):
    from local_platform.generation.native_validation import index_name
    try:
        gate = json.loads(raw)
    except ValueError:
        gate = None
    if (isinstance(gate, dict) and gate.get('schema_version') == 'generation-capability-evidence.v1'
            and isinstance(gate.get('recipes'), dict)):
        header = {k: v for k, v in gate.items() if k != 'recipes'}
        return digest(header), {index_name(key): digest(value) for key, value in gate['recipes'].items()}
    return checksum, {}


def _renderer_binding():
    # Mesa selection and the loader path are part of the frozen execution.
    # Bind their settings without probing a renderer or persisting host paths.
    return digest({key: os.environ.get(key) for key in (
        'LD_LIBRARY_PATH', 'SIM_PLATFORM_MESA_VENDOR_JSON', 'SIM_PLATFORM_EGL_LIBRARY',
        'SIM_PLATFORM_MESA_EGL_LIBRARY', 'SIM_PLATFORM_MESA_DRI_LIBRARY')})


def display_context(config, data_root, *, root=ROOT):
    """Hash bounded repository metadata, never native assets/HDF5/interpreters.

    Actual installed package/asset changes are revalidated in the background and
    on the original strict selected execution path, not inferred from this key.
    """
    from local_platform.generation import catalog, provider_registry as providers
    root = Path(root)
    paths = {root / 'local_platform/benchmarks/catalog.py', root / 'local_platform/generation_control/display.py',
             root / 'local_platform/read_cache.py', root / 'local_platform/native/file_changes.py',
             root / 'config/generation/capability-gate.json'}
    paths.update((root / 'local_platform/generation').rglob('*.py'))
    paths.update((root / 'config/generation').rglob('*.json'))
    paths.update((root / 'config/runtime-specs').rglob('*.json'))
    for entry in sorted((root / 'local_platform/generation/providers').glob('*.json')):
        registration = providers.registration(entry.stem, root)
        paths.add(entry)
        for source in (*providers.COMMON_SOURCES, *registration['sources']):
            paths.update(providers._files(providers._source(root, source)))
        paths.update(providers._files(providers._module_source(registration['module'], root)))
    hashes, size = {'<software-renderer>': _renderer_binding()}, 0
    gate = root / 'config/generation/capability-gate.json'
    for path in sorted(paths):
        if path.is_symlink() or not path.is_file():
            raise ValueError('Catalog display binding is not a regular repository file')
        stamp = file_stamp(path)
        size += stamp[2]
        if size > MAX_BINDING_BYTES:
            raise ValueError('Catalog display binding exceeds its byte budget')
        name = path.relative_to(root).as_posix()
        raw = _binding_bytes(path, stamp)
        checksum = hashlib.sha256(raw).hexdigest()
        if path == gate:
            hashes[name], gate_recipes = _GATE_BINDINGS.get(checksum, lambda: _gate_bindings(raw, checksum))
        else:
            hashes[name] = checksum
    from local_platform.generation.native_validation import evidence_context
    return {'schema': SCHEMA, 'config': deepcopy(config),
            'runtime_root': str(catalog.runtime_root().resolve()),
            'data_root': str(Path(data_root).absolute()), 'code_sha256': digest(hashes),
            # Local indices (including broken records) take precedence over the checked-in gate.
            'recipe_evidence': {**gate_recipes, **evidence_context(data_root)}}


def _scan_context(context):
    # The child reconstructs the receipt map locally and verifies the full key.
    # Keep even a catalog with thousands of receipts within the request budget.
    return {key: value for key, value in context.items() if key != 'recipe_evidence'}


def _strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate display protocol key')
            result[key] = value
        return result
    def constant(value):
        raise ValueError('Nonfinite display protocol number')
    return json.loads(raw, object_pairs_hook=pairs, parse_constant=constant)


def _unreaped_exit(process):
    """Observe exit without releasing its PID/PGID identity before group cleanup."""
    result = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    if result is None:
        return None
    return result.si_status if result.si_code == os.CLD_EXITED else -result.si_status


def _scan_group_alive(pgid):
    """Linux process-group readback while its unreaped leader pins the PGID."""
    for entry in os.scandir('/proc'):
        if not entry.name.isdigit():
            continue
        try:
            raw = Path(entry.path, 'stat').read_text()
        except (FileNotFoundError, ProcessLookupError):
            continue
        # A process name may contain spaces/parentheses. Permission and other
        # observation errors propagate: never claim an unobserved group exit.
        fields = raw[raw.rfind(')') + 2:].split()
        if int(fields[2]) == pgid and fields[0] not in {'Z', 'X'}:
            return True
    return False


def _terminate_scan(process):
    # No poll()/wait() precedes group signalling. The unreaped child prevents
    # its PID from being reused for somebody else's process group.
    if process.returncode is not None:
        return
    # A changed SIGCHLD disposition or an unexpected external reaper must not
    # turn a stale Popen PID into authority to signal an unrelated group.
    _unreaped_exit(process)
    def send(sig):
        try:
            os.killpg(process.pid, sig)
        except ProcessLookupError:
            pass
    failure = None
    try:
        send(signal.SIGTERM)
        end = time.monotonic() + SCAN_TERMINATE_SECONDS
        while _unreaped_exit(process) is None and time.monotonic() < end:
            time.sleep(.02)
    except BaseException as exc:
        failure = exc
    finally:
        # Even a successfully exited leader may have a metadata probe left in
        # its group. Kill that group before reaping the still-owned leader.
        try:
            send(signal.SIGKILL)
        except BaseException as exc:
            failure = exc
        finally:
            end = time.monotonic() + SCAN_REAP_SECONDS
            try:
                while _scan_group_alive(process.pid):
                    if time.monotonic() >= end:
                        raise RuntimeError('Catalog scan group still active after kill')
                    time.sleep(.02)
            finally:
                process.wait(timeout=max(.05, end - time.monotonic()))
    if failure is not None:
        raise RuntimeError('Catalog scan group cleanup failed') from failure


class CatalogProcessLoader:
    """One bounded, cancellable catalog scan; never generation execution IPC.

    A new interpreter deliberately loses cross-refresh identity/parse caches.
    Every scan still runs the original fresh catalog checks. Catalog metadata
    subprocesses inherit this dedicated process group and are cleaned up too.
    """
    def __init__(self, *, timeout_seconds=SCAN_TIMEOUT_SECONDS, strict=False):
        self._protocol = STRICT_SCAN_PROTOCOL if strict else SCAN_PROTOCOL
        self._timeout = timeout_seconds
        self._lock = threading.Lock()
        self._closed = self._active = False
        self._cleanup_error = None
        self._cancel = threading.Event()
        self._finished = threading.Event()
        self._finished.set()

    def _command(self):
        # No executable, module or arbitrary code arrives through the request.
        return [sys.executable, '-B', str(Path(__file__).resolve()), '--catalog-worker']

    def load(self, context, key, *, recipe_indices=None):
        message = {'protocol': self._protocol, 'key': key, 'context': _scan_context(context)}
        if recipe_indices is not None:
            message['recipe_indices'] = recipe_indices
        request = encoded(message)
        limit = MAX_STRICT_SCAN_BYTES if self._protocol == STRICT_SCAN_PROTOCOL else MAX_BYTES
        if len(request) > MAX_SCAN_INPUT:
            raise ValueError('Catalog scan input exceeds its byte budget')
        if key != digest(context):
            raise ValueError('Catalog scan context does not match its key')
        with self._lock:
            if self._closed:
                raise RuntimeError('Catalog scan loader is closed')
            if self._active:
                raise RuntimeError('Catalog scan already running')
            self._active = True
            self._finished.clear()
        process = None
        try:
            env = allowed_environment()
            env.update(PYTHONDONTWRITEBYTECODE='1', GIT_OPTIONAL_LOCKS='0')
            # Keep the raw runtime-root environment (including unset/relative/
            # symlink spelling) and cwd: catalog execution identities use it.
            # The normalized context is a display binding, not a replacement.
            with self._lock:
                if self._closed:
                    raise RuntimeError('Catalog scan loader is closed')
                process = subprocess.Popen(self._command(), stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                    cwd=os.getcwd(), start_new_session=True, bufsize=0)
                if self._protocol == SCAN_PROTOCOL:
                    # Its metadata probes inherit the lower priority. Strict scans
                    # gate plan verification and keep the control plane's priority.
                    niceness = min(19, os.getpriority(os.PRIO_PROCESS, 0) + DISPLAY_SCAN_NICENESS)
                    try:
                        os.setpriority(os.PRIO_PROCESS, process.pid, niceness)
                    except ProcessLookupError:
                        pass  # Already exited; the pipe loop reports its result.
            output, errors = bytearray(), bytearray()
            offset = 0
            deadline = time.monotonic() + self._timeout
            with selectors.DefaultSelector() as selector:
                for pipe, event, name in ((process.stdin, selectors.EVENT_WRITE, 'stdin'),
                        (process.stdout, selectors.EVENT_READ, 'stdout'),
                        (process.stderr, selectors.EVENT_READ, 'stderr')):
                    os.set_blocking(pipe.fileno(), False)
                    selector.register(pipe, event, name)
                while True:
                    if self._cancel.is_set():
                        raise RuntimeError('Catalog scan cancelled')
                    if time.monotonic() >= deadline:
                        raise TimeoutError('Catalog display scan timed out')
                    exited = _unreaped_exit(process)
                    events = selector.select(0 if exited is not None else .05)
                    for selected, _ in events:
                        pipe, name = selected.fileobj, selected.data
                        if name == 'stdin':
                            try:
                                offset += os.write(pipe.fileno(), request[offset:offset+8192])
                            except BrokenPipeError:
                                offset = len(request)
                            if offset == len(request):
                                selector.unregister(pipe); pipe.close()
                        else:
                            block = os.read(pipe.fileno(), 65536)
                            if not block:
                                selector.unregister(pipe); pipe.close()
                                continue
                            buffer, budget = (output, limit) if name == 'stdout' else (errors, MAX_SCAN_STDERR)
                            if len(buffer) + len(block) > budget:
                                raise ValueError('Catalog scan ' + name + ' exceeds its byte budget')
                            buffer.extend(block)
                    # Drain bytes already written, but do not wait indefinitely
                    # for a grandchild holding a pipe after its leader exits.
                    if exited is not None and not events:
                        if exited != 0:
                            detail = errors.decode('utf-8', errors='replace')[-1000:]
                            raise RuntimeError(f'Catalog display scan exited {exited}: {detail}')
                        break
            response = _strict_json(output)
            if (not isinstance(response, dict) or set(response) != {'protocol','key','catalog'}
                    or response['protocol'] != self._protocol or response['key'] != key):
                raise ValueError('Invalid catalog scan response binding')
            if self._protocol == STRICT_SCAN_PROTOCOL:
                return strict_catalog(response['catalog'])
            value = projection(response['catalog'])
            if value != response['catalog']:
                raise ValueError('Catalog scan returned nonpublic fields')
            return value
        finally:
            try:
                if process is not None:
                    try:
                        _terminate_scan(process)
                    except BaseException as exc:
                        with self._lock:
                            self._closed = True
                            self._cleanup_error = str(exc) or type(exc).__name__
                        raise
                    finally:
                        for pipe in (process.stdin, process.stdout, process.stderr):
                            if pipe is not None:
                                pipe.close()
            finally:
                with self._lock:
                    self._active = False
                    self._finished.set()

    def stop(self):
        with self._lock:
            self._closed = True
            self._cancel.set()

    def close(self):
        self.stop()
        # Only the owner thread signals/reaps its child. Concurrent close calls
        # cannot race killpg against a reaped/reused PID.
        if not self._finished.wait(SCAN_TERMINATE_SECONDS + SCAN_REAP_SECONDS + 2):
            raise RuntimeError('Catalog scan cleanup did not finish')
        with self._lock:
            if self._cleanup_error:
                raise RuntimeError(self._cleanup_error)


@contextmanager
def _advisory_mimicgen_assets():
    """Share verified assets only inside one advisory catalog child.

    Each root/manifest gets one byte check per explicit refresh. A final tree
    snapshot and filesystem events detect changes before publication.
    Strict catalog children and selected execution never enter this scope.
    """
    from local_platform import robocasa_assets as assets
    from local_platform.generation.catalog_identity_cache import share_portable_assets
    original, entries, snapshots = assets.identity, {}, {}
    changes = FileChanges()

    def identity(runtime_root, *, expected_manifest_sha256, fresh=True, workers=4,
                 registered_root=None, portable=False):
        options = dict(expected_manifest_sha256=expected_manifest_sha256, fresh=fresh, workers=workers,
                       registered_root=registered_root, portable=portable)
        if (fresh is not True or not isinstance(expected_manifest_sha256, str)
                or type(workers) is not int or not 1 <= workers <= 4):
            return original(runtime_root, **options)
        root = Path(runtime_root).resolve(strict=True)
        key = (root, expected_manifest_sha256, registered_root, portable)
        if key not in entries:
            snapshot = assets._snapshot(root)
            before = (snapshot, file_stamp(root / assets.MANIFEST))
            changes.watch(root / assets.MANIFEST)
            # The local inventory has many files per directory, including linked trees.
            for parent in {Path(row['resolved_path']).parent for row in snapshot[0]['files']}:
                changes.watch(parent)
            value = original(root, **options)
            snapshots.setdefault(root, before)
            entries[key] = deepcopy(value)
            share_portable_assets(entries)
        return deepcopy(entries[key])

    assets.identity = identity
    try:
        yield
        for root, before in snapshots.items():
            if (assets._snapshot(root), file_stamp(root / assets.MANIFEST)) != before or changes.changed():
                raise ValueError('Advisory MimicGen asset tree changed during scanning')
    finally:
        assets.identity = original
        changes.close()


@contextmanager
def _advisory_file_hashes():
    """Read a shared official source, renderer or robot file once per display scan."""
    from local_platform.data_assets import source_integrity
    from local_platform.generation import source_replay
    original, replay_original = source_integrity.file_hash, source_replay.file_hash
    checksums = ReadCache(max_entries=65536, max_loaders=None)
    observed = {}
    watched = set()
    changes = FileChanges()
    active = True

    def checksum(path):
        # Provider modules may import this function while the child is scanning.
        if not active:
            return original(path)
        path = Path(path)
        before = file_stamp(path)
        if path not in observed and len(observed) >= checksums.max_entries:
            return original(path)
        if observed.setdefault(path, before) != before:
            raise ValueError(f'Official file changed during catalog scan: {path}')

        # Watch sibling files together. A large source pool can exceed the
        # user's inotify quota well before it reaches the cache entry limit.
        parent = path.resolve(strict=True).parent
        if parent not in watched:
            try:
                changes.watch(parent)
            except OSError as exc:
                if exc.errno != errno.ENOSPC:
                    raise
                # An unwatched result must never enter the shared digest cache.
                return original(path)
            watched.add(parent)

        def read():
            value = original(path)
            if file_stamp(path) != before:
                raise ValueError(f'Official file changed during catalog scan: {path}')
            return value

        return checksums.get((path, before), read)

    source_integrity.file_hash = source_replay.file_hash = checksum
    try:
        yield
        if any(file_stamp(path) != stamp for path, stamp in observed.items()) or changes.changed():
            raise ValueError('Official file changed before catalog publication')
    finally:
        active = False
        source_integrity.file_hash, source_replay.file_hash = original, replay_original
        observed.clear()
        checksums = None
        changes.close()


def _changed_recipes(context, catalog, previous):
    from local_platform.generation.native_validation import index_name
    current = context['recipe_evidence']
    changed = {name for name in previous.keys() | current.keys() if previous.get(name) != current.get(name)}
    return [row['id'] for row in catalog['items'] if index_name(row['id']) in changed]


def _unchecked_recipes(ids=None):
    from local_platform.generation.catalog import recipe_definitions
    return projection({'items': [dict(recipe, available=False, validation_status='unverified',
        reason='依赖与原生验收尚未检查，请执行实时预检')
        for recipe, _ in recipe_definitions() if ids is None or recipe['id'] in ids]})['items']


def _replace_recipes(catalog, rows, selected):
    from local_platform.generation.catalog import catalog_coverage
    updates = {row['id']: row for row in rows}
    if updates.keys() != set(selected):
        raise ValueError('Incremental catalog result differs from the requested recipes')
    items = [updates.get(row['id'], row) for row in catalog['items']]
    return {**catalog, 'items': items, 'coverage': catalog_coverage(items)}


def _advisory_catalog(context, indices=None):
    from local_platform.generation.catalog import recipe_definitions
    from local_platform.generation.catalog_identity_cache import display_hints
    options = {'parallel_display': True} if indices is None else {}
    if indices is not None:
        # Indices reference the exact, source-bound declaration order. Even
        # thousands of long recipe IDs fit inside the request budget this way.
        recipes = recipe_definitions()
        if (not isinstance(indices, list) or not 1 <= len(indices) <= 4096
                or any(type(i) is not int or not 0 <= i < len(recipes) for i in indices)
                or indices != sorted(set(indices))):
            raise ValueError('Invalid incremental catalog selection')
        options['recipe_ids'] = [recipes[i][0]['id'] for i in indices]

    with display_hints(), _advisory_mimicgen_assets(), _advisory_file_hashes():
        return projection(_native_catalog_loader(context['config'], refresh=True,
                                                  data_root=context['data_root'], **options))


def _catalog_worker():
    """Read the bound catalog or a selected advisory subset in an isolated child."""
    try:
        raw = sys.stdin.buffer.read(MAX_SCAN_INPUT + 1)
        if len(raw) > MAX_SCAN_INPUT:
            raise ValueError('Catalog scan request exceeds its byte budget')
        request = _strict_json(raw)
        if not isinstance(request, dict) or request.get('protocol') not in (SCAN_PROTOCOL, STRICT_SCAN_PROTOCOL):
            raise ValueError('Invalid catalog scan request')
        fields = {'protocol', 'key', 'context'}
        if request['protocol'] == SCAN_PROTOCOL and isinstance(request.get('recipe_indices'), list):
            fields.add('recipe_indices')
        if set(request) != fields:
            raise ValueError('Invalid catalog scan request')
        context = request['context']
        if (not isinstance(context, dict) or set(context) != {'schema','config','runtime_root','data_root','code_sha256'}
                or not isinstance(context['config'], dict)
                or not isinstance(context['runtime_root'], str) or not Path(context['runtime_root']).is_absolute()
                or not isinstance(context['data_root'], str) or not Path(context['data_root']).is_absolute()):
            raise ValueError('Invalid catalog scan context')
        # Both ends bind exact source/evidence/config/root. Parent also checks
        # its epoch/key again before updating memory or publishing to disk.
        current = display_context(context['config'], context['data_root'])
        if _scan_context(current) != context or digest(current) != request['key']:
            raise ValueError('Catalog scan context changed before loading')
        strict = request['protocol'] == STRICT_SCAN_PROTOCOL
        if strict:
            value = strict_catalog(_native_catalog_loader(context['config'], refresh=True, data_root=context['data_root']))
        else:
            value = _advisory_catalog(current, request.get('recipe_indices'))
        if display_context(context['config'], context['data_root']) != current:
            raise ValueError('Catalog scan context changed during loading')
        raw = encoded({'protocol': request['protocol'], 'key': request['key'], 'catalog': value})
        if len(raw) > (MAX_STRICT_SCAN_BYTES if strict else MAX_BYTES):
            raise ValueError('Catalog scan response exceeds its byte budget')
        sys.stdout.buffer.write(raw)
        sys.stdout.buffer.flush()
        return 0
    except Exception as exc:
        sys.stderr.write((str(exc) or type(exc).__name__)[:1000] + '\n')
        return 1


class StrictCatalogReads:
    """One strict process at a time, shared only by overlapping same-context reads.

    No completed value is retained for future calls. Display has a separate
    process/lock, so a strict request cannot block snapshot reads or refreshes.
    There are at most two catalog children per service (one per channel).
    """
    def __init__(self, loader, context):
        self._loader, self._context = loader, context
        self._condition = threading.Condition()
        self._flight = None
        self._epoch = 0
        self._closed = False

    def invalidate(self):
        with self._condition:
            self._epoch += 1
            self._condition.notify_all()

    def read(self):
        context = self._context()
        key = digest(context)
        with self._condition:
            if self._closed:
                raise RuntimeError('Strict catalog reader is closed')
            epoch = self._epoch
            flight = self._flight
            owner = flight is None
            if owner:
                flight = self._flight = dict(key=key, epoch=epoch, done=False, value=None, error=None)
            elif flight['key'] != key or flight['epoch'] != epoch:
                raise RuntimeError('Strict catalog configuration changed; retry after the active scan')
        if owner:
            try:
                value = self._loader.load(context, key)
                if digest(self._context()) != key:
                    raise RuntimeError('Strict catalog configuration changed during scanning')
                error = None
            except BaseException as exc:
                value, error = None, exc
            with self._condition:
                flight.update(value=value, error=error, done=True)
                self._flight = None
                self._condition.notify_all()
        else:
            with self._condition:
                self._condition.wait_for(lambda: flight['done'] or self._closed or self._epoch != epoch)
        with self._condition:
            if self._closed:
                raise RuntimeError('Strict catalog reader is closed')
            if self._epoch != epoch:
                raise RuntimeError('Strict catalog configuration changed during scanning')
            if flight['error'] is not None:
                raise flight['error']
            value = flight['value']
        # Every waiter checks current config and receives its own nested copy.
        if digest(self._context()) != key:
            raise RuntimeError('Strict catalog configuration changed during scanning')
        result = deepcopy(value)
        # Context I/O and copying stay outside the lock. A close/invalidation
        # during either must still reject this result at its return point.
        with self._condition:
            if self._closed:
                raise RuntimeError('Strict catalog reader is closed')
            if self._epoch != epoch:
                raise RuntimeError('Strict catalog configuration changed during scanning')
            return result

    def stop(self):
        with self._condition:
            self._closed = True
            self._epoch += 1
            self._condition.notify_all()
        self._loader.stop()

    def close(self):
        self.stop()
        self._loader.close()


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
        record = self._read(key=key)
        if record is not None:
            return record['catalog'], record['checked_at']

    def restore(self, context, key):
        """Read once for either an exact match or a change confined to receipts."""
        return self._read(key=key, context=context)

    def _read(self, *, key=None, context=None):
        try:
            with self._directory() as directory:
                fd = os.open('last-success.json', os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
                with os.fdopen(fd, 'rb') as stream:
                    metadata = os.fstat(stream.fileno())
                    if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_STORE_BYTES:
                        return None
                    raw = stream.read(MAX_STORE_BYTES + 1)
                if len(raw) > MAX_STORE_BYTES:
                    return None
                record = json.loads(raw)
                prior = context is not None and record['key'] != key
                if prior:
                    previous = record['recipe_evidence']
                    if not isinstance(previous, dict):
                        return None
                    key = digest({**context, 'recipe_evidence': previous})
                elif context is not None and record.get('recipe_evidence') != context['recipe_evidence']:
                    return None
                if (record['schema_version'] != SCHEMA or record['key'] != key
                        or record['sha256'] != digest(record['catalog'])):
                    return None
                checked = datetime.fromisoformat(record['checked_at'])
                if checked.tzinfo is None or checked > datetime.now(timezone.utc):
                    return None
                value = projection(record['catalog'])
                if value != record['catalog']:
                    return None
                if prior:
                    from local_platform.generation.catalog import recipe_definitions
                    if [row['id'] for row in value['items']] != [recipe['id'] for recipe, _ in recipe_definitions()]:
                        return None
                return record
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
            return None

    def write(self, key, catalog, checked_at, *, publish=None, recipe_evidence=None):
        catalog = projection(catalog)
        record = dict(schema_version=SCHEMA, key=key, checked_at=checked_at,
                      catalog=catalog, sha256=digest(catalog))
        if recipe_evidence is not None:
            record['recipe_evidence'] = recipe_evidence
        raw = encoded(record)
        if len(raw) > MAX_STORE_BYTES:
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
    def __init__(self, loader, context, directory, *, ttl_seconds=60., clock=time.monotonic, invalidated=None, context_hint=None):
        self._loader, self._context = loader, context
        self._invalidated = invalidated
        self._context_hint = context_hint
        self._observed_hint = self._hint_until = None
        self._store = DisplayStore(directory)
        self._ttl, self._clock = ttl_seconds, clock
        self._lock = threading.Lock()
        self._key = self._value = self._checked_at = self._last_attempt = None
        self._pending = None
        self._full_requested = False
        self._verified = None
        self._missing_proofs = 0
        self._error = self._storage_error = None
        self._explicit_refresh_error = None
        self._explicit_refresh = None
        self._epoch = 0
        self._revision = uuid.uuid4().hex
        self._restoring = None
        self._closed = self._running = self._cached = False

    def _reset(self, key, error=None):
        self._epoch += 1
        self._revision = uuid.uuid4().hex
        self._observed_hint = self._hint_until = None
        previous_key, self._key = self._key, key
        self._value = self._checked_at = self._last_attempt = None
        self._pending = None
        self._missing_proofs = 0
        self._full_requested = False
        self._error = self._storage_error = None
        if self._explicit_refresh and self._explicit_refresh['completed_at'] is None:
            self._finish_explicit_refresh('failed')
            self._explicit_refresh['error'] = error or '目录配置已变化，请重新刷新'
        elif previous_key is not None and previous_key != key:
            self._explicit_refresh = None
        self._explicit_refresh_error = None
        self._cached = False
        self._restoring = None

    def invalidate(self):
        with self._lock:
            self._reset(None)
        if self._invalidated is not None:
            self._invalidated()

    def _snapshot(self, known_revision=None):
        """Caller holds _lock; this method performs no storage or context I/O."""
        expired = self._last_attempt is None or self._clock() - self._last_attempt >= self._ttl
        if known_revision == self._revision:
            result = {'unchanged': True}
        else:
            result = deepcopy(self._value) if self._value is not None else {
                'schema_version': 'generation-catalog.v1', 'items': [], 'coverage': []}
        result['catalog_revision'] = self._revision
        message = '生成能力目录服务已停止' if self._closed else self._explicit_refresh_error or self._error
        refreshing = (self._running or self._restoring is not None) and not self._closed
        result['catalog_status'] = {
            'state': 'error' if message else 'ready' if self._value is not None and self._pending is None else 'loading',
            'checked_at': None if self._missing_proofs else self._checked_at, 'error': message,
            'refreshing': refreshing, 'cached': self._cached,
            'stale': self._cached or expired or bool(message) or refreshing,
            'storage_error': self._storage_error,
            'checked_recipe_count': len(self._value['items']) - len(self._pending or ()) - self._missing_proofs
                                    if self._value is not None else 0,
        }
        if message == EVIDENCE_UNAVAILABLE:
            result['catalog_status']['evidence_unavailable'] = True
        if self._explicit_refresh is not None:
            result['catalog_status']['explicit_refresh'] = dict(self._explicit_refresh)
        return result

    def read(self, *, refresh=False, known_revision=None):
        # Display polls can reuse a recent key. Explicit refresh and the strict
        # execution path check the current context. Only one caller restores a new key.
        for _ in range(3):
            with self._lock:
                if self._closed:
                    return self._snapshot(known_revision)
                observed_epoch = self._epoch
            try:
                hint = self._context_hint() if self._context_hint else None
                with self._lock:
                    reuse = (self._context_hint is not None and not refresh and self._key is not None
                             and self._observed_hint == hint and self._hint_until is not None
                             and self._clock() < self._hint_until and observed_epoch == self._epoch)
                    if reuse:
                        context, key = self._last_context, self._key
                if not reuse:
                    context = self._context()
                    key = digest(context)
                error = None
            except Exception as exc:
                context, key, error = None, None, str(exc)[:1000] or type(exc).__name__
            restore = None
            with self._lock:
                if self._closed:
                    return self._snapshot(known_revision)
                if observed_epoch != self._epoch:
                    continue
                if error:
                    self._reset(None, error)
                    self._error = error
                elif self._key != key:
                    self._reset(key)
                    restore = self._restoring = (self._epoch, key)
                    verified = self._verified
                if not error and not reuse and self._context_hint is not None:
                    self._last_context, self._observed_hint = context, hint
                    self._hint_until = self._clock() + 10
                epoch = self._epoch
            if restore is not None:
                pending = None
                if 'recipe_evidence' in context:
                    if verified is None or digest({**context, 'recipe_evidence': verified['recipe_evidence']}) != verified['key']:
                        verified = self._store.restore(context, key)
                    saved = None
                    if verified is not None:
                        catalog = verified['catalog']
                        if verified['key'] != key:
                            pending = set(_changed_recipes(context, catalog, verified['recipe_evidence']))
                            catalog = _replace_recipes(catalog, _unchecked_recipes(pending), pending)
                        saved = catalog, verified['checked_at']
                else:
                    saved = self._store.read(key)
                    # Older versions persisted partial cluster results as last-success.
                    if saved is not None and isinstance(self._loader, ClusterCatalogReader) and any(
                            not row.get('available') and row.get('reason') == EVIDENCE_UNAVAILABLE
                            for row in saved[0]['items']):
                        saved = None
                with self._lock:
                    if self._closed:
                        return self._snapshot(known_revision)
                    if self._restoring != restore or self._epoch != epoch:
                        continue
                    self._restoring = None
                    self._verified = verified
                    if saved is not None:
                        self._value, self._checked_at = saved
                        self._pending = pending
                        self._revision = uuid.uuid4().hex
                        attempted = verified.get('attempted') if verified is not None else None
                        self._cached = attempted is None or pending is not None
                        if pending is None:
                            self._last_attempt = attempted
            with self._lock:
                if self._closed:
                    return self._snapshot(known_revision)
                if self._epoch != epoch:
                    continue
                retry_missing = self._missing_proofs and self._clock() - self._last_attempt >= self._ttl
                if refresh and not error:
                    self._full_requested = True
                    if self._explicit_refresh is None or self._explicit_refresh['completed_at'] is not None:
                        self._explicit_refresh = dict(id=uuid.uuid4().hex, outcome='running', completed_at=None)
                        self._explicit_refresh_error = None
                        self._error = EVIDENCE_UNAVAILABLE if self._missing_proofs else None
                if (not error and not self._running and self._restoring is None
                        and (self._full_requested or retry_missing
                             or (self._value is None or self._pending is not None) and self._last_attempt is None)):
                    force = self._full_requested
                    pending = self._pending if not force and isinstance(self._loader, CatalogProcessLoader) else None
                    self._full_requested = False
                    self._running = True
                    self._last_attempt = self._clock()
                    if not self._missing_proofs:
                        self._error = None
                    try:
                        threading.Thread(target=self._run_refresh, args=(epoch, key, context, pending, self._value, force),
                                         daemon=True, name='generation-catalog-display').start()
                    except RuntimeError as exc:
                        self._running, self._error = False, str(exc)
                        self._finish_explicit_refresh('failed')
                return self._snapshot(known_revision)
        return {'schema_version': 'generation-catalog.v1', 'items': [], 'coverage': [],
                'catalog_status': {'state': 'error', 'checked_at': None, 'error': '目录配置正在变化，请重试',
                    'refreshing': False, 'cached': False, 'stale': True, 'storage_error': None, 'checked_recipe_count': 0}}

    def _matches(self, epoch, key):
        return not self._closed and epoch == self._epoch and key == self._key

    def _finish_explicit_refresh(self, outcome):
        if self._explicit_refresh is not None and self._explicit_refresh['completed_at'] is None:
            self._explicit_refresh.update(outcome=outcome, completed_at=datetime.now(timezone.utc).isoformat())

    def _run_refresh(self, epoch, key, context, pending, prior, force):
        try:
            while True:
                outcome = self._refresh(epoch, key, context, pending, prior, force)
                with self._lock:
                    current = self._matches(epoch, key)
                    full_scan = pending is None and (force or not isinstance(self._loader, ClusterCatalogReader))
                    if full_scan or not self._full_requested or not current:
                        if current:
                            self._full_requested = False
                            if outcome is not None:
                                self._finish_explicit_refresh(outcome)
                            elif self._explicit_refresh is not None and self._explicit_refresh['completed_at'] is None:
                                self._error = '目录配置正在变化，请重试'
                                self._finish_explicit_refresh('failed')
                        self._running = False
                        return
                    # An explicit refresh arrived during incremental work. The
                    # same loader completes one full scan for all such callers.
                    pending = None
                    force = True
                    self._full_requested = False
                    self._error = EVIDENCE_UNAVAILABLE if self._missing_proofs else None
        except BaseException as exc:
            with self._lock:
                if self._matches(epoch, key):
                    self._error = str(exc)[:1000] or type(exc).__name__
                    self._finish_explicit_refresh('failed')
                self._running = False
            raise

    def _refresh(self, epoch, key, context, pending, prior, force):
        reused_at = None
        try:
            if pending is not None and isinstance(self._loader, CatalogProcessLoader):
                indices = [i for i, row in enumerate(prior['items']) if row['id'] in pending]
                updates = self._loader.load(context, key, recipe_indices=indices)['items'] if indices else []
                loaded = _replace_recipes(prior, updates, pending)
            elif isinstance(self._loader, CatalogProcessLoader):
                loaded = self._loader.load(deepcopy(context), key)
            elif isinstance(self._loader, ClusterCatalogReader):
                if not force and prior is not None and any(
                        row.get('validation_status') == 'temporarily_unavailable' for row in prior['items']):
                    with self._lock:
                        reused_at = self._checked_at
                    try:
                        loaded = self._loader.reread_evidence(prior)
                    except AttemptFenced:
                        loaded = self._loader.read_display(refresh=False, reuse_only=True)
                        reused_at = loaded.get('reused_worker_checked_at')
                else:
                    loaded = self._loader.read_display(refresh=force)
                    reused_at = loaded.get('reused_worker_checked_at')
            else:
                loaded = self._loader(deepcopy(context['config']))
            value, error = projection(loaded), None
        except BaseException as exc:
            value, error = None, str(exc)[:1000] or type(exc).__name__
        try:
            matches = digest(self._context()) == key
        except Exception:
            matches = False
        with self._lock:
            if not self._matches(epoch, key) or not matches:
                return
            self._last_attempt = self._clock()
            if force and isinstance(self._loader, ClusterCatalogReader):
                self._explicit_refresh_error = error
            self._error = error
            if error is not None:
                return 'failed'
            self._value = value
            self._revision = uuid.uuid4().hex
            self._missing_proofs = sum(row.get('validation_status') == 'temporarily_unavailable'
                                       for row in value['items'])
            self._storage_error = None
            if self._missing_proofs:
                # Keep the original scan time for later proof recovery. Partial rows are never persisted.
                self._checked_at = reused_at or datetime.now(timezone.utc).isoformat()
                self._cached, self._error = reused_at is not None, EVIDENCE_UNAVAILABLE
                return 'partial'
            if pending is None:
                self._cached = reused_at is not None
                self._checked_at = reused_at or datetime.now(timezone.utc).isoformat()
            else:
                # Rows outside the changed evidence keep the base snapshot's check:
                # report its time and TTL, and keep a restored base marked cached.
                attempted = self._verified.get('attempted')
                self._cached = attempted is None
                if attempted is not None:
                    self._last_attempt = attempted
            self._pending = None
            checked_at = self._checked_at
            if 'recipe_evidence' in context:
                self._verified = dict(key=key, recipe_evidence=context['recipe_evidence'], catalog=value,
                                      checked_at=checked_at, attempted=None if self._cached else self._last_attempt)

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
            options = {'recipe_evidence': context['recipe_evidence']} if 'recipe_evidence' in context else {}
            self._store.write(key, value, checked_at, publish=publish, **options)
        except (OSError, ValueError) as exc:
            with self._lock:
                if self._matches(epoch, key):
                    self._storage_error = str(exc)[:1000]
        return 'complete'

    def stop(self):
        with self._lock:
            self._closed = True
            self._revision = uuid.uuid4().hex
            self._epoch += 1
            self._restoring = None
            self._finish_explicit_refresh('failed')
        if isinstance(self._loader, CatalogProcessLoader):
            self._loader.stop()

    def close(self):
        self.stop()
        if isinstance(self._loader, CatalogProcessLoader):
            self._loader.close()


class DisplayGenerationService(GenerationService):
    """Isolate full catalog reads; selected plan/submit checks remain inherited."""
    def __init__(self, manager, recipe_catalog, *, recipe_resolver=None, display_loader=None):
        super().__init__(manager, recipe_catalog, recipe_resolver=recipe_resolver)
        context = lambda: display_context(manager.config(), manager.directory)
        native = display_loader is _native_catalog_loader
        self._strict_reads = StrictCatalogReads(CatalogProcessLoader(strict=True), context) if native else None
        loader = (CatalogProcessLoader(timeout_seconds=DISPLAY_SCAN_TIMEOUT_SECONDS) if native
                  else display_loader or (lambda config: self.catalog()))
        def hint():
            from local_platform.generation.catalog import runtime_root
            root = Path(manager.directory)
            dirs = (root / 'generation/native-validations', root / 'generation/native-validation-records')
            return (digest(manager.config()), str(runtime_root()), _renderer_binding(),
                    *(file_stamp(p) if p.is_dir() else None for p in dirs))
        self.display = DurableCatalogDisplay(loader, context, context_hint=hint,
            directory=Path(manager.directory) / 'catalog-display',
            invalidated=self._strict_reads.invalidate if native else None)
        self._cloud_display = False
        self._cloud_display_lock = threading.Lock()

    def _select_display(self):
        if getattr(self.manager, 'cluster_execution', None) is None or self._cloud_display:
            return
        with self._cloud_display_lock:
            if self._cloud_display:
                return
            from local_platform.generation_control.cluster_catalog import catalog_context
            self.display.close()
            if self._strict_reads is not None:
                self._strict_reads.close()
            context = lambda: catalog_context(self)
            loader = ClusterCatalogReader(self)
            self._strict_reads = StrictCatalogReads(loader, context)
            self.display = DurableCatalogDisplay(loader, context,
                Path(self.manager.directory) / 'catalog-display-cluster', invalidated=self._strict_reads.invalidate)
            self._cloud_display = True

    def catalog(self):
        if self.releases is not None:
            return self.releases.catalog()
        self._select_display()
        return self._strict_reads.read() if self._strict_reads is not None else super().catalog()

    def catalog_snapshot(self, *, refresh=False, known_revision=None):
        if self.releases is not None:
            return self.releases.snapshot(known_revision)
        self._select_display()
        result = self.display.read(refresh=refresh, known_revision=known_revision)
        status = result['catalog_status']
        if self._strict_reads is not None and not self.stop.is_set() and status['checked_recipe_count'] == 0:
            status['declared_only'] = True
            if result.get('unchanged'):
                return result
            # Definitions let the validation workbench select a recipe while a
            # full scan is pending or failed. They contain no execution identity
            # or admission evidence and are never persisted as a checked scan.
            result['items'] = _unchecked_recipes()
        return result

    def close(self):
        # Reject both channels before waiting for either child; failure in one
        # cleanup must not skip the other loader or GenerationService shutdown.
        self.display.stop()
        if self._strict_reads is not None:
            self._strict_reads.stop()
        try:
            self.display.close()
        finally:
            try:
                if self._strict_reads is not None:
                    self._strict_reads.close()
            finally:
                super().close()


if __name__ == '__main__':
    if sys.argv[1:] != ['--catalog-worker']:
        raise SystemExit('Expected --catalog-worker')
    raise SystemExit(_catalog_worker())
