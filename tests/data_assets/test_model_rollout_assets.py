"""Synthetic recorder fixtures exercise publication and CPU/read integrity only."""
import hashlib
import json
import pytest
from fastapi import HTTPException
from local_platform.runs.manager import Manager
from local_platform.generation_control.service import GenerationService
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.data_assets.service import DataAssetService
from local_platform.data_assets.rollouts import RolloutAssets
from local_platform.data_assets.rollouts import checker_identity
from local_platform.data_assets.rollout_dataset import validate_rollout, IDENTITY_KEYS
from local_platform.data_assets.registry import canonical
from tests.data_assets.rollout_fixtures import legacy_rollout


@pytest.fixture
def published(tmp_path):
    directory=tmp_path/'store';manager=Manager(directory)
    manager.compute_lock.start()
    assets=DataAssetService(directory);generation=GenerationService(manager,lambda:[])
    bridge=PublishedDatasetAssets(assets,generation);bridge.start()
    storage=RolloutAssets(assets,manager);storage.start()
    source=legacy_rollout(tmp_path/'original')
    destination=legacy_rollout(storage.root/'datasets'/('a'*32))
    report=validate_rollout(destination)
    expected={key:report[key] for key in IDENTITY_KEYS}
    state={'availability':'AVAILABLE','integrity':'PASSED','readability':'PASSED','task_result':report['outcome'],
           'checker_identity':checker_identity(),'checked_at':'2026-11-10T00:00:00Z','errors':[]}
    descriptor={'schema_version':'data-asset-version.v1',
        'scope':{'kind':'CUSTOM','benchmark_id':'custom','task_ids':['task-v1'],'robot_ids':['panda'],'control_modes':['joint_position']},
        'publication':{'kind':'PLATFORM_DERIVED','official_source_id':None,'publisher':'platform','source_url':None,
            'release_revision':None,'claimed_official':False,'evidence':{'kind':'VERIFIED_MODEL_ROLLOUT','official_claim_verified':False}},
        'process':{'kind':'GENERATION','method_id':'real-model-rollout.v1','parent_version_ids':[],
            'parameters':{'outcome':report['outcome'],'steps':report['steps']},'source_refs':expected},
        'usage':{'declared_purposes':[],'platform_purposes':[],'declared_split':report['split'],'platform_split':report['split']},
        'files':report['files'],'lineage':{'family_ids':[report['source_family_id']],'assurance':'VERIFIED_MODEL_ROLLOUT'}}
    # Restore an already-published record, with no collection or publication API.
    bound={'asset_id':'legacy-asset','version_id':'legacy-version'}
    with assets._transaction() as db:
        db.execute('INSERT INTO assets VALUES(?,?,?,?)',('legacy-asset','Fixture','Historical controlled output',state['checked_at']))
        assets._insert_version(db,'legacy-asset','legacy-version',1,descriptor)
        db.execute('INSERT INTO rollout_bindings VALUES(?,?,?,?,?,?,?)',('legacy-version','a'*32,canonical(expected),canonical(report),canonical(storage._files(destination,report['files'])),canonical(state),state['checked_at']))
        db.execute('INSERT INTO rollout_checks(version_id,report) VALUES(?,?)',('legacy-version',canonical(dict(state,report=report))))
        bridge.reserve_asset_split(db,[report['source_family_id'],*['file-sha256-'+x['sha256'] for x in report['files']]],report['split'])
    yield storage,assets,bound,expected,source
    storage.close();generation.close();assets.close();manager.compute_lock.close();manager.store.db.close()


def test_task_failure_is_independent_publish_and_stream_checks(published, monkeypatch):
    storage,assets,bound,expected,source=published
    version=assets.version(bound['version_id'])
    assert version['task_result']=='TASK_FAILURE' and version['readability']=='PASSED'
    assert 'managed_binding' not in version and version['rollout_binding']['storage_kind']=='MODEL_ROLLOUT'
    assert assets.list_assets()['total']==1
    name='rollout/manifest.json'
    stream,item=storage.open_file(bound['version_id'],name)
    with pytest.raises(HTTPException): assets.archive(bound['version_id'],{'archived':True})
    assert hashlib.sha256(b''.join(stream)).hexdigest()==item['sha256']
    assert not storage.active
    # Removing the original diagnostic copy cannot invalidate independent data.
    (source/name).unlink()
    assert storage.check(bound['version_id'])['readability']=='PASSED'
    assert assets.archive(bound['version_id'],{'archived':True})['archived']
    with monkeypatch.context() as patch:
        patch.setattr(assets, 'rollouts', None)
        with pytest.raises(HTTPException) as unavailable:
            assets.archive(bound['version_id'], {'archived': False})
        assert unavailable.value.status_code == 503
        assert assets.version(bound['version_id'])['archived']
    with pytest.raises(HTTPException):storage.open_file(bound['version_id'],name)


