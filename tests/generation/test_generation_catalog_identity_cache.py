"""Catalog caching must not hide mutations from the existing identity readers."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import threading
import time

import pytest

from local_platform.generation import catalog_identity_cache as cache
from local_platform.native.content import digest


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def overwrite_same_time(path, contents):
    before = path.stat()
    path.write_bytes(contents)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    monkeypatch.setattr(cache, 'CACHE', cache.IdentityCache())


def test_singleflight_copies_success_and_refresh_reads_again(tmp_path):
    target = tmp_path / 'data'; target.write_text('bytes')
    identity = cache.IdentityCache(); calls = []
    def load():
        calls.append(1); time.sleep(.02)
        return {'nested': {'sha': sha(target)}}
    def read():
        return identity.read('test', {'runtime': 'one'}, lambda: cache.watch(trees=[tmp_path]), load)
    with ThreadPoolExecutor(max_workers=8) as pool:
        values = list(pool.map(lambda _: read(), range(8)))
    assert len(calls) == 1
    values[0]['nested']['sha'] = 'caller mutation'
    assert read() == values[1]
    identity.clear()
    assert read() == values[1] and len(calls) == 2
    assert not identity._locks


def test_clear_during_inflight_read_does_not_repopulate_cache(tmp_path):
    target = tmp_path / 'data'; target.write_text('bytes')
    identity = cache.IdentityCache(); entered = threading.Event(); proceed = threading.Event(); calls = []
    def load():
        calls.append(1); entered.set(); assert proceed.wait(2)
        return {'sha': sha(target)}
    def read():
        return identity.read('test', {}, lambda: cache.watch(trees=[tmp_path]), load)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(read)
        assert entered.wait(2)
        identity.clear(); proceed.set(); future.result()
    read()
    assert len(calls) == 2


@pytest.mark.parametrize('change', ['same_size_mtime', 'replace_inode', 'new_file', 'delete_file', 'rename', 'new_directory'])
def test_complete_tree_watch_invalidates_each_mutation(tmp_path, change):
    target = tmp_path / 'a'; target.write_bytes(b'old')
    (tmp_path / 'remove').write_bytes(b'x')
    identity = cache.IdentityCache(); calls = []
    def load():
        calls.append(1); return {'read': len(calls)}
    def read():
        return identity.read('test', {}, lambda: cache.watch(trees=[tmp_path]), load)
    assert read() == read() == {'read': 1}
    if change == 'same_size_mtime': overwrite_same_time(target, b'new')
    elif change == 'replace_inode':
        other = tmp_path / 'other'; other.write_bytes(b'old'); other.replace(target)
    elif change == 'new_file': (tmp_path / 'new').write_text('new')
    elif change == 'delete_file': (tmp_path / 'remove').unlink()
    elif change == 'rename': target.rename(tmp_path / 'renamed')
    else: (tmp_path / 'empty').mkdir()
    assert read() == {'read': 2}


def test_nested_ancestor_symlink_rebind_and_target_changes_are_watched(tmp_path):
    a, b = tmp_path / 'a', tmp_path / 'b'
    a.mkdir(); b.mkdir()
    (a / 'resource').write_bytes(b'one'); (b / 'resource').write_bytes(b'one')
    middle = tmp_path / 'middle'; middle.symlink_to(a, target_is_directory=True)
    alias = tmp_path / 'alias'; alias.symlink_to(middle, target_is_directory=True)
    selected = alias / 'resource'
    identity = cache.IdentityCache(); calls = []
    def read():
        return identity.read('test', {}, lambda: cache.watch(files=[selected]),
                             lambda: calls.append(1) or {'resolved': str(selected.resolve()), 'sha': sha(selected)})
    first = read(); assert read() == first and len(calls) == 1
    middle.unlink(); middle.symlink_to(b, target_is_directory=True)
    assert read()['resolved'] == str(b / 'resource') and len(calls) == 2
    overwrite_same_time(b / 'resource', b'two')
    assert read()['sha'] != first['sha'] and len(calls) == 3


def test_binding_raw_metadata_and_failures_never_return_previous_success(tmp_path):
    data = tmp_path / 'data'; data.write_text('ok')
    manifest = tmp_path / 'manifest.json'; manifest.write_text('{"v":1}')
    identity = cache.IdentityCache(); calls = []
    def load():
        calls.append(1)
        if data.read_text() != 'ok': raise ValueError('checksum differs')
        return {'read': len(calls)}
    def read(binding):
        return identity.read('source', binding, lambda: cache.watch(files=[data], raw_files=[manifest]), load)
    assert read({'runtime': 1}) == read({'runtime': 1})
    assert read({'runtime': 2})['read'] == 2
    overwrite_same_time(manifest, b'{"v":2}')
    assert read({'runtime': 1})['read'] == 3
    overwrite_same_time(data, b'no')
    for _ in range(2):
        with pytest.raises(ValueError, match='checksum'): read({'runtime': 1})
    assert len(calls) == 5
    overwrite_same_time(data, b'ok')
    assert read({'runtime': 1})['read'] == 6


def test_mutation_during_loader_never_installs_success(tmp_path):
    target = tmp_path / 'file'; target.write_text('before')
    identity = cache.IdentityCache()
    def load():
        value = {'sha': sha(target)}; target.write_text('after'); return value
    with pytest.raises(ValueError, match='changed during'):
        identity.read('test', {}, lambda: cache.watch(trees=[tmp_path]), load)
    assert not identity._entries


def test_unsupported_or_oversized_watch_falls_back_without_caching(tmp_path, monkeypatch):
    (tmp_path / 'a').write_text('a'); calls = []
    monkeypatch.setattr(cache, 'MAX_WATCH_ENTRIES', 1)
    for _ in range(2):
        assert cache.CACHE.read('test', {}, lambda: cache.watch(trees=[tmp_path]), lambda: calls.append(1) or 'fresh') == 'fresh'
    assert len(calls) == 2 and not cache.CACHE._entries


def test_entry_and_byte_limits_evict_without_changing_values():
    identity = cache.IdentityCache(max_entries=1, max_bytes=100)
    calls = []
    for key in ['a', 'b', 'a']:
        assert identity.read('test', key, lambda: 'same', lambda: calls.append(key) or key) == key
    assert calls == ['a', 'b', 'a'] and len(identity._entries) == 1
    identity.read('test', 'large', lambda: 'same', lambda: 'x' * 200)
    assert len(identity._entries) == 1 and identity._bytes <= 100


def test_watch_preserves_symlink_then_parent_path_semantics(tmp_path):
    logical = tmp_path / 'logical'; logical.mkdir()
    physical = tmp_path / 'physical'; (physical / 'deep').mkdir(parents=True)
    (logical / 'resource').write_bytes(b'unrelated')
    actual = physical / 'resource'; actual.write_bytes(b'original')
    (logical / 'link').symlink_to(physical / 'deep', target_is_directory=True)
    selected = logical / 'link/../resource'
    assert selected.resolve() == actual
    before = cache.watch(files=[selected])
    overwrite_same_time(actual, b'modified')
    assert cache.watch(files=[selected]) != before


def test_runtime_provider_source_parameters_are_distinct_cache_bindings(tmp_path):
    target = tmp_path / 'data'; target.write_text('fixed')
    calls = []
    def read(parameters):
        return cache.CACHE.read('source', parameters, lambda: cache.watch(files=[target]),
                               lambda: calls.append(parameters) or len(calls))
    for field in ['runtime', 'provider_code', 'source_record', 'source_path']:
        parameters = {'runtime': 'r1', 'provider_code': 'p1', 'source_record': 's1', 'source_path': '/one'}
        parameters[field] += '-changed'
        assert read(parameters) == read(parameters)
    assert len(calls) == 4


def test_mutation_during_cache_hit_rejects_the_old_value(tmp_path):
    target = tmp_path / 'data'; target.write_text('old')
    identity = cache.IdentityCache()
    snapshot = lambda: cache.watch(files=[target])
    identity.read('test', {}, snapshot, lambda: {'sha': sha(target)})
    calls = []
    def changing_snapshot():
        result = snapshot(); calls.append(1)
        if len(calls) == 1: target.write_text('new')
        return result
    with pytest.raises(ValueError, match='changed during'):
        identity.read('test', {}, changing_snapshot, lambda: pytest.fail('cache should have been hit'))
    assert not identity._entries


def test_equal_integer_stat_stamps_do_not_hide_changed_bytes(tmp_path, monkeypatch):
    target = tmp_path / 'mesh.obj'; target.write_bytes(b'v 0 0 0\n')
    # ext4 can produce identical integer ns stamps for multiple same-tick writes.
    # Make that reproduced condition deterministic instead of timing the kernel.
    monkeypatch.setattr(cache, '_stamp', lambda value: (value.st_dev, value.st_ino, value.st_mode, value.st_size, 1, 1))
    before = cache.watch(files=[target])
    overwrite_same_time(target, b'v 1 0 0\n')
    assert cache.watch(files=[target]) != before


@pytest.fixture
def robocasa_tree(tmp_path, monkeypatch):
    from local_platform.generation import robocasa_sources as source
    from local_platform.data_assets.dataset import atomic_json
    code = tmp_path / 'code'; (code / 'config/generation').mkdir(parents=True)
    directory = tmp_path / '.local-data/source-replay/fixed'
    (directory / 'data/extras/episode_000000').mkdir(parents=True)
    source_file = directory / 'data/original.parquet'; source_file.write_bytes(b'original commands')
    asset = source.manifest_asset_path(source.ASSET_PREFIX + 'textures/object.png', tmp_path)
    asset.parent.mkdir(parents=True); asset.write_bytes(b'original texture')
    bootstrap = source.manifest_asset_path(source.ASSET_PREFIX + 'fixtures/sink/model.xml', tmp_path)
    bootstrap.parent.mkdir(parents=True); bootstrap.write_bytes(b'<mujoco/>')
    def record(path, root):
        name = source.asset_logical_path(path, root) if root == tmp_path else path.relative_to(root).as_posix()
        return dict(path=name, size_bytes=path.stat().st_size, sha256=sha(path))
    semantic = code / 'config/generation/robocasa-bootstrap-assets.json'
    atomic_json(semantic, dict(schema_version='robocasa-bootstrap-assets.v1', task_id='PickPlaceCounterToSink',
                              source_episode_count=108, resources=[record(bootstrap, tmp_path)]))
    index = dict(schema_version='robocasa-source-index.v2', files=[record(source_file, directory / 'data')],
                 assets=[record(asset, tmp_path)], episodes=[dict(key='episode_000000', steps=1, state_width=3)],
                 semantic_assets_sha256=sha(semantic))
    definition = dict(id='fixed', episode_count=1, source_index_sha256=digest(index), semantic_assets_sha256=sha(semantic))
    atomic_json(directory / 'manifest.json', dict(source=definition, index=index))
    atomic_json(code / 'config/generation/robocasa-sources.json', dict(schema_version='robocasa-official-sources.v1', sources=[definition]))
    monkeypatch.setattr(source, 'ROOT', code); monkeypatch.setattr(source, 'SEMANTIC_ASSETS', semantic)
    return source, tmp_path, {'source': source_file, 'asset': asset, 'bootstrap': bootstrap}, directory / 'manifest.json'


@pytest.mark.parametrize('changed', ['source', 'asset', 'bootstrap'])
def test_robocasa_all_fixed_index_bytes_bypass_poisoned_stat_hashes(robocasa_tree, monkeypatch, changed):
    source, root, files, manifest = robocasa_tree
    original_hashes = {str(path): sha(path) for path in files.values()}
    # This models an already populated same-tick stat LRU; waiting cannot repair
    # the key. The original default reader still accepts it, the catalog cannot.
    from local_platform.data_assets import source_integrity
    monkeypatch.setattr(source_integrity, 'cached_hash', lambda path, stamp: original_hashes[path])
    expected = source.source_identity('fixed', root)
    assert cache.robocasa_source_identity(source.source_identity, 'fixed', root) == expected
    target = files[changed]
    overwrite_same_time(target, b'X' + target.read_bytes()[1:])
    assert source.source_identity('fixed', root) == expected
    with pytest.raises(ValueError, match='checksum differs'):
        cache.robocasa_source_identity(source.source_identity, 'fixed', root)


def test_robocasa_metadata_change_during_reader_is_rejected(robocasa_tree):
    source, root, files, manifest = robocasa_tree
    def reader(*args):
        value = source.source_identity(*args)
        manifest.write_bytes(manifest.read_bytes() + b' ')
        return value
    reader.__module__ = source.__name__
    with pytest.raises(ValueError, match='metadata changed'):
        cache.robocasa_source_identity(reader, 'fixed', root)


def test_robocasa_asset_link_rebound_during_fresh_read_is_rejected(robocasa_tree, monkeypatch):
    from local_platform.generation import source_replay
    source, root, files, manifest = robocasa_tree
    logical = files['asset']; physical = logical.with_suffix('.first'); other = logical.with_suffix('.second')
    logical.rename(physical); other.write_bytes(physical.read_bytes()); logical.symlink_to(physical)
    actual = source_replay.checked_file
    def read(path, item, *, fresh=False):
        value = actual(path, item, fresh=fresh)
        if fresh and Path(path) == physical:
            logical.unlink(); logical.symlink_to(other)
        return value
    monkeypatch.setattr(source_replay, 'checked_file', read)
    with pytest.raises(ValueError, match='asset link changed'):
        cache.robocasa_source_identity(source.source_identity, 'fixed', root)


def test_robocasa_earlier_link_rebound_during_later_resource_is_rejected(robocasa_tree, monkeypatch):
    from local_platform.generation import source_replay
    source, root, files, manifest = robocasa_tree
    logical = files['asset']; physical = logical.with_suffix('.first'); other = logical.with_suffix('.second')
    logical.rename(physical); other.write_bytes(physical.read_bytes()); logical.symlink_to(physical)
    actual = source_replay.checked_file
    def read(path, item, *, fresh=False):
        value = actual(path, item, fresh=fresh)
        if fresh and Path(path) == files['bootstrap']:
            logical.unlink(); logical.symlink_to(other)
        return value
    monkeypatch.setattr(source_replay, 'checked_file', read)
    with pytest.raises(ValueError, match='resource link changed'):
        cache.robocasa_source_identity(source.source_identity, 'fixed', root)


@pytest.mark.parametrize('extra', ['file', 'linked_directory', 'episode_directory'])
def test_robocasa_source_inventory_rejects_unindexed_or_linked_entries(robocasa_tree, extra):
    source, root, files, manifest = robocasa_tree
    expected = source.source_identity('fixed', root)
    path = manifest.parent / 'data/extra'
    if extra == 'file': path.write_bytes(b'unindexed source')
    elif extra == 'episode_directory': (manifest.parent / 'data/extras/episode_999999').mkdir()
    else: path.symlink_to(root, target_is_directory=True)
    assert source.source_identity('fixed', root) == expected
    with pytest.raises(ValueError, match='source inventory'):
        cache.robocasa_source_identity(source.source_identity, 'fixed', root)


def test_display_hint_hits_use_stat_but_strict_calls_still_hash(tmp_path, monkeypatch):
    target = tmp_path/'asset.bin'; target.write_bytes(b'old')
    opened, loads = [], []
    original = Path.open
    def tracked(path, *args, **kwargs):
        if path == target: opened.append(path)
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', tracked)
    def loader():
        loads.append(1)
        return {'sha': sha(target)}
    def read():
        return cache.CACHE.read('asset', {}, lambda: cache.watch(files=[target]), loader)
    with cache.display_hints():
        first = read()
        opened.clear()
        assert read() == read() == first
        assert opened == []
        # Display invalidation requires a visible file revision. Two writes on
        # this filesystem can share both ctime and mtime.
        before = target.stat()
        target.write_bytes(b'new')
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        assert read() != first
    opened.clear()
    assert read() == {'sha': hashlib.sha256(b'new').hexdigest()}
    assert len(loads) == 3 and len(opened) >= 3
    overwrite_same_time(target, b'end')
    assert read() == {'sha': hashlib.sha256(b'end').hexdigest()}
