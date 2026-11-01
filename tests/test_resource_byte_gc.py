"""GC must preserve referenced, busy, changed and unowned resource bytes."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from local_platform.resources import ResourceService, mount_resource_api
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
from local_platform.resources import ResourceService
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
from local_platform.resources import ResourceService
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
    record = orphan(resources, files)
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
