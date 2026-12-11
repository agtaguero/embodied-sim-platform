"""Durable advisory display must never replace fresh execution admission."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import json
import os
import sys
import threading
import time
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.generation_control import display
from local_platform.generation_control.service import GenerationService


def value(name='recipe'):
    return {'items': [{'id': name, 'available': True, 'execution': {'secret': 'large-index'},
                       'validation_evidence': {'large': [1, 2, 3]}}],
            'coverage': [{'benchmark_id': 'unit', 'validated_script_tasks': 1,
                          'implemented_policy_tasks': 2, 'validated_policy_tasks': 1, 'private': 'drop'}]}


def context(version='A'):
    return {'config': {'version': version}, 'code': 'code', 'root': 'runtime', 'data': 'data'}


def settled(cache, timeout=4):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = cache.read()
        if not result['catalog_status']['refreshing']:
            return result
        time.sleep(.005)
    raise AssertionError('Mock display did not settle')


@pytest.mark.parametrize('robots', [
    'panda', ['panda'], ['panda_wristcam', 'panda_wristcam'], ['r' * 128] * 16,
])
def test_projection_preserves_bounded_robot_lists_through_persistent_display(tmp_path, robots):
    source = value('dual-robot')
    source['items'][0].update(robot_id=deepcopy(robots), description='Native robot binding')
    projected = display.projection(source)
    assert projected['items'][0] == {
        'id': 'dual-robot', 'available': True, 'robot_id': robots, 'description': 'Native robot binding'}
    assert source['items'][0]['execution'] == {'secret': 'large-index'}
    if isinstance(robots, list):
        source['items'][0]['robot_id'][0] = 'changed-source'
        assert projected['items'][0]['robot_id'] == robots
    store = display.DisplayStore(tmp_path/'cache')
    key = display.digest(context())
    checked = datetime.now(timezone.utc).isoformat()
    store.write(key, projected, checked)
    restored, restored_at = store.read(key)
    assert restored == projected and restored_at == checked
    assert restored['items'][0]['robot_id'] == robots
    if isinstance(robots, list):
        restored['items'][0]['robot_id'][0] = 'changed-reader'
        assert store.read(key)[0]['items'][0]['robot_id'] == robots


@pytest.mark.parametrize('robots', [
    [], ['panda'] * 17, [''], ['r' * 129], ['panda', ''], ['panda', 1],
    ['panda', True], ['panda', None], [['panda']], [{'uid': 'panda'}], ('panda', 'panda'),
])
def test_projection_rejects_invalid_robot_lists(robots):
    source = value()
    source['items'][0]['robot_id'] = robots
    with pytest.raises(ValueError, match='Invalid catalog display recipe'):
        display.projection(source)


@pytest.mark.parametrize('field', ['description', 'name', 'control_mode', 'validation_note'])
def test_projection_does_not_allow_lists_in_other_public_fields(field):
    source = value()
    source['items'][0].update(robot_id=['panda_wristcam', 'panda_wristcam'])
    source['items'][0][field] = ['panda', 'panda']
    with pytest.raises(ValueError, match='Invalid catalog display recipe'):
        display.projection(source)


def test_restart_returns_history_while_slow_singleflight_refreshes(tmp_path):
    cache = display.DurableCatalogDisplay(lambda cfg: value('old'), context, tmp_path/'cache')
    original = settled(cache); cache.close()
    disk = json.loads((tmp_path/'cache/last-success.json').read_text())
    assert disk['catalog']['items'] == [{'id': 'old', 'available': True}]
    expected_coverage = [{'benchmark_id': 'unit', 'validated_script_tasks': 1,
                          'implemented_policy_tasks': 2, 'validated_policy_tasks': 1}]
    assert original['coverage'] == disk['catalog']['coverage'] == expected_coverage
    assert 'execution' not in (tmp_path/'cache/last-success.json').read_text()
    entered, release = threading.Event(), threading.Event()
    calls = []
    def loader(cfg):
        calls.append(cfg); entered.set(); assert release.wait(4)
        return value('new')
    cache = display.DurableCatalogDisplay(loader, context, tmp_path/'cache')
    try:
        with ThreadPoolExecutor(8) as pool:
            first = pool.submit(cache.read).result(timeout=1)
            assert first['items'] == original['items']
            assert first['coverage'] == expected_coverage
            assert first['catalog_status'] == dict(state='ready', checked_at=original['catalog_status']['checked_at'],
                error=None, refreshing=False, cached=True, stale=True, storage_error=None, checked_recipe_count=1)
            assert not entered.is_set()
            cache.read(refresh=True)
            assert entered.wait(1)
            reads = [pool.submit(cache.read, refresh=True) for _ in range(20)]
            assert all(f.result(timeout=1)['catalog_status']['cached'] for f in reads)
            assert calls == [{'version': 'A'}]
            first['items'][0]['available'] = False
            assert cache.read()['items'][0]['available']
    finally: release.set()
    fresh = settled(cache)
    assert fresh['items'][0]['id'] == 'new'
    assert fresh['coverage'] == expected_coverage
    assert not fresh['catalog_status']['cached'] and not fresh['catalog_status']['stale']
    cache.close()


def test_changed_context_never_displays_or_overwrites_old_key_result(tmp_path):
    current = [context()]; calls = []; old_entered, old_release = threading.Event(), threading.Event()
    def loader(cfg):
        calls.append(cfg['version'])
        if cfg['version'] == 'A':
            old_entered.set(); assert old_release.wait(3)
        return value(cfg['version'])
    cache = display.DurableCatalogDisplay(loader, lambda: deepcopy(current[0]), tmp_path/'cache')
    try:
        cache.read(); assert old_entered.wait(1)
        current[0] = context('B')
        new = cache.read(); assert not new['items'] and new['catalog_status']['refreshing']
        assert calls == ['A']
    finally: old_release.set()
    assert settled(cache)['items'][0]['id'] == 'B'
    record = json.loads((tmp_path/'cache/last-success.json').read_text())
    assert record['key'] == display.digest(context('B'))
    assert calls == ['A', 'B']
    cache.close()


def test_epoch_invalidates_even_config_aba_and_close_drops_inflight_write(tmp_path):
    entered, release = threading.Event(), threading.Event()
    def loader(cfg): entered.set(); assert release.wait(3); return value()
    cache = display.DurableCatalogDisplay(loader, context, tmp_path/'cache')
    cache.read(); assert entered.wait(1)
    cache.invalidate(); cache.close(); release.set()
    time.sleep(.03)
    assert not (tmp_path/'cache/last-success.json').exists()
    assert cache.read(refresh=True)['catalog_status']['state'] == 'error'
    assert cache.read()['items'] == []


def test_live_key_change_without_read_cannot_publish_inflight_result(tmp_path):
    current = [context()]; entered, release = threading.Event(), threading.Event()
    def loader(cfg): entered.set(); assert release.wait(3); return value(cfg['version'])
    cache = display.DurableCatalogDisplay(loader, lambda: current[0], tmp_path/'cache')
    cache.read(); assert entered.wait(1); current[0] = context('B'); release.set()
    time.sleep(.03)
    assert not (tmp_path/'cache/last-success.json').exists()
    cache.close()


def test_expired_display_stays_stale_until_explicit_refresh(tmp_path):
    clock, calls = [0.], []

    def loader(cfg):
        calls.append(cfg)
        return value(str(len(calls)))

    cache = display.DurableCatalogDisplay(loader, context, tmp_path/'cache',
                                          ttl_seconds=60., clock=lambda: clock[0])
    try:
        fresh = settled(cache)
        assert not fresh['catalog_status']['stale']
        clock[0] = 60.
        for _ in range(4):
            expired = cache.read()
            assert expired['items'] == fresh['items']
            assert expired['catalog_status']['stale']
            assert not expired['catalog_status']['refreshing']
        assert len(calls) == 1
        cache.read(refresh=True)
        refreshed = settled(cache)
        assert refreshed['items'][0]['id'] == '2'
        assert not refreshed['catalog_status']['stale']
        assert len(calls) == 2
    finally:
        cache.close()


def test_failed_refresh_retains_history_and_completion_ttl(tmp_path):
    clock = [0.]; mode = ['good']; calls = []
    def loader(cfg):
        calls.append(mode[0]); clock[0] += 120
        if mode[0] == 'error': raise ValueError('source changed')
        return value()
    cache = display.DurableCatalogDisplay(loader, context, tmp_path/'cache', clock=lambda: clock[0])
    good = settled(cache); original = (tmp_path/'cache/last-success.json').read_bytes()
    assert not good['catalog_status']['stale']
    for _ in range(4): cache.read()
    assert calls == ['good']
    mode[0] = 'error'; cache.read(refresh=True); failed = settled(cache)
    assert failed['items'] == good['items']
    assert failed['catalog_status']['checked_at'] == good['catalog_status']['checked_at']
    assert failed['catalog_status']['error'] == 'source changed'
    assert failed['catalog_status']['stale']
    assert (tmp_path/'cache/last-success.json').read_bytes() == original
    for _ in range(4): cache.read()
    assert calls == ['good','error']
    cache.close()


@pytest.mark.parametrize('kind', ['truncated', 'oversized', 'schema', 'checksum', 'private', 'wrong-key', 'future'])
def test_invalid_persistent_input_is_ignored(tmp_path, kind):
    store = display.DisplayStore(tmp_path/'cache')
    key = display.digest(context()); checked = datetime.now(timezone.utc).isoformat()
    store.write(key, display.projection(value()), checked)
    path=tmp_path/'cache/last-success.json'; record=json.loads(path.read_text())
    if kind == 'truncated': path.write_text('{')
    elif kind == 'oversized': path.write_bytes(b'x' * (display.MAX_STORE_BYTES + 1))
    else:
        if kind == 'schema': record['schema_version'] = 'other'
        elif kind == 'checksum': record['sha256'] = 'wrong'
        elif kind == 'private':
            record['catalog']['items'][0]['execution'] = {'injected': 'never-admission'}
            record['sha256'] = display.digest(record['catalog'])
        elif kind == 'wrong-key': record['key'] = 'other'
        else: record['checked_at'] = '2999-01-01T00:00:00+00:00'
        path.write_text(json.dumps(record))
    assert store.read(key) is None


@pytest.mark.parametrize('kind', ['directory', 'ancestor', 'file', 'fifo'])
def test_store_refuses_symlinks_and_special_files_without_touching_targets(tmp_path, kind):
    target = tmp_path/'outside'; target.mkdir(); sentinel = target/'last-success.json'; sentinel.write_text('unchanged')
    directory = tmp_path/'cache'
    if kind == 'directory': directory.symlink_to(target, target_is_directory=True)
    elif kind == 'ancestor':
        (tmp_path/'alias').symlink_to(target, target_is_directory=True); directory = tmp_path/'alias/cache'
    else:
        directory.mkdir()
        if kind == 'file': (directory/'last-success.json').symlink_to(sentinel)
        else: os.mkfifo(directory/'last-success.json')
    store = display.DisplayStore(directory)
    assert store.read('key') is None
    with pytest.raises((OSError, ValueError)):
        store.write('key', display.projection(value()), datetime.now(timezone.utc).isoformat())
    assert sentinel.read_text() == 'unchanged'
    assert not (target/'cache').exists()


def test_disk_failure_does_not_discard_successful_memory_display(tmp_path, monkeypatch):
    cache = display.DurableCatalogDisplay(lambda cfg: value(), context, tmp_path/'cache')
    monkeypatch.setattr(cache._store, 'write', lambda *args, **kwargs: (_ for _ in ()).throw(OSError('read-only disk')))
    result = settled(cache)
    assert result['items'][0]['available']
    assert result['catalog_status']['state'] == 'ready'
    assert 'read-only' in result['catalog_status']['storage_error']
    cache.close()


def test_display_context_covers_all_registered_repository_inputs(tmp_path):
    context = display.display_context({}, tmp_path)
    assert len(context['code_sha256']) == 64
    assert all(len(value) == 64 for value in context['recipe_evidence'].values())


def test_display_context_checks_small_code_gate_config_and_root_without_native(tmp_path, monkeypatch):
    from local_platform.generation import catalog
    paths = ['local_platform/benchmarks/catalog.py', 'local_platform/generation_control/display.py',
             'local_platform/read_cache.py', 'local_platform/native/file_changes.py',
             'local_platform/generation/unit.py', 'config/generation/capability-gate.json',
             'config/generation/registry.json']
    for name in paths:
        path=tmp_path/name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text('{}')
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path/'runtime')
    monkeypatch.setattr(catalog, 'probe', lambda *a, **kw: pytest.fail('Display key probed native packages'))
    parsed = []
    original_gate = display._gate_bindings

    def tracked_gate(raw, checksum):
        parsed.append(checksum)
        return original_gate(raw, checksum)

    monkeypatch.setattr(display, '_GATE_BINDINGS', display.ReadCache())
    monkeypatch.setattr(display, '_gate_bindings', tracked_gate)
    stamps = {tmp_path / name: display.file_stamp(tmp_path / name) for name in paths}
    monkeypatch.setattr(display, 'file_stamp', stamps.__getitem__)
    before = display.display_context({}, tmp_path/'data', root=tmp_path)
    assert len(parsed) == 1
    assert display.display_context({}, tmp_path/'data', root=tmp_path) == before
    assert len(parsed) == 1
    for name in paths:
        path=tmp_path/name; original=path.stat(); path.write_text('[]'); os.utime(path, ns=(original.st_atime_ns,original.st_mtime_ns))
        assert display.display_context({}, tmp_path/'data', root=tmp_path) != before
        path.write_text('{}')
    assert display.display_context({'x': 1}, tmp_path/'data', root=tmp_path) != before
    assert display.display_context({}, tmp_path/'other-data', root=tmp_path) != before
    for variable in ('LD_LIBRARY_PATH', 'SIM_PLATFORM_MESA_DRI_LIBRARY'):
        with monkeypatch.context() as environment:
            environment.setenv(variable, '/isolated/other-renderer')
            changed = display.display_context({}, tmp_path/'data', root=tmp_path)
            assert changed != before and '/isolated/other-renderer' not in str(changed)
    monkeypatch.setattr(catalog, 'runtime_root', lambda: tmp_path/'other-runtime')
    assert display.display_context({}, tmp_path/'data', root=tmp_path) != before


def test_subclass_keeps_strict_methods_and_never_reads_display_for_plan_submit(tmp_path, monkeypatch, execution_capacity):
    monkeypatch.setattr(display, 'display_context', lambda *args: context())
    recipe={'id':'unit-script','benchmark_id':'unit','task_id':'unit-task','backend_id':'unit',
        'method':'SCRIPT_PLANNER','provider':'test_provider','release':'test.v1','available':True,
        'robot_id':'unit','control_mode':'joint_position','identity_sha256':'one','execution':{'python':sys.executable}}
    manager=SimpleNamespace(directory=tmp_path, config=lambda:{}, compute_lock=execution_capacity, terminate=lambda p:None)
    calls=[]
    def resolver(name): calls.append(name); return deepcopy(recipe)
    service=display.DisplayGenerationService(manager, lambda:{'items':[deepcopy(recipe)]}, recipe_resolver=resolver)
    assert display.DisplayGenerationService.create_plan is GenerationService.create_plan
    assert display.DisplayGenerationService.submit is GenerationService.submit
    assert service.catalog()=={'items':[recipe]}
    assert service._strict_reads is None
    try:
        settled(service.display)
        service.display.read=lambda **kw:pytest.fail('Strict admission used display cache')
        recipe.update(available=False, reason='source changed')
        assert service.create_plan({'recipe_id':'unit-script'})['status']=='BLOCKED'
        recipe['available']=True
        ready=service.create_plan({'recipe_id':'unit-script'}); assert ready['status']=='READY'
        recipe['identity_sha256']='two'
        with pytest.raises(HTTPException) as exc:service.submit(ready['id'])
        assert exc.value.status_code==409 and calls==['unit-script']*3
        assert service.list_jobs()['items']==[]
    finally:service.close()


@pytest.mark.parametrize('state', ['loading', 'error'])
def test_native_snapshot_exposes_only_unchecked_definitions_until_scan_finishes(tmp_path, monkeypatch, state, execution_capacity):
    manager = SimpleNamespace(directory=tmp_path, config=lambda: {},
        compute_lock=execution_capacity, terminate=lambda process: None)
    service = display.DisplayGenerationService(manager, lambda: pytest.fail('Full catalog read'),
        recipe_resolver=lambda name: None, display_loader=display._native_catalog_loader)
    empty = {'schema_version': 'generation-catalog.v1', 'items': [], 'coverage': [],
        'catalog_status': {'state': state, 'refreshing': state == 'loading', 'checked_recipe_count': 0,
            'checked_at': None, 'error': 'scan failed' if state == 'error' else None}}
    monkeypatch.setattr(service.display, 'read', lambda **kwargs: deepcopy(empty))
    try:
        result = service.catalog_snapshot()
        assert len(result['items']) == 454
        assert all(item['available'] is False and item['validation_status'] == 'unverified'
                   for item in result['items'])
        assert all(not {'execution', 'identity_sha256', 'validation_evidence', 'dependencies_ready'} & item.keys()
                   for item in result['items'])
        assert result['coverage'] == []
        assert result['catalog_status'] == dict(empty['catalog_status'], declared_only=True)
        assert service.display._value is None
        assert not (tmp_path/'catalog-display/last-success.json').exists()
        # A checked result is returned intact, never mixed with declarations.
        checked = display.projection(value())
        checked['catalog_status'] = {'state': 'ready', 'refreshing': False, 'checked_recipe_count': len(checked['items'])}
        monkeypatch.setattr(service.display, 'read', lambda **kwargs: deepcopy(checked))
        assert service.catalog_snapshot() == checked
    finally:
        service.close()
    monkeypatch.setattr(service.display, 'read', lambda **kwargs: deepcopy(empty))
    assert service.catalog_snapshot() == empty


def test_settings_invalidation_during_key_read_cannot_restore_previous_display(tmp_path):
    state = [context('A')]
    blocked = [False]
    key_entered, key_release, scan_release = threading.Event(), threading.Event(), threading.Event()
    def current():
        captured = deepcopy(state[0])
        if blocked[0]:
            blocked[0] = False; key_entered.set(); assert key_release.wait(3)
        return captured
    def loader(cfg):
        if cfg['version'] == 'B': assert scan_release.wait(3)
        return value(cfg['version'])
    cache = display.DurableCatalogDisplay(loader, current, tmp_path/'cache')
    assert settled(cache)['items'][0]['id'] == 'A'
    try:
        blocked[0] = True
        with ThreadPoolExecutor(1) as pool:
            pending = pool.submit(cache.read)
            assert key_entered.wait(1)
            state[0] = context('B'); cache.invalidate(); key_release.set()
            result = pending.result(timeout=1)
            assert result['items'] == [] and result['catalog_status']['checked_at'] is None
    finally:
        key_release.set(); scan_release.set()
    assert settled(cache)['items'][0]['id'] == 'B'
    cache.close()


def test_ordinary_display_polls_reuse_context_but_refresh_reads_fresh(tmp_path):
    calls = []
    hint = ['settings-a']
    clock = [0.]
    def key():
        calls.append(hint[0])
        return context(hint[0])
    cache = display.DurableCatalogDisplay(lambda _: value(), key, tmp_path/'cache',
        clock=lambda: clock[0], context_hint=lambda: hint[0])
    try:
        cache.read()
        wait_ready = time.monotonic() + 3
        while cache.read()['catalog_status']['refreshing']:
            assert time.monotonic() < wait_ready
            time.sleep(.01)
        count = len(calls)
        cache.read()
        clock[0] += 4
        cache.read()
        assert len(calls) == count
        hint[0] = 'settings-b'
        cache.read()
        assert 'settings-b' in calls
        count = len(calls)
        cache.read(refresh=True)
        assert len(calls) > count
    finally:
        cache.close()


def test_conditional_catalog_skips_row_copy_and_observes_publication_and_invalidation(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def scan(_config):
        entered.set()
        release.wait(5)
        return value('loaded')

    cache = display.DurableCatalogDisplay(scan, lambda: {'config': {}}, tmp_path)
    try:
        first = cache.read()
        assert entered.wait(2)
        pending = cache.read(known_revision=first['catalog_revision'])
        assert pending['unchanged'] and pending['catalog_status']['refreshing']
        assert 'items' not in pending and 'coverage' not in pending
        release.set()
        ready = settled(cache)
        revision = ready['catalog_revision']
        assert cache.read(known_revision=first['catalog_revision'])['items'] == ready['items']
        with monkeypatch.context() as patch:
            patch.setattr(display, 'deepcopy', lambda value: pytest.fail('Copied catalog for an unchanged revision'))
            same = cache.read(known_revision=revision)
        assert same['unchanged'] and not same['catalog_status']['refreshing']
        cache.invalidate()
        restored = cache.read(known_revision=revision)
        assert restored['catalog_revision'] != revision
        assert restored['items'] == ready['items']
    finally:
        release.set()
        cache.close()


def test_invalidation_finishes_a_running_explicit_receipt(tmp_path):
    started, resume = threading.Event(), threading.Event()
    def loader(_):
        started.set()
        assert resume.wait(5)
        return value()
    cache = display.DurableCatalogDisplay(loader, context, tmp_path / "cache")
    try:
        original = cache.read(refresh=True)["catalog_status"]["explicit_refresh"]
        assert started.wait(2) and original["outcome"] == "running"
        cache.invalidate()
        after = cache.read()["catalog_status"]["explicit_refresh"]
        assert after["id"] == original["id"] and after["outcome"] == "failed"
        assert after["completed_at"] and "配置" in after["error"]
    finally:
        resume.set()
        cache.close()