def test_check_history_and_checker_drift(published,monkeypatch):
    storage,assets,bound,*_=published
    version_id=bound['version_id']
    old=assets.version(version_id)['last_rollout_check']
    monkeypatch.setattr('local_platform.data_assets.rollouts.checker_identity',lambda:{'fixture':'changed'})
    current=assets.version(version_id)
    assert current['integrity']=='PASSED' and current['readability']=='PASSED'
    assert current['current_availability']=='UNKNOWN'
    assert current['verification_scope']=='LAST_RECORDED_CHECK'
    assert current['last_rollout_check']==old
    with pytest.raises(HTTPException, match='409'):
        storage.open_archive(version_id)
    refused = assets.version(version_id)
    assert refused['readability'] == 'NOT_CHECKED' and refused['last_rollout_check'] == old
    assert not storage.active
    assert storage.check(version_id)['readability']=='PASSED'
    with assets.repository.lock:
        assert assets.repository.db.execute('SELECT COUNT(*) FROM rollout_checks').fetchone()[0]==2


def test_file_tamper_read_lease_and_status_downgrade(published):
    storage,assets,bound,*_=published
    version_id=bound['version_id']
    name='rollout/frame-000000.npz'
    stream,_=storage.open_file(version_id,name)
    path=storage.root/'datasets'/('a'*32)/name
    with path.open('r+b') as handle: handle.write(b'X')
    with pytest.raises(ValueError):next(stream)
    assert not storage.active and assets.version(version_id)['readability']=='NOT_CHECKED'
    assert storage.check(version_id)['integrity']=='FAILED'
    with pytest.raises(HTTPException):storage.open_file(version_id,name)
    with pytest.raises(HTTPException):storage.open_file(version_id,'../manifest.json')


def test_format_failure_preserves_independent_byte_integrity(published,monkeypatch):
    storage,assets,bound,*_=published
    monkeypatch.setattr(storage,'validate',lambda *_: (_ for _ in ()).throw(ValueError('controlled format failure')))
    report=storage.check(bound['version_id'])
    assert report['availability']=='AVAILABLE' and report['integrity']=='PASSED' and report['readability']=='FAILED'


def test_whole_zip_and_cpu_frame_preview_use_leases_and_cleanup(published):
    import io
    import zipfile
    storage,assets,bound,*_=published
    version_id=bound['version_id']
    first=storage.preview(version_id,0)
    last=storage.preview(version_id,3)
    assert first['frame']==0 and last['frame']==3
    assert first['stored_orientation']=='model_input_rotated_180' and first['display_orientation']=='native_top_left_rgb'
    assert first['agentview_png_base64']!=last['agentview_png_base64']
    with pytest.raises(HTTPException):storage.preview(version_id,4)
    reader,item=storage.open_archive(version_id)
    assert storage.active and list(storage.root.glob('delivery-*'))
    second,_=storage.open_archive(version_id)
    assert storage.active[version_id]==2 and len(list(storage.root.glob('delivery-*')))==2
    second.close()
    with pytest.raises(HTTPException):assets.archive(version_id,{'archived':True})
    value=b''.join(reader)
    assert hashlib.sha256(value).hexdigest()==item['sha256']
    with zipfile.ZipFile(io.BytesIO(value)) as archive:
        assert len(archive.namelist())==6
        manifest=json.loads(archive.read('rollout/manifest.json'))
        assert manifest['outcome']=='TASK_FAILURE'
    assert not storage.active and not list(storage.root.glob('delivery-*'))
    reader,_=storage.open_archive(version_id)
    reader.close()  # Browser abort before consuming any bytes.
    assert not storage.active and not list(storage.root.glob('delivery-*'))


def test_disconnect_response_finally_closes_reader(published):
    import asyncio
    from local_platform.data_assets.rollout_api import LeasedStreamingResponse
    storage,_,bound,*_=published
    reader,_=storage.open_archive(bound['version_id'])
    response=LeasedStreamingResponse(reader)
    async def receive(): return {'type':'http.disconnect'}
    async def send(message): raise OSError('controlled disconnected peer')
    with pytest.raises(Exception):
        asyncio.run(response({'type':'http','asgi':{'spec_version':'2.4'}},receive,send))
    assert not storage.active and not list(storage.root.glob('delivery-*'))


