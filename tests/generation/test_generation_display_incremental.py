"""Receipt changes recheck the affected public rows while execution stays fresh."""
from copy import deepcopy
from contextvars import ContextVar
import errno
import hashlib
import json
import os
import threading

import pytest

from local_platform.generation import catalog
from local_platform.generation.native_validation import index_name, index_path
from local_platform.generation_control import display
from tests.generation.test_generation_display import settled


class LocalScan(display.CatalogProcessLoader):
    def load(self, context, key, *, recipe_indices=None):
        assert display.digest(context) == key
        return display._advisory_catalog(context, recipe_indices)


def test_projecting_checked_public_rows_does_not_reread_recipe_definitions(monkeypatch):
    monkeypatch.setattr(catalog, 'recipe_definitions', lambda: pytest.fail('reopened recipe registries'))
    public = {'schema_version': 'generation-catalog.v1', 'coverage': [],
              'items': [{'id': 'checked', 'available': True, 'validation_evidence_verified': True}]}
    assert display.projection(public) == public


@pytest.fixture
def recipes(tmp_path, monkeypatch):
    gate = tmp_path / 'config/generation/capability-gate.json'
    gate.parent.mkdir(parents=True)
    gate.write_text(json.dumps({'schema_version': 'generation-capability-evidence.v1', 'recipes': {}}))
    for name in ('benchmarks/catalog.py', 'generation_control/display.py', 'read_cache.py', 'native/file_changes.py'):
        file = tmp_path / 'local_platform' / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    rows = [dict(id=name, benchmark_id='maniskill', task_id='PickCube-v1', method='SOURCE_REPLAY')
            for name in ('first', 'second', 'third')]
    monkeypatch.setattr(catalog, 'recipe_definitions', lambda: [(deepcopy(row), 'runtime') for row in rows])
    data = tmp_path / 'data'
    data.mkdir()
    calls = []
    display_context = display.display_context

    def context():
        return display_context({}, data, root=tmp_path)

    def scan(config, *, refresh, data_root, recipe_ids=None, parallel_display=False):
        assert refresh and data_root == str(data)
        assert parallel_display == (recipe_ids is None)
        selected = rows if recipe_ids is None else [row for row in rows if row['id'] in recipe_ids]
        calls.append([row['id'] for row in selected])
        # The same task occurs in several recipes. Coverage counts available tasks, not rows.
        items = [dict(row, available=index_name(row['id']) in context()['recipe_evidence'],
                      identity_sha256='checked-' + row['id']) for row in selected]
        return {'items': items, 'coverage': catalog.catalog_coverage(items)}

    monkeypatch.setattr(display, '_native_catalog_loader', scan)
    def save(*, refresh=False):
        cache = display.DurableCatalogDisplay(LocalScan(), context, data / 'catalog-display')
        try:
            cache.read(refresh=refresh)
            result = settled(cache)
            assert result['catalog_status']['state'] == 'ready', result['catalog_status']
            return result
        finally:
            cache.close()

    return data, gate, calls, context, save


@pytest.mark.parametrize("changed", [False, True])
def test_invalidation_retains_the_live_base_age(recipes, changed):
    data, _, calls, context, _ = recipes
    clock = [0.0]
    cache = display.DurableCatalogDisplay(LocalScan(), context, data / "live-base",
                                          ttl_seconds=60, clock=lambda: clock[0])
    try:
        cache.read()
        before = settled(cache)["catalog_status"]
        assert not before["cached"] and not before["stale"]
        clock[0] = 30.0
        if changed:
            path = index_path(data, "second")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("{}")
        cache.invalidate()
        after = settled(cache)["catalog_status"]
        assert not after["cached"] and not after["stale"]
        assert after["checked_at"] == before["checked_at"]
        assert calls == [["first", "second", "third"]] + ([["second"]] if changed else [])
        clock[0] = 60.0
        assert settled(cache)["catalog_status"]["stale"]
    finally:
        cache.close()


def test_changed_receipts_merge_in_order_and_recount_unique_tasks(recipes):
    data, gate, calls, context, save = recipes
    save()
    index = index_path(data, 'second')
    index.parent.mkdir(parents=True)
    index.write_text('{"job_id":"unit"}')
    first = save()
    assert calls == [['first', 'second', 'third'], ['second']]
    assert [r['available'] for r in first['items']] == [False, True, False]
    assert next(r for r in first['coverage'] if r['benchmark_id'] == 'maniskill')['validated_source_replay_tasks'] == 1

    payload = json.loads(gate.read_text())
    payload['recipes'] = {'first': {'proof': 1}, 'second': {'proof': 2}}
    gate.write_text(json.dumps(payload))
    second = save()
    assert calls[-1] == ['first']  # The local second index still overrides its checked-in evidence.
    assert [r['id'] for r in second['items']] == ['first', 'second', 'third']
    assert second['items'][1:] == first['items'][1:] and second['coverage'] == first['coverage']
    index.unlink()
    save()
    assert calls[-1] == ['second']  # Now its checked-in gate must be re-evaluated.
    save(refresh=True)
    assert calls[-1] == ['first', 'second', 'third']  # Explicit same-key dependency refresh.


