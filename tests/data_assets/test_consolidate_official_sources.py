import json
from pathlib import Path

import pytest

from scripts.dev import consolidate_official_sources as storage


def fixture_plan(root, action='adopt'):
    archive=root/'.local-data/retired-worktree-assets/fixture'
    archive.mkdir(parents=True)
    official=root/'.local-data/source-replay'; official.mkdir()
    if action=='adopt':
        source=archive/'.local-data/source-replay/unit/trajectory.h5'
        manifest=source.with_name('manifest.json')
        destination=official/'unit/trajectory.h5'
    else:
        source=root/'.cache/downloads/source-replay/unit.zip'
        destination=official/'unit/source.zip'
        destination.parent.mkdir()
        manifest=destination.with_name('manifest.json')
    source.parent.mkdir(parents=True,exist_ok=True)
    source.write_bytes(b'complete official source')
    manifest.write_text('{"historical":"unchanged"}')
    row=dict(action=action,source=str(source),destination=str(destination),manifest=str(manifest),
             fingerprint=storage.fingerprint(source),manifest_fingerprint=storage.fingerprint(manifest))
    plan=dict(schema_version='official-source-consolidation.v1',project=str(root),archive=str(archive),entries=[row])
    return plan,source,destination,manifest


@pytest.mark.parametrize('action',['adopt','retain_original'])
def test_publication_preserves_inode_bytes_and_historical_metadata(tmp_path,action):
    plan,source,destination,manifest=fixture_plan(tmp_path,action)
    before=source.stat(); metadata=manifest.read_bytes()
    journal=tmp_path/'journal.jsonl'
    assert storage.apply(plan,journal)==1
    assert destination.stat().st_ino==before.st_ino
    assert destination.read_bytes()==b'complete official source'
    assert manifest.read_bytes()==metadata
    if action=='adopt':
        assert source.is_symlink() and source.resolve()==destination
        assert not Path(source.readlink()).is_absolute()
        assert (destination.parent/'manifest.json').read_bytes()==metadata
    else:
        assert not source.exists()
    assert [json.loads(line)['event'] for line in journal.read_text().splitlines()]==['preflight_passed','intent','completed']


@pytest.mark.parametrize('change',['source','metadata','destination','symlink'])
def test_changed_or_conflicting_inputs_fail_before_mutation(tmp_path,change):
    plan,source,destination,manifest=fixture_plan(tmp_path)
    if change=='source':source.write_bytes(b'changed bytes')
    if change=='metadata':manifest.write_text('{}')
    if change=='destination':destination.parent.mkdir()
    if change=='symlink':
        other=tmp_path/'other'; other.mkdir()
        destination.parent.symlink_to(other,target_is_directory=True)
    with pytest.raises((ValueError,FileExistsError)):
        storage.apply(plan,tmp_path/'journal')
    assert source.is_file() and not source.is_symlink()
    assert not (tmp_path/'journal').exists()


def test_whole_plan_is_checked_before_first_move(tmp_path):
    plan,source,destination,manifest=fixture_plan(tmp_path)
    plan['entries'].append({**plan['entries'][0], 'source':str(source.with_name('missing.h5')),
                            'destination':str(destination.parent.parent/'another/trajectory.h5')})
    with pytest.raises(FileNotFoundError):storage.apply(plan,tmp_path/'journal')
    assert source.exists() and not destination.parent.exists()


def test_nested_maniskill_archive_binding_retains_complete_zip(tmp_path,monkeypatch):
    plan,source,destination,manifest=fixture_plan(tmp_path,'retain_original')
    fp=storage.fingerprint(source)
    manifest.write_text(json.dumps({'source':{'id':'unit','archive':{
        'url':'https://example.test/pinned/source.zip','sha256':fp['sha256'],'size_bytes':fp['st_size']}}}))
    monkeypatch.setattr(storage.libero_registry_sources,'definitions',lambda:[])
    actual=storage.plan(tmp_path,Path(plan['archive']))
    assert len(actual['entries'])==1 and actual['entries'][0]['destination']==str(destination)
    assert not actual['preserved_for_review']
