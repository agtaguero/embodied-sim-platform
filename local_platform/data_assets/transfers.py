"""Bounded resumable downloads for reviewed fixed source records.

No source definitions or URL inputs are accepted from HTTP requests. Callers pass
an immutable locally registered source and retain partial bytes on every failure.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import os
from pathlib import Path
import shutil
import threading
import time
import urllib.error
import urllib.request

from local_platform.generation.dataset import atomic_json, read_json
from local_platform.generation.source_replay import checked_file


@contextmanager
def exclusive(path):
    path = Path(path)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('Another source preparation owns this state') from exc
        yield
    finally:
        os.close(fd)


def ordinary_directory(root, relative):
    root = Path(root).resolve()
    path = root
    for name in Path(relative).parts:
        if name in ('', '.', '..') or Path(relative).is_absolute():
            raise ValueError('Source storage must stay within its runtime root')
        path /= name
        if path.is_symlink():
            raise ValueError('Source storage directory must not be a symlink')
        path.mkdir(exist_ok=True)
        if not path.is_dir():
            raise ValueError('Source storage is not a directory')
    return path


def prefix_hasher(path, count):
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        remaining = count
        while remaining:
            block = stream.read(min(8*1024**2, remaining))
            if not block:
                raise ValueError('Source partial is shorter than its recorded prefix')
            value.update(block)
            remaining -= len(block)
    return value


def prefix_hash(path, count):
    return prefix_hasher(path, count).hexdigest()


class TransferBudget:
    """Persist reservations before network IO; interrupted reservations stay charged."""
    def __init__(self, root, state_path, state, *, max_network_bytes, minimum_free_bytes,
                 other_reserved_bytes, output_reserved_bytes, remaining_sources):
        self.root, self.path, self.state = Path(root), Path(state_path), state
        self.max_network_bytes, self.minimum_free_bytes = max_network_bytes, minimum_free_bytes
        self.other_reserved_bytes, self.output_reserved_bytes = other_reserved_bytes, output_reserved_bytes
        self.remaining = dict(remaining_sources)
        self.lock = threading.RLock()
        state.setdefault('network_reserved_bytes', 0)
        state.setdefault('network_received_bytes', 0)

    def save(self):
        atomic_json(self.path, self.state)

    def disk_check(self):
        with self.lock:
            required = self.minimum_free_bytes + self.other_reserved_bytes + self.output_reserved_bytes + sum(self.remaining.values())
            if shutil.disk_usage(self.root).free < required:
                raise ValueError('Source preparation would violate free-space/reservation budget')

    def reserve(self, amount):
        with self.lock:
            self.disk_check()
            if self.state['network_reserved_bytes'] + amount > self.max_network_bytes:
                raise ValueError('Source download network budget exhausted')
            self.state['network_reserved_bytes'] += amount
            self.save()

    def settle(self, amount, received, *, certain=True):
        with self.lock:
            if not 0 <= received <= amount:
                raise ValueError('Invalid source transfer accounting')
            if certain:
                self.state['network_reserved_bytes'] -= amount - received
            self.state['network_received_bytes'] += received
            self.save()

    def progress(self, source_id, remaining):
        with self.lock:
            self.remaining[source_id] = remaining


def download(source, cache, budget, *, chunk_bytes=16*1024**2, max_requests=512,
             max_seconds=3600, opener=urllib.request.urlopen):
    """Append exact HTTP ranges, verify full SHA, then publish a normal cache file."""
    cache = Path(cache)
    name = source['id']
    final, partial = cache/(name+'.hdf5'), cache/(name+'.partial')
    progress = cache/(name+'.progress.json')
    with exclusive(cache/(name+'.lock')):
        if final.exists() or final.is_symlink():
            checked_file(final, source, fresh=True)
            budget.progress(name, 0)
            return final
        if partial.is_symlink() or progress.is_symlink():
            raise ValueError('Source partial/progress must be ordinary files')
        binding = {k:source[k] for k in ('id', 'url', 'sha256', 'size_bytes')}
        if progress.exists():
            state = read_json(progress)
            if state.get('source') != binding or not partial.is_file():
                raise ValueError('Source partial identity differs or bytes are missing')
            size = partial.stat().st_size
            if not state['bytes'] <= size <= source['size_bytes']:
                raise ValueError('Source partial size differs from its checkpoint')
            if prefix_hash(partial, state['bytes']) != state['prefix_sha256']:
                raise ValueError('Source partial prefix changed since checkpoint')
            # A killed process may have written a final block before checkpoint.
            # Keep those bytes; only the pinned complete SHA may publish them.
            if size > state['bytes']:
                state['recovered_uncommitted_bytes'] = size-state['bytes']
                state.update(bytes=size, prefix_sha256=prefix_hash(partial, size))
                atomic_json(progress, state)
        else:
            if partial.exists():
                raise ValueError('Unowned partial source file is preserved')
            partial.touch(exist_ok=False)
            state = {'schema_version':'generation-source-transfer.v1', 'source':binding,
                     'bytes':0, 'prefix_sha256':hashlib.sha256(b'').hexdigest(), 'etag':None,
                     'requests':0, 'received_bytes':0, 'status':'partial'}
            atomic_json(progress, state)
        deadline = time.monotonic() + max_seconds
        budget.progress(name, source['size_bytes']-state['bytes'])
        failures = 0
        hasher = prefix_hasher(partial, state['bytes'])
        with partial.open('r+b') as output:
            output.seek(state['bytes'])
            while state['bytes'] < source['size_bytes']:
                if failures >= 8 or state['requests'] >= max_requests or time.monotonic() >= deadline:
                    raise ValueError('Source transfer retry/request/time budget exhausted')
                budget.disk_check()
                start = state['bytes']; end = min(source['size_bytes']-1, start+chunk_bytes-1)
                amount, received, certain = end-start+2, 0, False
                budget.reserve(amount)
                state['requests'] += 1
                atomic_json(progress, state)
                headers = {'Range':f'bytes={start}-{end}', 'Accept-Encoding':'identity'}
                if state['etag']:
                    headers['If-Range'] = state['etag']
                try:
                    request = urllib.request.Request(source['url'], headers=headers)
                    with opener(request, timeout=max(.01, min(60, deadline-time.monotonic()))) as reply:
                        if reply.status != 206 or reply.headers.get('Content-Range') != f'bytes {start}-{end}/{source["size_bytes"]}':
                            raise ValueError('Source server ignored the exact byte range/size')
                        etag = reply.headers.get('ETag')
                        if not etag or (state['etag'] and state['etag'] != etag):
                            raise ValueError('Source ETag is missing or changed')
                        state['etag'] = etag
                        remaining = end-start+1
                        while remaining:
                            if time.monotonic() >= deadline:
                                raise TimeoutError('Source transfer time budget exhausted')
                            block = reply.read(min(1024**2, remaining))
                            if not block:
                                raise ConnectionError('Source range ended before its advertised EOF')
                            received += len(block)
                            if len(block) > remaining:
                                raise ValueError('Source response exceeds its requested range')
                            output.write(block); hasher.update(block); state['bytes'] += len(block); remaining -= len(block)
                            budget.progress(name, source['size_bytes']-state['bytes'])
                        extra = reply.read(1); received += len(extra)
                        if extra:
                            raise ValueError('Source response has extra bytes beyond its exact range')
                        certain = True
                except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                    failures += 1
                    state['last_error'] = str(exc)
                finally:
                    output.flush(); os.fsync(output.fileno())
                    state['prefix_sha256'] = hasher.hexdigest()
                    state['received_bytes'] += received
                    atomic_json(progress, state)
                    budget.settle(amount, received, certain=certain)
        checked_file(partial, source, fresh=True)
        os.link(partial, final)  # Refuse concurrent/unrelated cache overwrite.
        partial.unlink()       # The verified same inode is retained at final.
        state['status'] = 'verified'
        atomic_json(progress, state)
        budget.progress(name, 0)
        return final
