import fcntl
import json
import sqlite3

import pytest

from scripts.dev.relocate_platform_data import apply, databases, make_plan


def instance(tmp_path):
    source = tmp_path / 'maintenance' / 'live'
    source.mkdir(parents=True)
    (source / 'execution-capacity.owner.lock').touch()
    (source / 'settings.json').write_text('{"preserve":"original bytes"}\n')
    (source / 'trajectory.bin').write_bytes(b'original trajectory\0')
    with sqlite3.connect(source / 'platform.sqlite3') as db:
        db.execute('CREATE TABLE runs(id TEXT PRIMARY KEY, history TEXT, bytes BLOB)')
        db.execute('INSERT INTO runs VALUES (?,?,?)', ('r1', str(source / 'trajectory.bin'), b'\0\1'))
    return source, tmp_path / 'platform'


def test_move_preserves_records_bytes_inodes_and_historical_paths(tmp_path):
    source, target = instance(tmp_path)
    (source / 'relative').symlink_to('trajectory.bin')
    external = tmp_path / 'model'
    external.write_bytes(b'model')
    (source / 'absolute').symlink_to(external)
    plan = make_plan(source, target)
    original = (source / 'trajectory.bin').stat().st_ino
    apply(plan, tmp_path / 'journal')
    assert source.is_symlink() and source.resolve() == target
    assert (target / 'trajectory.bin').stat().st_ino == original
    assert (source / 'relative').read_bytes() == b'original trajectory\0'
    assert (target / 'absolute').read_bytes() == b'model'
    assert databases(target) == plan['databases']
    assert databases(tmp_path / 'journal/database-backups') == plan['databases']
    records = [json.loads(x) for x in (tmp_path / 'journal/operations.jsonl').read_text().splitlines()]
    assert records[-1]['event'] == 'completed'


def test_rejects_live_owner(tmp_path):
    source, target = instance(tmp_path)
    with (source / 'execution-capacity.owner.lock').open('rb') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            make_plan(source, target)
    assert not target.exists()


@pytest.mark.parametrize('change', ['rewrite', 'add', 'replace_target'])
def test_no_mutation_after_changed_plan_or_destination(tmp_path, change):
    source, target = instance(tmp_path)
    plan = make_plan(source, target)
    if change == 'rewrite':
        (source / 'trajectory.bin').write_bytes(b'changed')
    elif change == 'add':
        (source / 'new').write_text('new')
    else:
        target.mkdir()
    with pytest.raises((ValueError, FileExistsError)):
        apply(plan, tmp_path / 'journal')
    assert not source.is_symlink()
    assert not (tmp_path / 'journal').exists()


def test_refuses_external_relative_link_and_uncheckpointed_wal(tmp_path):
    source, target = instance(tmp_path)
    (source / 'external').symlink_to('../../outside')
    with pytest.raises(ValueError, match='Relative external link'):
        make_plan(source, target)
    (source / 'external').unlink()
    (source / 'platform.sqlite3-wal').write_bytes(b'not checkpointed')
    with pytest.raises(ValueError, match='WAL'):
        make_plan(source, target)


def test_application_defaults_to_platform_and_respects_overrides(tmp_path, monkeypatch):
    from local_platform.app import factory
    class StopBeforeOpeningDatabase(Exception):
        pass
    observed = []
    def manager(path):
        observed.append(path)
        raise StopBeforeOpeningDatabase()
    monkeypatch.setattr(factory, 'ROOT', tmp_path)
    monkeypatch.setattr(factory, 'Manager', manager)
    monkeypatch.delenv('SIM_PLATFORM_DATA', raising=False)
    with pytest.raises(StopBeforeOpeningDatabase):
        factory.create_app()
    monkeypatch.setenv('SIM_PLATFORM_DATA', str(tmp_path / 'isolated'))
    with pytest.raises(StopBeforeOpeningDatabase):
        factory.create_app()
    with pytest.raises(StopBeforeOpeningDatabase):
        factory.create_app(tmp_path / 'explicit')
    assert observed == [tmp_path / '.local-data/platform', tmp_path / 'isolated', tmp_path / 'explicit']


def test_resource_volume_owner_moves_without_weakening_ownership(tmp_path):
    from local_platform.resources.service import ResourceService
    from local_platform.resource_files.service import ResourceFileService
    source, target = instance(tmp_path)
    resources = ResourceService(source)
    files = ResourceFileService(resources, source)
    volume = dict(files.gc.root_id)
    resources.close()
    plan = make_plan(source, target)
    assert 'resources/resources.sqlite3' in plan['databases']
    apply(plan, tmp_path / 'journal')
    resources = ResourceService(target)
    try:
        files = ResourceFileService(resources, target)
        assert files.gc.root_id == volume
        owner = json.loads((target / 'resources/.blobs-resource-storage/owner.json').read_text())
        assert owner['database'] == str(target / 'resources/resources.sqlite3')
    finally:
        resources.close()