def test_read_only_api_retains_legacy_outputs_without_collection_endpoints(published):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from local_platform.data_assets.rollout_api import mount_rollout_api
    storage,assets,bound,*_=published
    app=FastAPI();mount_rollout_api(app,storage)
    before=(storage.root/'datasets'/('a'*32)/'rollout/manifest.json').read_bytes()
    with TestClient(app) as client:
        assert client.get('/api/model-generation/options').status_code==404
        assert client.post('/api/model-generation/plans',json={}).status_code==404
        path='/api/data-asset-versions/'+bound['version_id']
        assert client.post(path+'/rollout-check').json()['readability']=='PASSED'
        assert client.get(path+'/rollout-preview?frame=3').json()['frame']==3
        assert client.get(path+'/rollout-download').status_code==200
    assert (storage.root/'datasets'/('a'*32)/'rollout/manifest.json').read_bytes()==before


def test_reader_owner_cannot_replace_an_existing_controller(published):
    storage,assets,*_=published
    other=RolloutAssets(assets,storage.manager)
    try:
        with pytest.raises(RuntimeError,match='Another rollout owner'):
            other.start()
        assert storage.ownership is not None and not storage.ownership.closed
    finally:
        other.close()
        assets.rollouts=storage


def test_preview_cache_and_selected_frame_scope(published, monkeypatch):
    from unittest.mock import patch
    storage, assets, bound, *_ = published
    version_id = bound['version_id']
    changes = assets.repository.db.total_changes
    with patch.object(storage, 'require_binding', side_effect=AssertionError('full refresh')):
        first = storage.preview(version_id, 0)
        with patch.object(storage, '_delivery_process', side_effect=AssertionError('repeat decode')):
            assert storage.preview(version_id, 0) == first
    assert first['verification_scope'] == 'SELECTED_FRAME_ONLY'
    assert assets.repository.db.total_changes == changes
    directory = storage.root/'datasets'/('a'*32)
    (directory/'rollout/frame-000003.npz').write_bytes(b'broken unrelated frame')
    # Preview certifies only its frame. Explicit whole-publication check fails.
    assert storage.preview(version_id, 0) == first
    assert storage.check(version_id)['integrity'] == 'FAILED'
    (directory/'rollout/frame-000000.npz').write_bytes(b'broken selected frame')
    with pytest.raises(HTTPException): storage.preview(version_id, 0)


def test_whole_check_keeps_one_cpu_lease_from_hashing_through_publication(published,monkeypatch):
    from contextlib import contextmanager
    storage,assets,bound,*_=published
    capacity=storage.manager.compute_lock
    claims=[]
    claim=capacity.claim
    def counted(*args,**kwargs):
        value=claim(*args,**kwargs)
        claims.append(value)
        return value
    monkeypatch.setattr(capacity,'claim',counted)
    files=storage._files
    def admitted_files(*args,**kwargs):
        assert len(capacity.snapshot()['active'])==1
        return files(*args,**kwargs)
    monkeypatch.setattr(storage,'_files',admitted_files)
    transaction=assets._transaction
    @contextmanager
    def admitted_transaction():
        assert len(capacity.snapshot()['active'])==1
        with transaction() as db:
            yield db
            assert len(capacity.snapshot()['active'])==1
    monkeypatch.setattr(assets,'_transaction',admitted_transaction)
    assert storage.check(bound['version_id'])['readability']=='PASSED'
    assert len(claims)==1
    assert not capacity.snapshot()['active']


def test_lost_check_lease_cannot_publish(published,monkeypatch):
    storage,assets,bound,*_=published
    with assets._read() as db:
        before=db.execute('SELECT COUNT(*) FROM rollout_checks').fetchone()[0]
    def lose_lease(directory,expected,files):
        storage.execution_lease.get().release('failed')
        return validate_rollout(directory)
    monkeypatch.setattr(storage,'validate',lose_lease)
    with pytest.raises(RuntimeError):
        storage.check(bound['version_id'])
    with assets._read() as db:
        assert db.execute('SELECT COUNT(*) FROM rollout_checks').fetchone()[0]==before
    assert not storage.active and not storage.requests


