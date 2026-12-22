"""GC must preserve referenced, busy, changed and unowned resource bytes."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import subprocess
import sys

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resource_files.service import ResourceFileService
from local_platform.resource_files.api import mount_resource_files_api
from local_platform.resource_files.packages import ResourcePackageService
from local_platform.resource_files.gc_api import mount_resource_gc_api
from local_platform.resource_files import gc as gc_module


DATA = b'<mujoco/>'


def spec(data=DATA):
    return {'kind': 'asset', 'name': 'GC asset', 'data': {'asset_type': 'object', 'format': 'mjcf',
        'entrypoint': 'a.xml', 'files': [{'path': 'a.xml', 'size_bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}]}}


@pytest.fixture
def storage(tmp_path):
    resources = ResourceService(tmp_path)
    files = ResourceFileService(resources, tmp_path)
    yield resources, files, files.gc
    resources.close()


def save(resources, files, data=DATA):
    from local_platform.resources.models import ResourceContent
    record = resources.create(ResourceContent.model_validate(spec(data)))
    file, temp = files.begin_upload(record['resource_id'], record['version_id'], 'a.xml')
    with temp:
        temp.write(data)
        files.finish_upload(record['resource_id'], record['version_id'], file, temp, len(data), hashlib.sha256(data).hexdigest())
    return record


def orphan(resources, files, data=DATA):
    record = save(resources, files, data)
    resources.delete(record['resource_id'])
    return record


def execute(gc, plan):
    return gc.execute(plan['id'], plan['sha256'])


def test_shared_history_tombstones_readback_and_idempotence(storage, tmp_path):
    resources, files, gc = storage
    a = save(resources, files)
    b = save(resources, files)
    unique = orphan(resources, files, b'unique')
    resources.delete(a['resource_id'])
    package = ResourcePackageService(files)
    with package.export(b['resource_id']) as stream:
        before = stream.read()
    plan = gc.preview()
    assert plan['file_count'] == 1 and plan['byte_count'] == len(b'unique')
    result = execute(gc, plan)
    assert result['status'] == 'completed' and result['removed_bytes'] == len(b'unique')
    assert execute(gc, plan) == result
    with files.open_verified(b['data']['files'][0]) as stream:
        assert stream.read() == DATA
    with package.export(b['resource_id']) as stream:
        assert stream.read() == before
    rows = resources.repository.db.execute('SELECT document FROM resource_deletions').fetchall()
    assert {json.loads(row[0])['resource']['version_id'] for row in rows} == {a['version_id'], unique['version_id']}
    resources.delete(b['resource_id'])
    assert execute(gc, gc.preview())['removed_bytes'] == len(DATA)
    restarted = ResourceService(tmp_path)
    try:
        other = ResourceFileService(restarted, tmp_path)
        assert other.gc.get(result['id']) == result
        assert len(other.gc.history()['items']) == 2
    finally:
        restarted.close()


def test_pins_are_never_removed_and_all_old_versions_stay_live(storage):
    resources, files, gc = storage
    record = save(resources, files)
    from local_platform.resources.models import ResourceContent
    resources.new_version(record['resource_id'], record['version_id'], ResourceContent.model_validate(spec(b'new')))
    with resources.repository.transaction():
        resources.repository.pin('generation_job', 'history', record['version_id'])
    with pytest.raises(HTTPException):
        resources.delete(record['resource_id'])
    assert gc.preview()['file_count'] == 0
    assert resources.repository.external_incoming([record['version_id']])


@pytest.mark.parametrize('kind', ['upload', 'download', 'export', 'import'])
def test_active_leases_block_gc_without_deadlock(storage, kind):
    resources, files, gc = storage
    record = save(resources, files)
    if kind == 'upload':
        _, operation = files.begin_upload(record['resource_id'], record['version_id'], 'a.xml')
    elif kind == 'download':
        operation = files.open_verified(record['data']['files'][0])
    elif kind == 'export':
        operation = ResourcePackageService(files).export(record['resource_id'])
    else:
        operation = gc.temporary_directory('.package-import-')
    with operation:
        with ThreadPoolExecutor(1) as pool:
            with pytest.raises(HTTPException) as exc:
                pool.submit(gc.preview).result(timeout=2)
        assert exc.value.status_code == 409
    assert gc.preview()['status'] == 'preview'


@pytest.mark.parametrize('change', ['reference', 'bytes', 'replacement', 'missing', 'symlink'])
def test_stale_preview_refuses_deletion(storage, change):
    resources, files, gc = storage
    record = orphan(resources, files)
    path = files.root / record['data']['files'][0]['sha256']
    plan = gc.preview()
    if change == 'reference':
        from local_platform.resources.models import ResourceContent
        resources.create(ResourceContent.model_validate(spec()))
    elif change == 'bytes':
        path.write_bytes(b'x' * len(DATA))
    elif change == 'replacement':
        path.unlink(); path.write_bytes(DATA)
    elif change == 'missing':
        path.unlink()
    else:
        path.unlink(); path.symlink_to('/etc/hosts')
    with pytest.raises(HTTPException):
        execute(gc, plan)
    assert gc.get(plan['id'])['status'] == 'blocked'
    if change != 'missing':
        assert os.path.lexists(path)


def test_unknown_legacy_and_external_data_are_not_scanned(storage, tmp_path):
    resources, files, gc = storage
    unknown = files.root / hashlib.sha256(b'legacy').hexdigest()
    unknown.write_bytes(b'legacy')
    (files.root / '.upload-old').write_bytes(b'unknown')
    outside = tmp_path / '.models'; outside.mkdir(); (outside / 'weight').write_bytes(b'keep')
    orphan(resources, files)
    plan = gc.preview()
    assert plan['unknown_retained'] == 2
    execute(gc, plan)
    assert unknown.read_bytes() == b'legacy' and (outside / 'weight').read_bytes() == b'keep'


def test_hash_and_entry_budgets_fail_without_partial_collection(storage, monkeypatch):
    resources, files, gc = storage
    orphan(resources, files)
    monkeypatch.setattr(gc_module, 'MAX_BYTES', 1)
    with pytest.raises(HTTPException) as exc:
        gc.preview()
    assert exc.value.status_code == 413 and gc.history()['items'] == []
    assert len(list(files.root.iterdir())) == 1


def test_digest_required_and_api_history(storage):
    resources, files, gc = storage
    orphan(resources, files)
    app = FastAPI(); mount_resource_api(app, resources); mount_resource_files_api(app, files); mount_resource_gc_api(app, gc)
    with TestClient(app) as client:
        plan = client.post('/api/resource-byte-gc/preview').json()
        assert client.post('/api/resource-byte-gc/' + plan['id'] + '/execute', json={'sha256': '0'*64}).status_code == 409
        assert client.post('/api/resource-byte-gc/' + plan['id'] + '/execute', json={'sha256': plan['sha256']}).json()['status'] == 'completed'
        assert client.get('/api/resource-byte-gc/deletions').json()['items'][0]['resource']['name'] == 'GC asset'


def test_crash_after_unlink_resumes_durable_intent(storage, tmp_path):
    resources, files, gc = storage
    orphan(resources, files)
    plan = gc.preview()
    script = '''import os,sys
from pathlib import Path
from local_platform.resources.service import ResourceService
from local_platform.resource_files.service import ResourceFileService
r=ResourceService(Path(sys.argv[1])); f=ResourceFileService(r,Path(sys.argv[1]))
original=os.unlink
def crash(path,*args,**kwargs):
    original(path,*args,**kwargs)
    os._exit(73)
os.unlink=crash
f.gc.execute(sys.argv[2],sys.argv[3])
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), plan['id'], plan['sha256']], timeout=10)
    assert result.returncode == 73
    assert gc.get(plan['id'])['status'] == 'executing'
    restarted = ResourceFileService(resources, tmp_path)
    assert restarted.gc.get(plan['id'])['status'] == 'completed'
    assert restarted.gc.get(plan['id'])['removed_bytes'] == len(DATA)


def test_crashed_temporary_is_owned_and_reclaimable(storage, tmp_path):
    resources, files, gc = storage
    script = '''import os,sys
from pathlib import Path
from local_platform.resources.service import ResourceService
from local_platform.resource_files.service import ResourceFileService
r=ResourceService(Path(sys.argv[1])); f=ResourceFileService(r,Path(sys.argv[1]))
t=f.gc.temporary_directory('.package-import-'); p=Path(t.name)/'decoded'; p.write_bytes(b'partial')
os._exit(72)
'''
    assert subprocess.run([sys.executable, '-c', script, str(tmp_path)], timeout=10).returncode == 72
    plan = gc.preview()
    assert plan['file_count'] == 1
    assert execute(gc, plan)['removed_bytes'] == 7
    assert list(files.root.iterdir()) == []


def test_changed_plan_document_is_not_executed(storage):
    resources, files, gc = storage
    orphan(resources, files)
    plan = gc.preview(); plan['byte_count'] += 1
    with resources.repository.transaction():
        gc._save(plan)
    with pytest.raises(HTTPException) as exc:
        execute(gc, plan)
    assert exc.value.status_code == 409
    assert len(list(files.root.iterdir())) == 1


def test_blob_mount_cannot_be_collected_by_another_metadata_store(storage, tmp_path):
    resources, files, gc = storage
    orphan(resources, files)
    other = ResourceService(tmp_path / 'different')
    try:
        with pytest.raises(ValueError, match='another metadata store'):
            ResourceFileService(other, tmp_path / 'different', blob_root=files.root)
    finally:
        other.close()
    assert execute(gc, gc.preview())['removed_bytes'] == len(DATA)


def test_item_scan_budget_preserves_all_files(storage, monkeypatch):
    resources, files, gc = storage
    orphan(resources, files); orphan(resources, files, b'other')
    monkeypatch.setattr(gc_module, 'MAX_ENTRIES', 1)
    with pytest.raises(HTTPException) as exc:
        gc.preview()
    assert exc.value.status_code == 413 and len(list(files.root.iterdir())) == 2


def test_file_disappearing_after_preflight_is_not_counted_as_collected(storage, monkeypatch):
    resources, files, gc = storage
    orphan(resources, files)
    plan = gc.preview()
    original = gc._unlink_file
    def changed(file, directories, **kwargs):
        (files.root / file['path']).unlink()
        return original(file, directories, **kwargs)
    monkeypatch.setattr(gc, '_unlink_file', changed)
    with pytest.raises(HTTPException):
        execute(gc, plan)
    assert gc.get(plan['id'])['removed_bytes'] == 0
    assert gc.get(plan['id'])['status'] == 'blocked'


def crashed_hardlink_pair(tmp_path, kind):
    """Real subprocess dies after publication but before request staging cleanup."""
    script = '''import os,sys,hashlib,json
from pathlib import Path
from local_platform.resources.service import ResourceService
from local_platform.resources.models import ResourceContent
from local_platform.resource_files.service import ResourceFileService
r=ResourceService(Path(sys.argv[1])); f=ResourceFileService(r,Path(sys.argv[1])); data=b'<mujoco/>'; sha=hashlib.sha256(data).hexdigest()
if sys.argv[2]=='upload':
    spec={'kind':'asset','name':'crashed','data':{'asset_type':'object','format':'mjcf','entrypoint':'a.xml','files':[{'path':'a.xml','size_bytes':len(data),'sha256':sha}]}}
    record=r.create(ResourceContent.model_validate(spec)); item,t=f.begin_upload(record['resource_id'],record['version_id'],'a.xml');t.write(data)
    f.finish_upload(record['resource_id'],record['version_id'],item,t,len(data),sha)
    r.delete(record['resource_id'])
else:
    t=f.gc.temporary_directory('.package-import-'); path=Path(t.name)/sha;path.write_bytes(data)
    f.gc.reserve_blob(path,sha);os.link(path,f.root/sha)
os._exit(71)
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), kind], timeout=10)
    assert result.returncode == 71


@pytest.mark.parametrize('kind', ['upload', 'package'])
def test_same_inode_staging_and_blob_are_collected_in_one_plan(storage, tmp_path, kind):
    resources, files, gc = storage
    crashed_hardlink_pair(tmp_path, kind)
    plan = gc.preview()
    entries = [file for item in plan['objects'] for file in item['files']]
    assert len(entries) == 2 and len({file['inode'] for file in entries}) == 1
    assert all(file['nlink'] == 2 for file in entries)
    result = execute(gc, plan)
    assert result['status'] == 'completed' and result['removed_bytes'] == 2 * len(DATA)
    assert len(result['removed']) == 2 and list(files.root.iterdir()) == []


@pytest.mark.parametrize('kind', ['upload', 'package'])
@pytest.mark.parametrize('crash_point', ['after_unlink', 'after_commit'])
def test_same_inode_collection_resumes_after_first_alias(storage, tmp_path, kind, crash_point):
    resources, files, gc = storage
    crashed_hardlink_pair(tmp_path, kind)
    plan = gc.preview()
    script = '''import os,sys
from pathlib import Path
from local_platform.resources.service import ResourceService
from local_platform.resource_files.service import ResourceFileService
r=ResourceService(Path(sys.argv[1])); f=ResourceFileService(r,Path(sys.argv[1]))
if sys.argv[4]=='after_unlink':
    original=os.unlink
    def crash(*args,**kwargs):
        original(*args,**kwargs);os._exit(74)
    os.unlink=crash
else:
    original=f.gc._unlink_file; calls=0
    def crash(*args,**kwargs):
        global calls
        calls+=1
        if calls==2:os._exit(74)
        return original(*args,**kwargs)
    f.gc._unlink_file=crash
f.gc.execute(sys.argv[2],sys.argv[3])
'''
    assert subprocess.run([sys.executable, '-c', script, str(tmp_path), plan['id'], plan['sha256'], crash_point], timeout=10).returncode == 74
    assert gc.get(plan['id'])['status'] == 'executing'
    restarted = ResourceFileService(resources, tmp_path)
    result = restarted.gc.get(plan['id'])
    assert result['status'] == 'completed' and result['removed_bytes'] == 2 * len(DATA)
    assert list(files.root.iterdir()) == []


@pytest.mark.parametrize('mutation', ['content', 'mode', 'extra_link'])
def test_external_change_between_alias_unlinks_still_blocks(storage, tmp_path, monkeypatch, mutation):
    resources, files, gc = storage
    crashed_hardlink_pair(tmp_path, 'upload')
    plan = gc.preview()
    blob = files.root / hashlib.sha256(DATA).hexdigest()
    original = gc._unlink_file
    calls = 0
    def change(*args, **kwargs):
        nonlocal calls
        result = original(*args, **kwargs)
        calls += 1
        if calls == 1:
            if mutation == 'content': blob.write_bytes(b'changed')
            elif mutation == 'mode': blob.chmod(0o444)
            else: os.link(blob, files.root / 'unknown-alias')
        return result
    monkeypatch.setattr(gc, '_unlink_file', change)
    with pytest.raises(HTTPException):
        execute(gc, plan)
    assert gc.get(plan['id'])['status'] == 'blocked' and blob.exists()


def test_failed_import_reservations_do_not_permanently_exhaust_gc(storage, tmp_path, monkeypatch):
    from io import BytesIO
    resources, files, gc = storage
    source_resources = ResourceService(tmp_path / 'source')
    source_files = ResourceFileService(source_resources, tmp_path / 'source')
    target = ResourcePackageService(files)
    def conflict(*args, **kwargs):
        raise HTTPException(409, 'metadata conflict')
    monkeypatch.setattr(resources, 'import_bundle', conflict)
    try:
        for index in range(13):
            record = save(source_resources, source_files, DATA + str(index).encode())
            with ResourcePackageService(source_files).export(record['resource_id']) as archive:
                with pytest.raises(HTTPException):
                    target.import_archive(BytesIO(archive.read()))
        assert resources.repository.db.execute('SELECT COUNT(*) FROM resource_byte_objects').fetchone()[0] == 13
        assert list(files.root.iterdir()) == []
        # Keep the first full scan batch occupied by live rows; the persistent cursor
        # must advance beyond them rather than starving later empty reservations.
        kept = sorted((DATA + str(index).encode() for index in range(13)), key=lambda data: hashlib.sha256(data).hexdigest())[:4]
        for data in kept: save(resources, files, data)
        monkeypatch.setattr(gc_module, 'MAX_ENTRIES', 4)
        with pytest.raises(HTTPException) as exc:
            gc.preview()
        assert exc.value.status_code == 413
        assert resources.repository.db.execute('SELECT COUNT(*) FROM resource_byte_objects').fetchone()[0] == 13
        restarted = ResourceFileService(resources, tmp_path)
        with pytest.raises(HTTPException): restarted.gc.preview()
        assert resources.repository.db.execute('SELECT COUNT(*) FROM resource_byte_objects').fetchone()[0] == 9
        with pytest.raises(HTTPException): restarted.gc.preview()
        assert resources.repository.db.execute('SELECT COUNT(*) FROM resource_byte_objects').fetchone()[0] == 5
        assert restarted.gc.preview()['file_count'] == 0
        assert resources.repository.db.execute('SELECT COUNT(*) FROM resource_byte_objects').fetchone()[0] == 4
        assert all((files.root / hashlib.sha256(data).hexdigest()).read_bytes() == data for data in kept)
    finally:
        source_resources.close()


def test_content_write_hidden_by_restored_mtime_during_unlink_is_rejected(storage, tmp_path, monkeypatch):
    resources, files, gc = storage
    crashed_hardlink_pair(tmp_path, 'upload')
    plan = gc.preview()
    blob = files.root / hashlib.sha256(DATA).hexdigest()
    original = os.unlink
    before = blob.stat()
    changed = False
    def mutate(*args, **kwargs):
        nonlocal changed
        original(*args, **kwargs)
        if not changed:
            changed = True
            blob.write_bytes(b'x' * len(DATA))
            os.utime(blob, ns=(before.st_atime_ns, before.st_mtime_ns))
    monkeypatch.setattr(os, 'unlink', mutate)
    with pytest.raises(HTTPException):
        execute(gc, plan)
    assert gc.get(plan['id'])['status'] == 'blocked'
    assert blob.read_bytes() == b'x' * len(DATA)


@pytest.mark.parametrize('kind', ['single', 'upload', 'package'])
def test_other_live_instance_preview_preserves_crashed_plan_owners(storage, tmp_path, kind):
    resources, files, gc = storage
    if kind == 'single':
        orphan(resources, files)
    else:
        crashed_hardlink_pair(tmp_path, kind)
    plan = gc.preview()
    # Construct the second instance before the crash: it must not get constructor recovery.
    peer_resources = ResourceService(tmp_path)
    peer = ResourceFileService(peer_resources, tmp_path)
    try:
        script = '''import os,sys
from pathlib import Path
from local_platform.resources.service import ResourceService
from local_platform.resource_files.service import ResourceFileService
r=ResourceService(Path(sys.argv[1])); f=ResourceFileService(r,Path(sys.argv[1]))
original=os.unlink
def crash(*args,**kwargs):
    original(*args,**kwargs);os._exit(75)
os.unlink=crash
f.gc.execute(sys.argv[2],sys.argv[3])
'''
        assert subprocess.run([sys.executable, '-c', script, str(tmp_path), plan['id'], plan['sha256']], timeout=10).returncode == 75
        assert gc.get(plan['id'])['status'] == 'executing'
        peer.gc.preview()
        owners = {row[0] for row in resources.repository.db.execute('SELECT name FROM resource_byte_objects')}
        assert {item['name'] for item in plan['objects']} <= owners
        restarted = ResourceFileService(resources, tmp_path)
        result = restarted.gc.get(plan['id'])
        assert result['status'] == 'completed' and result['removed_bytes'] == plan['byte_count']
        assert list(files.root.iterdir()) == []
    finally:
        peer_resources.close()


def test_preview_owner_protection_ends_only_after_terminal_failure(storage):
    resources, files, gc = storage
    record = orphan(resources, files)
    name = record['data']['files'][0]['sha256']
    plan = gc.preview()
    (files.root / name).unlink()
    gc.preview()
    assert resources.repository.db.execute('SELECT 1 FROM resource_byte_objects WHERE name=?', (name,)).fetchone()
    with pytest.raises(HTTPException):
        execute(gc, plan)
    assert gc.get(plan['id'])['status'] == 'blocked'
    gc.preview()
    assert resources.repository.db.execute('SELECT 1 FROM resource_byte_objects WHERE name=?', (name,)).fetchone() is None


def imported_object_plan(gc, status="preview", **extra):
    from local_platform.native.content import digest
    from uuid import uuid4

    plan = dict(id="rgc-" + uuid4().hex, schema="resource-object-bindings.v1", created_at=gc_module.now(),
                status=status, storage="versioned_object", candidates=[], **extra)
    plan["sha256"] = digest(plan)
    with gc.repo.transaction():
        gc.repo.db.execute("INSERT INTO resource_byte_gc VALUES(?,?,?)", (plan["id"], plan["created_at"], json.dumps(plan)))
    return plan


@pytest.mark.parametrize("status", ["preview", "completed"])
def test_recovered_object_gc_is_readable_but_cannot_execute_against_files(storage, status):
    resources, files, gc = storage
    name = orphan(resources, files)["data"]["files"][0]["sha256"]
    previous = imported_object_plan(gc, status)
    assert previous in gc.history()['items']
    with pytest.raises(HTTPException) as error:
        execute(gc, previous)
    assert error.value.status_code == 409
    assert gc.get(previous["id"]) == previous
    assert (files.root / name).read_bytes() == DATA
    current = gc.preview()
    assert any(row["name"] == name for row in current["objects"])
    assert execute(gc, current)["status"] == "completed"
    assert gc.get(previous["id"]) == previous


def test_recovered_object_gc_does_not_consume_the_local_pending_limit(storage, monkeypatch):
    _, _, gc = storage
    for _ in range(2):
        imported_object_plan(gc)
    monkeypatch.setattr(gc_module, "MAX_VERSIONS", 1)
    assert gc.preview()["status"] == "preview"


@pytest.mark.parametrize("extra", [{"objects": []}, {"root": "old-local-root"}])
def test_mixed_storage_gc_cannot_be_silently_discarded(storage, extra):
    _, _, gc = storage
    imported_object_plan(gc, **extra)
    with pytest.raises(HTTPException) as error:
        gc.preview()
    assert error.value.status_code == 409


def test_recovered_file_gc_cannot_execute_against_versioned_objects(storage):
    from local_platform.resource_files.object_cache import ResourceObjectCache

    _, files, gc = storage
    local = gc.preview()
    remote = ResourceObjectCache(files)
    with pytest.raises(HTTPException) as error:
        execute(remote, local)
    assert error.value.status_code == 409
    assert remote.get(local["id"]) == local


@pytest.mark.parametrize("change", ["status", "empty", "candidate", "mixed", "identity"])
def test_versioned_gc_rechecks_persisted_preview_before_removing_bindings(storage, change):
    from local_platform.resource_files.object_cache import ResourceObjectCache

    _, files, gc = storage
    remote = ResourceObjectCache(files)
    plan = imported_object_plan(gc)
    if change == "empty":
        # The empty plan requires no object operations and can be replayed.
        result = execute(remote, plan)
        assert result["removed_bindings"] == 0 and result["removed_object_versions"] == 0
        assert result["status"] == "completed" and execute(remote, plan) == result
        return
    altered = dict(plan)
    if change == "status":
        altered["status"] = "blocked"
    elif change == "candidate":
        altered["candidates"] = [{"sha256": "a" * 64, "artifact_id": "unreviewed", "revision": 1}]
    elif change == "mixed":
        altered["objects"] = []
    else:
        altered["id"] = "different"
    with gc.repo.transaction():
        gc.repo.db.execute("UPDATE resource_byte_gc SET document=? WHERE id=?", (json.dumps(altered), plan["id"]))
    with pytest.raises(HTTPException) as error:
        execute(remote, plan)
    assert error.value.status_code == 409 and gc.get(plan["id"]) == altered


def test_terminal_history_does_not_consume_pending_plan_scan_budget(storage, monkeypatch):
    _, _, gc = storage
    execute(gc, gc.preview())
    execute(gc, gc.preview())
    monkeypatch.setattr(gc_module, 'MAX_VERSIONS', 1)
    assert gc.preview()['status'] == 'preview'
