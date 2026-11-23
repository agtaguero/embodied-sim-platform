"""Disk stalls must not hold the display state lock or publish obsolete results."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import threading
import time

from local_platform.generation_control import display
from tests.generation.test_generation_display import context, settled, value


def writer_finished(cache):
    until = time.monotonic() + 2
    while time.monotonic() < until:
        with cache._lock:
            if not cache._running:
                return
        time.sleep(.005)
    raise AssertionError('Display writer did not exit after release')


def test_slow_persistence_keeps_reads_and_close_responsive(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    cache = display.DurableCatalogDisplay(lambda cfg: value(), context, tmp_path/'cache')
    write = cache._store.write
    def slow_write(*args, **kwargs):
        entered.set(); assert release.wait(4)
        return write(*args, **kwargs)
    monkeypatch.setattr(cache._store, 'write', slow_write)
    cache.read(); assert entered.wait(1)
    with ThreadPoolExecutor(2) as pool:
        try:
            result = pool.submit(cache.read).result(timeout=.5)
            assert result['items'][0]['id'] == 'recipe'
            pool.submit(cache.close).result(timeout=.5)
        finally:
            release.set()
    writer_finished(cache)
    assert not (tmp_path/'cache/last-success.json').exists()


def test_obsolete_persistence_cannot_overwrite_new_context(tmp_path, monkeypatch):
    current = [context('A')]
    entered, release = threading.Event(), threading.Event()
    cache = display.DurableCatalogDisplay(lambda cfg: value(cfg['version']),
        lambda: current[0], tmp_path/'cache')
    write = cache._store.write
    def slow_write(*args, **kwargs):
        if args[1]['items'][0]['id'] == 'A':
            entered.set(); assert release.wait(4)
        return write(*args, **kwargs)
    monkeypatch.setattr(cache._store, 'write', slow_write)
    cache.read(); assert entered.wait(1)
    with ThreadPoolExecutor(1) as pool:
        try:
            current[0] = context('B')
            result = pool.submit(cache.read).result(timeout=.5)
            assert result['items'] == []
        finally:
            release.set()
    assert settled(cache)['items'][0]['id'] == 'B'
    assert json.loads((tmp_path/'cache/last-success.json').read_text())['key'] == display.digest(context('B'))
    cache.close()


def test_slow_restore_does_not_block_concurrent_reads_or_close(tmp_path, monkeypatch):
    directory = tmp_path/'cache'
    display.DisplayStore(directory).write(display.digest(context()),
        display.projection(value('old')), datetime.now(timezone.utc).isoformat())
    entered, release = threading.Event(), threading.Event()
    cache = display.DurableCatalogDisplay(lambda cfg: value('new'), context, directory)
    read = cache._store.read
    def slow_read(*args):
        entered.set(); assert release.wait(4)
        return read(*args)
    monkeypatch.setattr(cache._store, 'read', slow_read)
    with ThreadPoolExecutor(3) as pool:
        pending = pool.submit(cache.read)
        assert entered.wait(1)
        try:
            other = pool.submit(cache.read).result(timeout=.5)
            assert other['items'] == [] and other['catalog_status']['refreshing']
            pool.submit(cache.close).result(timeout=.5)
        finally:
            release.set()
        closed = pending.result(timeout=1)
        assert closed['items'] == [] and closed['catalog_status']['state'] == 'error'


def test_invalidation_during_file_fsync_cannot_publish_old_epoch(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = display.os.fsync
    def slow_fsync(fd):
        if not entered.is_set():
            entered.set(); assert release.wait(4)
        return original(fd)
    monkeypatch.setattr(display.os, 'fsync', slow_fsync)
    cache = display.DurableCatalogDisplay(lambda cfg: value(), context, tmp_path/'cache')
    cache.read(); assert entered.wait(1)
    with ThreadPoolExecutor(1) as pool:
        try:
            pool.submit(cache.invalidate).result(timeout=.5)
            pool.submit(cache.close).result(timeout=.5)
        finally:
            release.set()
    writer_finished(cache)
    assert not (tmp_path/'cache/last-success.json').exists()


def test_same_key_invalidation_rejects_pending_publication(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def loader(cfg):
        calls.append(cfg)
        return value(str(len(calls)))
    cache = display.DurableCatalogDisplay(loader, context, tmp_path/'cache')
    write = cache._store.write
    def slow_write(*args, **kwargs):
        if args[1]['items'][0]['id'] == '1':
            entered.set(); assert release.wait(4)
        return write(*args, **kwargs)
    monkeypatch.setattr(cache._store, 'write', slow_write)
    cache.read(); assert entered.wait(1)
    try:
        cache.invalidate()
        assert cache.read()['items'] == []
    finally:
        release.set()
    writer_finished(cache)
    assert not (tmp_path/'cache/last-success.json').exists()
    assert settled(cache)['items'][0]['id'] == '2'
    cache.close()


def test_context_change_during_fsync_without_read_drops_disk_publish(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    current = [context('A')]
    original = display.os.fsync
    def slow_fsync(fd):
        if not entered.is_set():
            entered.set(); assert release.wait(4)
        return original(fd)
    monkeypatch.setattr(display.os, 'fsync', slow_fsync)
    cache = display.DurableCatalogDisplay(lambda cfg: value(cfg['version']),
        lambda: current[0], tmp_path/'cache')
    cache.read(); assert entered.wait(1)
    current[0] = context('B'); release.set(); writer_finished(cache)
    assert not (tmp_path/'cache/last-success.json').exists()
    assert not list((tmp_path/'cache').glob('.snapshot-*'))
    assert settled(cache)['items'][0]['id'] == 'B'
    cache.close()


def test_invalidated_slow_restore_cannot_clear_new_key_restore(tmp_path, monkeypatch):
    directory = tmp_path/'cache'
    display.DisplayStore(directory).write(display.digest(context('A')),
        display.projection(value('old-A')), datetime.now(timezone.utc).isoformat())
    current = [context('A')]
    entered_a, entered_b, release_a, release_b = (threading.Event() for _ in range(4))
    calls = []
    def loader(cfg):
        calls.append(cfg['version']); return value(cfg['version'])
    cache = display.DurableCatalogDisplay(loader, lambda: current[0], directory)
    read = cache._store.read
    def slow_read(key):
        if key == display.digest(context('A')):
            entered_a.set(); assert release_a.wait(4)
        else:
            entered_b.set(); assert release_b.wait(4)
        return read(key)
    monkeypatch.setattr(cache._store, 'read', slow_read)
    with ThreadPoolExecutor(2) as pool:
        try:
            a = pool.submit(cache.read); assert entered_a.wait(1)
            current[0] = context('B'); cache.invalidate()
            b = pool.submit(cache.read); assert entered_b.wait(1)
            release_a.set()
            result = a.result(timeout=.5)
            assert result['items'] == [] and result['catalog_status']['refreshing']
            assert cache.read()['items'] == [] and calls == []
        finally:
            release_a.set(); release_b.set()
        b.result(timeout=1)
    assert settled(cache)['items'][0]['id'] == 'B' and calls == ['B']
    cache.close()


def test_manual_refreshes_coalesce_while_persistence_is_blocked(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    calls = []
    def loader(cfg):
        calls.append(cfg); return value()
    cache = display.DurableCatalogDisplay(loader, context, tmp_path/'cache')
    write = cache._store.write
    def slow_write(*args, **kwargs):
        entered.set(); assert release.wait(4)
        return write(*args, **kwargs)
    monkeypatch.setattr(cache._store, 'write', slow_write)
    cache.read(); assert entered.wait(1)
    with ThreadPoolExecutor(8) as pool:
        try:
            pending = [pool.submit(cache.read, refresh=True) for _ in range(20)]
            assert all(p.result(timeout=.5)['items'][0]['id'] == 'recipe' for p in pending)
            assert len(calls) == 1
        finally:
            release.set()
    writer_finished(cache)
    cache.read(refresh=True); writer_finished(cache)
    assert len(calls) == 2
    cache.close()


def test_explicit_cluster_refresh_rechecks_after_a_passive_read(tmp_path):
    from local_platform.generation_control.cluster_catalog import ClusterCatalogReader

    entered, release = threading.Event(), threading.Event()
    calls = []

    class Reader(ClusterCatalogReader):
        def __init__(self):
            super().__init__(None)

        def __call__(self, config):
            return self.read_display(refresh=False)

        def read_display(self, *, refresh):
            calls.append(refresh)
            if not refresh:
                entered.set()
                assert release.wait(4)
            return value()

    cache = display.DurableCatalogDisplay(Reader(), context, tmp_path / 'cluster-cache')
    try:
        cache.read()
        assert entered.wait(1)
        cache.read(refresh=True)
        cache.read(refresh=True)
    finally:
        release.set()
    writer_finished(cache)
    assert calls == [False, True]
    assert cache.read()['items'][0]['id'] == 'recipe'
    cache.close()


def test_passive_cluster_snapshot_keeps_the_oldest_reused_worker_check(tmp_path):
    from local_platform.generation_control.cluster_catalog import ClusterCatalogReader

    checked_at = '2024-01-01T00:00:00+00:00'

    class Reader(ClusterCatalogReader):
        def read_display(self, *, refresh):
            return value() if refresh else {**value(), 'reused_worker_checked_at': checked_at}

    cache = display.DurableCatalogDisplay(Reader(None), context, tmp_path / 'cluster-cache')
    try:
        cache.read()
        writer_finished(cache)
        status = cache.read()['catalog_status']
        assert status['checked_at'] == checked_at and status['cached'] and status['stale']
        cache.read(refresh=True)
        writer_finished(cache)
        status = cache.read()['catalog_status']
        assert status['checked_at'] != checked_at and not status['cached'] and not status['stale']
    finally:
        cache.close()