def test_failed_process_reap_defers_publication_and_scratch_cleanup(published,monkeypatch):
    from local_platform.data_assets import rollouts
    storage,assets,bound,*_=published
    reap=rollouts.reap_process
    def fail_reap(process):
        raise RuntimeError('controlled process cleanup failure')
    monkeypatch.setattr(rollouts,'reap_process',fail_reap)
    with pytest.raises(RuntimeError,match='process cleanup failure'):
        storage.check(bound['version_id'])
    assert storage.processes and storage.scratch and storage.pending_leases
    with assets._read() as db:
        assert db.execute('SELECT COUNT(*) FROM rollout_checks').fetchone()[0]==1
    with pytest.raises(RuntimeError,match='process cleanup failure'):
        storage.close()
    assert storage.ownership is not None
    monkeypatch.setattr(rollouts,'reap_process',reap)
    storage.close()
    assert not storage.processes and not storage.scratch and not storage.pending_leases
    storage.start()


def test_rollout_check_reaps_detached_helper_without_inherited_fds(published, monkeypatch):
    import sys
    from pathlib import Path
    from local_platform.data_assets import rollouts
    storage, _, _, expected, source = published
    marker = storage.root/'detached.pid'
    child = ("import os,signal,time;from pathlib import Path;"
             "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
             f"Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(60)")
    worker = (f"import subprocess,sys,time;from pathlib import Path;"
              f"subprocess.Popen([sys.executable,'-c',{child!r}],close_fds=True,start_new_session=True);"
              f"p=Path({str(marker)!r});"
              "\nwhile not p.exists():time.sleep(.01)\n")
    original = rollouts.SupervisedProcess
    monkeypatch.setattr(rollouts, 'SupervisedProcess',
                        lambda *args, **kwargs: original([sys.executable, '-c', worker], **kwargs))
    with pytest.raises(OSError):
        storage.validate(source, expected)
    assert marker.exists() and not Path('/proc/'+marker.read_text()).exists()
    assert not storage.manager.compute_lock.snapshot()['active']
    assert not storage.processes and not storage.scratch


@pytest.mark.parametrize('archive',[False,True])
def test_close_retains_owner_until_reader_is_closed(published,archive):
    storage,assets,bound,*_=published
    reader,_=(storage.open_archive(bound['version_id']) if archive else
              storage.open_file(bound['version_id'],'rollout/manifest.json'))
    with pytest.raises(RuntimeError,match='readers are still active'):
        storage.close()
    other=RolloutAssets(assets,storage.manager)
    try:
        with pytest.raises(RuntimeError,match='Another rollout owner'):
            other.start()
        with pytest.raises(HTTPException):
            storage.preview(bound['version_id'],0)
        reader.close()
        storage.close()
        assert storage.ownership is None and not storage.requests
        storage.start()
    finally:
        reader.close()
        other.close()
        assets.rollouts=storage


def test_close_during_hash_keeps_owner_and_prevents_publication(published,monkeypatch):
    import threading
    storage,assets,bound,*_=published
    entered,release=threading.Event(),threading.Event()
    files=storage._files
    errors=[]
    def blocked(*args,**kwargs):
        entered.set()
        assert release.wait(5)
        return files(*args,**kwargs)
    monkeypatch.setattr(storage,'_files',blocked)
    def run():
        try:
            storage.check(bound['version_id'])
        except BaseException as exc:
            errors.append(exc)
    thread=threading.Thread(target=run)
    thread.start()
    try:
        assert entered.wait(5)
        with pytest.raises(RuntimeError,match='requests or readers'):
            storage.close()
        assert storage.ownership is not None
    finally:
        release.set()
        thread.join(5)
    assert not thread.is_alive() and len(errors)==1
    assert isinstance(errors[0],RuntimeError)
    assert not storage.active and not storage.requests
    with assets._read() as db:
        assert db.execute('SELECT COUNT(*) FROM rollout_checks').fetchone()[0]==1
    assert not storage.manager.compute_lock.snapshot()['active']


@pytest.mark.parametrize('max_loaders',[None,3])
def test_cache_loads_use_caller_resource_budget(max_loaders):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from local_platform.read_cache import ReadCache
    cache=ReadCache(max_loaders=max_loaders)
    barrier=threading.Barrier(3)
    def get(key):
        def load():
            barrier.wait(timeout=5)
            return key
        return cache.get(key,load)
    with ThreadPoolExecutor(max_workers=3) as workers:
        futures=[workers.submit(get,key) for key in range(3)]
        assert [future.result(timeout=5) for future in futures]==[0,1,2]