def test_export_replacement_with_restored_mtime_and_snapshot_corruption(recipes):
    data, _, calls, context, save = recipes
    index = index_path(data, 'third')
    index.parent.mkdir(parents=True)
    index.write_text('{"job_id":"unit"}')
    record = data / 'generation/native-validation-records/unit.json'
    record.parent.mkdir()
    record.write_text('{"dataset_id":"ds","export":{"id":"ex"}}')
    for name in ('datasets/ds/manifest.json', 'generation/exports/ex.zip', 'generation/exports/ex.json'):
        path = data / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'111')
    old = context()
    save()
    archive = data / 'generation/exports/ex.zip'
    stamp = archive.stat()
    archive.write_bytes(b'222')
    os.utime(archive, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert old['code_sha256'] == context()['code_sha256'] and old != context()
    save()
    assert calls[-1] == ['third']
    archive.unlink()
    snapshot = data / 'catalog-display/last-success.json'
    value = json.loads(snapshot.read_text())
    value['recipe_evidence'][index.name] = 'wrong'
    snapshot.write_text(json.dumps(value))
    save()
    assert calls[-1] == ['first', 'second', 'third']
    index.unlink()
    (data.parent / 'local_platform/benchmarks/catalog.py').write_text('# changed')
    save()
    assert calls[-1] == ['first', 'second', 'third']  # A shared input also changed.


def test_partial_scan_on_restart_never_shows_previous_authority_for_pending_row(recipes):
    data, _, _, context, save = recipes
    before = save()
    index = index_path(data, 'first')
    index.parent.mkdir(parents=True)
    index.write_text('{}')
    started, release = threading.Event(), threading.Event()

    class BlockedScan(LocalScan):
        def load(self, ctx, key, *, recipe_indices=None):
            started.set()
            assert release.wait(5)
            assert recipe_indices == [0]
            return super().load(ctx, key, recipe_indices=recipe_indices)

    cache = display.DurableCatalogDisplay(BlockedScan(), context, data / 'catalog-display')
    try:
        pending = cache.read()
        assert started.wait(5)
        assert pending['catalog_status']['checked_recipe_count'] == 2
        assert pending['catalog_status']['state'] == 'loading' and pending['catalog_status']['refreshing']
        assert pending['items'][1:] == before['items'][1:]
        assert pending['items'][0]['validation_status'] == 'unverified'
        assert 'identity_sha256' not in pending['items'][0]
        assert cache.read(known_revision=pending['catalog_revision'])['unchanged']
        release.set()
        ready = settled(cache)
        assert ready['catalog_status']['checked_recipe_count'] == 3 and ready['items'][0]['available']
    finally:
        release.set()
        cache.close()


def test_live_service_reuses_checked_rows_after_disk_write_failure(recipes, monkeypatch):
    data, _, calls, context, _ = recipes
    cache = display.DurableCatalogDisplay(LocalScan(), context, data / 'catalog-display')

    def fail(*args, **kwargs):
        raise OSError('snapshot disk full')

    monkeypatch.setattr(cache._store, 'write', fail)
    try:
        assert settled(cache)['catalog_status']['storage_error'] == 'snapshot disk full'
        index = index_path(data, 'second')
        index.parent.mkdir(parents=True)
        index.write_text('{}')
        assert settled(cache)['catalog_status']['state'] == 'ready'
        assert calls == [['first', 'second', 'third'], ['second']]
        assert not (data / 'catalog-display/last-success.json').exists()
    finally:
        cache.close()


def test_unchanged_poll_reuses_key_without_hashing_receipts_again(recipes, monkeypatch):
    data, _, _, context, _ = recipes
    cache = display.DurableCatalogDisplay(LocalScan(), context, data / 'catalog-display', context_hint=lambda: 1)
    try:
        ready = settled(cache)
        monkeypatch.setattr(display, 'digest', lambda value: pytest.fail('rehashed a known display revision'))
        assert cache.read(known_revision=ready['catalog_revision'])['unchanged']
    finally:
        cache.close()


def test_invalid_local_index_only_blocks_its_own_recipe(recipes):
    from local_platform.generation.native_validation import read_evidence
    data, _, calls, _, save = recipes
    save()
    index = index_path(data, 'third')
    index.parent.mkdir(parents=True)
    index.symlink_to(data / 'missing')
    assert read_evidence(data, 'third') == {} and read_evidence(data, 'second') is None
    save()
    assert calls[-1] == ['third']


def test_shared_retained_artifact_rechecks_each_referencing_recipe(recipes):
    data, _, calls, _, save = recipes
    for name in ('first', 'third'):
        index = index_path(data, name)
        index.parent.mkdir(parents=True, exist_ok=True)
        index.write_text(json.dumps({'job_id': name}))
        record = data / 'generation/native-validation-records' / (name + '.json')
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text('{"dataset_id":"shared","export":{"id":"shared"}}')
    save()
    manifest = data / 'datasets/shared/manifest.json'
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{}')
    save()
    assert calls[-1] == ['first', 'third']


def test_worker_limits_selections_to_advisory_registered_indices(recipes, monkeypatch):
    from tests.generation.test_generation_display_process import worker
    _, _, calls, context, _ = recipes
    ctx = context()
    monkeypatch.setattr(display, 'display_context', lambda *args: ctx)
    base = dict(key=display.digest(ctx), context=display._scan_context(ctx))
    for protocol, indices in ((display.STRICT_SCAN_PROTOCOL, [1]), (display.SCAN_PROTOCOL, [True]),
                              (display.SCAN_PROTOCOL, [1, 1]), (display.SCAN_PROTOCOL, [3])):
        code, out, _ = worker(monkeypatch, display.encoded(dict(base, protocol=protocol, recipe_indices=indices)))
        assert code != 0 and not out
    assert not calls
    code, out, err = worker(monkeypatch, display.encoded(dict(base, protocol=display.SCAN_PROTOCOL, recipe_indices=[1])))
    assert code == 0, err
    assert [row['id'] for row in json.loads(out)['catalog']['items']] == ['second']


def test_cold_scan_groups_shared_inputs_and_restores_declaration_order(monkeypatch, tmp_path):
    definitions = [(dict(id=name, benchmark_id=benchmark, task_id='task', method='SOURCE_REPLAY'), 'runtime')
                   for name, benchmark in [('a', 'libero'), ('b', 'maniskill'), ('c', 'libero')]]
    monkeypatch.setattr(catalog, 'recipe_definitions', lambda: definitions)
    original = catalog.get_catalog
    scoped = ContextVar('display-scope', default=False)
    boundary = threading.Barrier(2, timeout=5)
    groups = []

    def group(config, *, recipe_ids, data_root):
        assert scoped.get() and data_root == tmp_path
        groups.append(tuple(recipe_ids))
        boundary.wait()
        return {'items': [{**row, 'available': True} for row, _ in definitions if row['id'] in recipe_ids]}

    monkeypatch.setattr(catalog, 'get_catalog', group)
    token = scoped.set(True)
    try:
        result = original(refresh=True, parallel_display=True, data_root=tmp_path)
    finally:
        scoped.reset(token)
    assert set(groups) == {('a', 'c'), ('b',)}
    assert [row['id'] for row in result['items']] == ['a', 'b', 'c']


def test_scan_hashes_shared_bytes_once_and_detects_changes_before_publication(tmp_path, monkeypatch):
    from local_platform.data_assets import source_integrity
    from local_platform.generation import source_replay
    path = tmp_path / 'shared'
    path.write_bytes(b'old')
    fixed_stamp = display.file_stamp(path)
    monkeypatch.setattr(display, 'file_stamp', lambda _: fixed_stamp)
    calls = []
    original = source_integrity.file_hash

    def counted(filename):
        calls.append(filename)
        return original(filename)

    monkeypatch.setattr(source_integrity, 'file_hash', counted)
    with pytest.raises(ValueError, match='before catalog publication'), display._advisory_file_hashes():
        retained_alias = source_replay.file_hash
        assert retained_alias(path) == source_integrity.file_hash(path)
        assert len(calls) == 1
        stamp = path.stat()
        path.write_bytes(b'new')
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert retained_alias(path) == hashlib.sha256(b'new').hexdigest() and len(calls) == 2


def test_source_scan_shares_directory_watches_and_never_caches_unwatched_files(tmp_path, monkeypatch):
    from local_platform.data_assets import source_integrity
    paths = [tmp_path / name for name in ('a', 'b', 'other/c')]
    paths[-1].parent.mkdir()
    for path in paths:
        path.write_bytes(b'old')
    watched, reads = [], []
    original = source_integrity.file_hash

    def watch(self, path):
        watched.append(path)
        if path == paths[-1].parent:
            raise OSError(errno.ENOSPC, 'watch quota exhausted')

    def counted(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(display.FileChanges, 'watch', watch)
    monkeypatch.setattr(source_integrity, 'file_hash', counted)
    with display._advisory_file_hashes():
        for path in paths:
            for _ in range(2):
                assert source_integrity.file_hash(path) == hashlib.sha256(b'old').hexdigest()
    assert watched.count(tmp_path) == 1
    assert reads == [*paths, paths[-1]]


def test_partial_scan_after_restart_keeps_the_restored_snapshot_age(recipes):
    data, _, calls, context, save = recipes
    before = save()
    index = index_path(data, 'second')
    index.parent.mkdir(parents=True)
    index.write_text('{}')
    cache = display.DurableCatalogDisplay(LocalScan(), context, data / 'catalog-display')
    try:
        partial = settled(cache)
        assert calls[-1] == ['second'] and partial['items'][1]['available']
        status = partial['catalog_status']
        assert status['state'] == 'ready' and status['cached'] and status['stale']
        assert status['checked_at'] == before['catalog_status']['checked_at']
    finally:
        cache.close()
    restored = display.DurableCatalogDisplay(LocalScan(), context, data / 'catalog-display')
    try:
        status = settled(restored)['catalog_status']
        assert status['cached'] and status['checked_at'] == before['catalog_status']['checked_at']
        assert calls[-1] == ['second']
        restored.read(refresh=True)
        fresh = settled(restored)['catalog_status']
        assert calls[-1] == ['first', 'second', 'third']
        assert not fresh['cached'] and not fresh['stale'] and fresh['checked_at'] > status['checked_at']
    finally:
        restored.close()


def test_explicit_refresh_of_changed_restored_recipes_checks_all_rows(recipes):
    data, _, calls, context, save = recipes
    before = save()
    index = index_path(data, 'second')
    index.parent.mkdir(parents=True)
    index.write_text('{}')
    restored = display.DurableCatalogDisplay(LocalScan(), context, data / 'catalog-display')
    try:
        restored.read(refresh=True)
        fresh = settled(restored)['catalog_status']
        assert calls == [['first', 'second', 'third']] * 2
        assert not fresh['cached'] and not fresh['stale']
        assert fresh['checked_at'] > before['catalog_status']['checked_at']
    finally:
        restored.close()


def test_full_only_loader_reports_the_time_of_its_new_scan(recipes):
    data, _, calls, context, save = recipes
    before = save()
    changed = index_path(data, 'second')
    changed.parent.mkdir(parents=True)
    changed.write_text('{}')

    def full_scan(config):
        return display._native_catalog_loader(config, refresh=True, data_root=str(data), parallel_display=True)

    cache = display.DurableCatalogDisplay(full_scan, context, data / 'catalog-display')
    try:
        state = settled(cache)['catalog_status']
        assert calls == [['first', 'second', 'third']] * 2
        assert not state['cached'] and state['checked_at'] > before['catalog_status']['checked_at']
    finally:
        cache.close()


def test_full_refresh_requested_during_an_incremental_scan_runs_once(recipes):
    data, _, calls, context, save = recipes
    before = save()
    changed = index_path(data, 'first')
    changed.parent.mkdir(parents=True)
    changed.write_text('{}')
    started, release = threading.Event(), threading.Event()

    class PausedScan(LocalScan):
        def load(self, context, key, *, recipe_indices=None):
            if recipe_indices is not None:
                started.set()
                assert release.wait(5)
            return super().load(context, key, recipe_indices=recipe_indices)

    cache = display.DurableCatalogDisplay(PausedScan(), context, data / 'catalog-display')
    try:
        cache.read()
        assert started.wait(5)
        cache.read(refresh=True)
        cache.read(refresh=True)
        release.set()
        status = settled(cache)['catalog_status']
        assert calls == [['first', 'second', 'third'], ['first'], ['first', 'second', 'third']]
        assert not status['cached'] and status['checked_at'] > before['catalog_status']['checked_at']
    finally:
        release.set()
        cache.close()


def test_live_partial_scan_keeps_the_ttl_of_the_rows_it_did_not_recheck(recipes):
    data, _, calls, context, _ = recipes
    clock = [0.]
    cache = display.DurableCatalogDisplay(LocalScan(), context, data / 'catalog-display',
                                          ttl_seconds=60., clock=lambda: clock[0])
    try:
        full = settled(cache)['catalog_status']
        clock[0] = 30.
        index = index_path(data, 'second')
        index.parent.mkdir(parents=True)
        index.write_text('{}')
        partial = settled(cache)['catalog_status']
        assert calls == [['first', 'second', 'third'], ['second']]
        assert not partial['cached'] and not partial['stale'] and partial['checked_at'] == full['checked_at']
        clock[0] = 60.
        assert cache.read()['catalog_status']['stale']
    finally:
        cache.close()
