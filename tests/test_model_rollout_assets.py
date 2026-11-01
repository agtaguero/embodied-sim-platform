"""Synthetic recorder fixtures exercise publication and CPU/read integrity only."""
from contextlib import nullcontext
import hashlib
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from local_platform.server import Manager
from local_platform.generation.service import GenerationService
from local_platform.dataset_assets import PublishedDatasetAssets
from local_platform.data_assets.service import DataAssetService
from local_platform.data_assets.rollouts import RolloutAssets
from local_platform.model_generation import worker
from test_model_rollout_recording import execution, Client


@pytest.fixture
def published(execution,tmp_path):
    request,_,_=execution
    request['model_generation']['attempt_id']='a'*32
    result=worker.execute(request,client_factory=Client)
    report=result['model_rollout']
    directory=tmp_path/'store';manager=Manager(directory)
    manager.compute_lock.start()
    assets=DataAssetService(directory);generation=GenerationService(manager,lambda:[])
    bridge=PublishedDatasetAssets(assets,generation)
    bridge.start()
    pins=[]
    service=SimpleNamespace(manager=manager,stop=threading.Event(),published=bridge,publication_guard=lambda *args:nullcontext(),
        bindings=SimpleNamespace(composed=SimpleNamespace(python=sys.executable),_pin=lambda *args:pins.append(args)))
    storage=RolloutAssets(assets,service)
    source=manager.directory/'runs'/'run';source.parent.mkdir(exist_ok=True)
    Path(request['output_dir']).rename(source)
    expected={key:report[key] for key in ('plan_id','attempt_id','source_family_id','split','implementation_sha256','model_id','model_manifest_sha256','weights_sha256','instance_version_id','snapshot_sha256','contract_sha256','policy_seed')}
    plan={'request':dict(name='Fixture only',max_attempt_bytes=8*1024**2,minimum_free_bytes=0,instruction_text='Fixture only',instruction_locale='en')}
    run={'id':'run','result':result,'task_id':'task-v1','execution_binding':{'resource_binding':{}}}
    association=storage.publish(plan,run,expected)
    yield storage,assets,association,plan,run,expected,source,pins
    storage.close();assets.close();manager.compute_lock.close();manager.store.db.close()


def test_task_failure_is_independent_publish_and_stream_checks(published):
    storage,assets,bound,plan,run,expected,source,pins=published
    version=assets.version(bound['version_id'])
    assert version['task_result']=='TASK_FAILURE' and version['readability']=='PASSED'
    assert 'managed_binding' not in version and version['rollout_binding']['storage_kind']=='MODEL_ROLLOUT'
    assert storage.publish(plan,run,expected)==bound and pins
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
    with pytest.raises(HTTPException):storage.open_file(bound['version_id'],name)


def test_check_history_and_checker_drift(published,monkeypatch):
    storage,assets,bound,*_=published
    version_id=bound['version_id']
    old=assets.version(version_id)['last_rollout_check']
    monkeypatch.setattr('local_platform.data_assets.rollouts.checker_identity',lambda:{'fixture':'changed'})
    current=assets.version(version_id)
    assert current['integrity']=='PASSED' and current['readability']=='NOT_CHECKED'
    assert current['last_rollout_check']==old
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
    with pytest.raises(HTTPException):storage.open_archive(version_id)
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
    from local_platform.model_generation.api import LeasedStreamingResponse
    storage,_,bound,*_=published
    reader,_=storage.open_archive(bound['version_id'])
    response=LeasedStreamingResponse(reader)
    async def receive(): return {'type':'http.disconnect'}
    async def send(message): raise OSError('controlled disconnected peer')
    with pytest.raises(Exception):
        asyncio.run(response({'type':'http','asgi':{'spec_version':'2.4'}},receive,send))
    assert not storage.active and not list(storage.root.glob('delivery-*'))
