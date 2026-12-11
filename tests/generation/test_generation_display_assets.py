"""Advisory scans reuse assets without changing strict byte verification."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_platform.generation_control import display
from local_platform import robocasa_assets as assets
from tests.generation.test_generation_display import value
from tests.generation.test_generation_display_process import context, worker


@pytest.fixture
def pinned(robocasa_mimicgen_assets_installation, monkeypatch):
    root, trees, external = robocasa_mimicgen_assets_installation
    expected = assets.prepare_manifest(root, workers=1)
    native, calls = assets.identity, []

    def original(runtime_root, **kwargs):
        calls.append((Path(runtime_root).resolve(), deepcopy(kwargs)))
        return native(runtime_root, **kwargs)

    monkeypatch.setattr(assets, 'identity', original)
    return SimpleNamespace(root=root, trees=trees, external=external, expected=expected,
                           checksum=expected['manifest_sha256'], original=original, calls=calls)


def read(fixture, **kwargs):
    return assets.identity(fixture.root, expected_manifest_sha256=fixture.checksum, **kwargs)


def test_twenty_recipes_share_one_fresh_read_and_cannot_mutate_cache(pinned):
    with display._advisory_mimicgen_assets():
        for _ in range(20):
            result = read(pinned)
            assert result == pinned.expected
            result['trees']['robocasa']['path'] = 'caller mutation'
        assert len(pinned.calls) == 1
    assert assets.identity is pinned.original
    assert len(pinned.calls) == 1 and all(kwargs['fresh'] is True for _, kwargs in pinned.calls)
    assert read(pinned) == pinned.expected and len(pinned.calls) == 2


def test_different_roots_are_verified_independently(pinned, tmp_path):
    other = tmp_path / 'other'
    for relative in assets.TREES.values():
        directory = other / relative
        directory.mkdir(parents=True)
        (directory / 'model.xml').write_text('<mujoco/>')
    second = assets.prepare_manifest(other, workers=1)
    with display._advisory_mimicgen_assets():
        assert read(pinned) == pinned.expected
        for _ in range(2):
            assert assets.identity(other, expected_manifest_sha256=second['manifest_sha256']) == second
        assert len(pinned.calls) == 2
    assert [root for root, _ in pinned.calls] == [pinned.root, other]


def test_advisory_asset_reuse_preserves_the_registered_location_policy(pinned, tmp_path):
    with display._advisory_mimicgen_assets():
        assert read(pinned, registered_root=pinned.root) == pinned.expected
        assert read(pinned, portable=True) == pinned.expected
        assert len(pinned.calls) == 1
        with pytest.raises(ValueError, match='relocated|Relocated|binding'):
            read(pinned, registered_root=tmp_path / 'wrong')
        assert read(pinned, registered_root=pinned.root) == pinned.expected
    assert len(pinned.calls) == 2


def test_public_pool_does_not_attest_to_an_explicit_root(pinned, tmp_path):
    with display._advisory_mimicgen_assets():
        assert read(pinned, portable=True) == pinned.expected
        with pytest.raises(ValueError, match='relocated|Relocated|binding'):
            read(pinned, registered_root=tmp_path / 'wrong')


@pytest.mark.parametrize('relocate', [False, True])
def test_catalog_shares_only_verified_assets_between_prepared_and_public_pools(tmp_path, monkeypatch, relocate):
    from local_platform.generation import catalog, catalog_reads

    original = tmp_path / 'original'
    for relative in assets.TREES.values():
        directory = original / relative
        directory.mkdir(parents=True)
        (directory / 'model.xml').write_text('<mujoco/>')
    expected = assets.prepare_manifest(original)
    root = original.rename(tmp_path / 'moved') if relocate else original
    calls, collect = [], assets._collect

    def count(*args, **kwargs):
        calls.append(args[0])
        return collect(*args, **kwargs)

    def apply(self, declaration, recipe, execution, binding):
        options = {'portable': True} if recipe['id'] == 'public' else {'registered_root': original}
        execution['assets'] = assets.identity(root, expected_manifest_sha256=expected['manifest_sha256'], **options)
        return ''

    rows = [({'benchmark_id': 'robocasa', 'id': key, 'task_id': 'unit', 'provider': 'fixture',
              'method': 'DEMO_AUGMENT', 'robot_id': 'unit'}, 'robocasa_mimicgen') for key in ('prepared', 'public')]
    monkeypatch.setattr(assets, '_collect', count)
    monkeypatch.setattr(catalog, 'recipe_definitions', lambda: rows)
    monkeypatch.setattr(catalog, 'provider_reads', lambda provider: {})
    monkeypatch.setattr(catalog, 'code_identity', lambda provider: 'fixture')
    monkeypatch.setattr(catalog, '_runtime', lambda *args: {'available': True})
    monkeypatch.setattr(catalog_reads.CatalogReads, 'apply', apply)
    for _ in range(2):
        items = catalog.get_catalog(recipe_ids=['prepared', 'public'])['items']
        first, second = (item['execution']['assets'] for item in items)
        assert first == second and first is not second and first['assets_verified']
    assert calls == [root, root]


def test_different_manifest_cannot_reuse_first_success(pinned):
    manifest = pinned.root / assets.MANIFEST
    with pytest.raises(ValueError, match='tree changed'):
        with display._advisory_mimicgen_assets():
            read(pinned)
            raw = manifest.read_bytes() + b'\n'
            manifest.write_bytes(raw)
            checksum = hashlib.sha256(raw).hexdigest()
            assert assets.identity(pinned.root, expected_manifest_sha256=checksum)['manifest_sha256'] == checksum
            assert len(pinned.calls) == 2
    assert assets.identity is pinned.original


@pytest.mark.parametrize('kwargs', [{'fresh': False}, {'fresh': 1}, {'workers': 0}, {'workers': True}])
def test_manifest_only_and_invalid_parameters_keep_original_semantics(pinned, kwargs):
    with display._advisory_mimicgen_assets():
        for _ in range(2):
            if kwargs == {'fresh': False}:
                assert read(pinned, **kwargs)['assets_verified'] is False
            else:
                with pytest.raises(ValueError):
                    read(pinned, **kwargs)
    assert len(pinned.calls) == 2 and assets.identity is pinned.original


def test_failed_first_read_is_not_cached(pinned, monkeypatch):
    attempts = []

    def intermittent(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise ValueError('first read failed')
        return pinned.original(*args, **kwargs)

    monkeypatch.setattr(assets, 'identity', intermittent)
    with display._advisory_mimicgen_assets():
        with pytest.raises(ValueError, match='first read failed'):
            read(pinned)
        assert read(pinned) == read(pinned) == pinned.expected
    assert len(attempts) == 2 and assets.identity is intermittent


def test_catalog_exception_restores_reader_without_finishing_failed_scan(pinned):
    with pytest.raises(RuntimeError, match='catalog failed'):
        with display._advisory_mimicgen_assets():
            read(pinned)
            raise RuntimeError('catalog failed')
    assert assets.identity is pinned.original and len(pinned.calls) == 1


@pytest.mark.parametrize('change', ['same_stamp_content', 'leaf', 'link', 'manifest'])
def test_changed_assets_abort_worker_without_publishing(pinned, monkeypatch, change):
    if change == 'same_stamp_content':
        # Some filesystems leave ctime unchanged for writes in the same tick.
        stamp = assets._stamp
        monkeypatch.setattr(assets, '_stamp', lambda value: stamp(value)[:-1] + (0,))
    ctx = context()

    def catalog(*args, **kwargs):
        read(pinned)
        if change == 'same_stamp_content':
            path = pinned.external / 'mesh.obj'
            old = path.stat()
            path.write_bytes(path.read_bytes().replace(b'1', b'2'))
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
        elif change == 'leaf':
            (pinned.trees['robocasa'] / 'added.xml').write_text('<mujoco/>')
        elif change == 'link':
            target = pinned.root / 'other-models'
            target.mkdir()
            (target / 'mesh.obj').write_bytes((pinned.external / 'mesh.obj').read_bytes())
            link = pinned.trees['robocasa'] / 'linked'
            link.unlink(); link.symlink_to(target, target_is_directory=True)
        else:
            path = pinned.root / assets.MANIFEST
            path.write_bytes(path.read_bytes() + b'\n')
        return value()

    monkeypatch.setattr(display, '_native_catalog_loader', catalog)
    monkeypatch.setattr(display, 'display_context', lambda *args: ctx)
    code, out, err = worker(monkeypatch, display.encoded(
        {'protocol': display.SCAN_PROTOCOL, 'key': display.digest(ctx), 'context': ctx}))
    assert code == 1 and not out and err
    assert assets.identity is pinned.original and len(pinned.calls) == 1
    if change == 'same_stamp_content':
        assert 'tree changed' in err


def test_file_stamp_change_with_unchanged_bytes_fails_closed(pinned):
    with pytest.raises(ValueError, match='tree changed during scanning'):
        with display._advisory_mimicgen_assets():
            read(pinned)
            path = pinned.external / 'mesh.obj'
            stamp = path.stat()
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1000000))
    assert assets.identity is pinned.original and len(pinned.calls) == 1


@pytest.mark.parametrize('strict', [False, True])
def test_only_advisory_worker_enters_asset_scope(pinned, monkeypatch, strict):
    ctx = context()

    def catalog(*args, **kwargs):
        assert (assets.identity is pinned.original) is strict
        for _ in range(3):
            read(pinned)
        return dict(value(), schema_version='generation-catalog.v1')

    monkeypatch.setattr(display, '_native_catalog_loader', catalog)
    monkeypatch.setattr(display, 'display_context', lambda *args: ctx)
    protocol = display.STRICT_SCAN_PROTOCOL if strict else display.SCAN_PROTOCOL
    code, out, err = worker(monkeypatch, display.encoded(
        {'protocol': protocol, 'key': display.digest(ctx), 'context': ctx}))
    assert code == 0 and not err and json.loads(out)['protocol'] == protocol
    assert len(pinned.calls) == (3 if strict else 1)
    assert assets.identity is pinned.original


def test_selected_recipe_resolver_never_enters_advisory_scope(pinned, monkeypatch, tmp_path, execution_capacity):
    def forbidden():
        pytest.fail('Selected execution entered advisory asset scope')

    def resolve(recipe_id):
        assert assets.identity is pinned.original
        read(pinned)
        return {'id': recipe_id}

    monkeypatch.setattr(display, '_advisory_mimicgen_assets', forbidden)
    manager = SimpleNamespace(directory=tmp_path / 'service', config=lambda: {},
                              compute_lock=execution_capacity, terminate=lambda p: None)
    service = display.DisplayGenerationService(manager, lambda: value(), recipe_resolver=resolve,
                                               display_loader=display._native_catalog_loader)
    try:
        assert service._current_recipe('selected') == service._current_recipe('selected') == {'id': 'selected'}
        assert len(pinned.calls) == 2
    finally:
        service.close()
