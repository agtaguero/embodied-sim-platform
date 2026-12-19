"""Fixed official acquisition lifecycle and controlled HTTP fault tests (CPU only)."""
import hashlib
import io
import json
import threading
import time
import urllib.request
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import h5py
import numpy as np
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from local_platform.data_assets.service import DataAssetService
from local_platform.data_assets.api import mount_data_assets_api
from local_platform.data_assets.acquisition import OfficialAcquisitionService
from local_platform.data_assets.acquisition_io import inspect_archive, public_url, scan_hdf5
from local_platform.data_assets.acquisition_worker import run
from local_platform.data_assets.registry import OfficialSourceRegistry, FILES


@pytest.fixture
def bundle(tmp_path, execution_capacity):
    root=tmp_path/'runtime'; root.mkdir()
    registry_root=tmp_path/'registry'; config=registry_root/'config/generation'; config.mkdir(parents=True)
    raw=io.BytesIO()
    with h5py.File(raw,'w') as data:
        for i in range(2):
            group=data.create_group('traj_'+str(i)); group.create_dataset('actions',data=np.ones((3,8),np.float32))
            group.create_dataset('env_states/robot',data=np.ones((4,10),np.float32))
    metadata=json.dumps({'env_info':{'env_id':'Unit-v1'},'episodes':[{'episode_id':i,'elapsed_steps':3,'control_mode':'joint'} for i in range(2)]}).encode()
    contents={'trajectory.h5':raw.getvalue(),'trajectory.json':metadata}
    packed=io.BytesIO()
    with zipfile.ZipFile(packed,'w',zipfile.ZIP_DEFLATED) as archive:
        for name,data in contents.items(): archive.writestr('fixed/'+name,data)
    payload=packed.getvalue()
    source={'id':'maniskill-unit-v1','benchmark_id':'maniskill','task_id':'Unit-v1','robot_id':'panda',
        'control_mode':'joint','archive':'zip','source_revision':'fixed-revision',
        'url':'https://fixed.example/source.zip','sha256':hashlib.sha256(payload).hexdigest(),'size_bytes':len(payload),
        'files':{name:{'member':'fixed/'+name,'sha256':hashlib.sha256(data).hexdigest(),'size_bytes':len(data)} for name,data in contents.items()}}
    for name,schema in FILES.items():
        (config/name).write_text(json.dumps({'schema_version':schema,'sources':[source] if name=='official-sources.json' else []}))
    cached=root/'.cache/downloads/source-replay'/('maniskill-unit-v1.zip'); cached.parent.mkdir(parents=True); cached.write_bytes(payload)
    assets=DataAssetService(tmp_path/'data',registry=OfficialSourceRegistry(registry_root))
    service=OfficialAcquisitionService(assets,tmp_path/'data',runtime_root=root,capacity=execution_capacity)
    version=assets.register({'name':'Unit official','official_source_id':source['id']})['latest_version']
    app=FastAPI();mount_data_assets_api(app,assets)
    with TestClient(app) as client:
        yield assets,service,version,source,payload,cached,client
    service.close();assets.close()


def acquire(bundle,**extra):
    _,service,version,*_=bundle
    return service.acquire({'version_id':version['id'],'max_storage_bytes':8*1024**2,'max_expanded_bytes':4*1024**2,
                            'minimum_free_bytes':0,'max_seconds':60,**extra},'first')


def test_data_only_site_refuses_new_and_retried_acquisitions_before_queueing(bundle, monkeypatch):
    from types import SimpleNamespace
    from local_platform.cluster_execution.protocol import AttemptProtocol
    from local_platform.cluster_execution.service import ClusterService

    assets, service, version, *_, client = bundle
    profiles = {"data": SimpleNamespace(handlers=["cli.dataset_transfer"])}
    cluster = ClusterService(AttemptProtocol(None, SimpleNamespace(profiles=profiles, routes={})))
    monkeypatch.setattr(service.capacity, "cluster_execution", cluster)
    with pytest.raises(HTTPException) as rejected:
        acquire(bundle)
    assert rejected.value.status_code == 409 and "官方数据获取配置" in rejected.value.detail
    assert service.queue.empty() and not assets.references(version["id"])["items"]

    # An unambiguous handler is valid without an explicit route.
    profiles["data"].handlers.append("cli.data_acquisition")
    operation = acquire(bundle)
    profiles["data"].handlers.remove("cli.data_acquisition")
    # Existing idempotency keys, reads and cancellation must still work.
    assert acquire(bundle)["id"] == operation["id"]
    assert service.cancel(operation["id"])["status"] == "CANCELLED"
    response = client.post("/api/official-acquisitions/" + operation["id"] + "/retry")
    assert response.status_code == 409 and "官方数据获取配置" in response.json()["detail"]
    with pytest.raises(HTTPException, match="官方数据获取配置"):
        service.check(version["id"])
    assert service.operation(operation["id"])["status"] == "CANCELLED"
    assert not assets.references(version["id"])["items"]


def test_cached_original_binding_readback_and_separate_states(bundle, monkeypatch):
    assets,service,version,source,payload,cached,client=bundle
    initial=cached.stat()
    operation=acquire(bundle)
    assert assets.references(version['id'])['items'][0]['kind']=='OFFICIAL_ACQUISITION'
    with pytest.raises(HTTPException):assets.archive(version['id'],{'archived':True})
    assert acquire(bundle)['id']==operation['id']
    service._execute(operation['id'])
    result=service.operation(operation['id'])
    assert result['status']=='READY',result
    assert result['result']['episodes']==2 and result['result']['obtained_by']=='CACHE_REUSE'
    assert result['network_received_bytes']==0
    current=assets.version(version['id'])
    assert current['availability']=='AVAILABLE' and current['integrity']==current['readability']=='PASSED'
    assert current['task_result']=='NOT_CHECKED' and 'managed_binding' not in current
    assert current['descriptor_sha256']==version['descriptor_sha256']
    assert client.get(f"/api/data-asset-versions/{version['id']}/official-file").content==payload
    assert cached.read_bytes()==payload and cached.stat().st_mtime_ns==initial.st_mtime_ns
    assert not list(service.root.glob('*/inspect-*'))
    assets.archive(version['id'],{'archived':True})
    with monkeypatch.context() as patch:
        patch.setattr(assets, 'acquisitions', None)
        with pytest.raises(HTTPException) as unavailable:
            assets.archive(version['id'], {'archived': False})
        assert unavailable.value.status_code == 503
        assert assets.version(version['id'])['last_official_check'] == current['last_official_check']
    assert client.get(f"/api/data-asset-versions/{version['id']}/official-file").status_code==409
    assert client.post(f"/api/data-asset-versions/{version['id']}/check-official").status_code==409


def test_acquisition_worker_uses_shared_cpu_budget_and_inherited_lease(bundle, monkeypatch):
    from local_platform.data_assets import acquisition as module
    _, service, *_ = bundle
    service.capacity.configure(task_cpu_slots=2)
    original, launches = module.SupervisedProcess, []
    def inspect(*args, **kwargs):
        active = service.capacity.snapshot()['active']
        assert len(active) == 1 and active[0]['scope'] == 'official_acquisition'
        assert active[0]['cpu_slots'] == 2 and active[0]['mode'] == 'cpu_shared'
        assert kwargs['env']['OMP_NUM_THREADS'] == kwargs['env']['MKL_NUM_THREADS'] == '2'
        assert kwargs['env']['CUDA_VISIBLE_DEVICES'] == ''
        assert len(kwargs['pass_fds']) == 2
        launches.append(args)
        return original(*args, **kwargs)
    monkeypatch.setattr(module, 'SupervisedProcess', inspect)
    operation = acquire(bundle)
    service._execute(operation['id'])
    assert service.operation(operation['id'])['status'] == 'READY'
    assert len(launches) == 1 and not service.capacity.snapshot()['active']


def test_cancel_waiting_acquisition_releases_queue_without_launch(bundle, monkeypatch):
    from local_platform.data_assets import acquisition as module
    _, service, *_ = bundle
    blocker = service.capacity.claim('test', 'busy', mode='cpu_shared',
                                     cpu_slots=service.capacity.snapshot()['cpu_slots'])
    monkeypatch.setattr(module, 'SupervisedProcess', lambda *a, **k: pytest.fail('Cancelled waiter launched'))
    operation = acquire(bundle)
    thread = threading.Thread(target=service._execute, args=(operation['id'],))
    thread.start()
    try:
        deadline = time.monotonic() + 3
        while not service.capacity.snapshot()['waiting'] and time.monotonic() < deadline:
            time.sleep(.01)
        assert service.capacity.snapshot()['waiting']
        assert service.cancel(operation['id'])['status'] == 'CANCELLED'
        thread.join(3)
        assert not thread.is_alive() and not service.capacity.snapshot()['waiting']
    finally:
        blocker.release()
        thread.join(3)


def test_formal_original_is_reused_without_download_cache(bundle):
    assets,service,version,source,payload,cached,client=bundle
    formal=service.runtime_root/'.local-data/source-replay'/source['id']/'source.zip'
    formal.parent.mkdir(parents=True)
    cached.rename(formal)
    operation=acquire(bundle,max_network_bytes=0)
    service._execute(operation['id'])
    result=service.operation(operation['id'])
    assert result['status']=='READY',result
    assert result['result']['obtained_by']=='SOURCE_REUSE'
    assert result['network_received_bytes']==0
    assert client.get(f"/api/data-asset-versions/{version['id']}/official-file").content==payload
    assert formal.read_bytes()==payload and not cached.exists()


def test_strict_authority_budget_identity_and_immutable_binding(bundle):
    assets,service,version,source,payload,cached,client=bundle
    body={'version_id':version['id']}
    for extra in ({'url':'http://127.0.0.1'},{'path':'/etc/passwd'},{'native_success':True}):
        assert client.post('/api/official-acquisitions',json=dict(body,**extra),headers={'Idempotency-Key':'invalid'}).status_code==422
    assert client.post('/api/official-acquisitions',json=body).status_code==422
    with pytest.raises(ValueError):acquire(bundle,max_storage_bytes=1024**2,max_expanded_bytes=1)
    operation=acquire(bundle)
    with pytest.raises(HTTPException):acquire(bundle,max_network_bytes=10)
    custom=assets.register({'name':'Fake official','custom_source':{'claimed_official':True}})['latest_version']
    with pytest.raises(HTTPException):service.acquire({'version_id':custom['id']},'custom')
    service.assets.registry.definitions[source['id']]['size_bytes']+=1
    service._execute(operation['id'])
    assert service.operation(operation['id'])['status']=='FAILED'
    assert not assets.references(version['id'])['items']


def test_cancel_retry_and_tampered_file_current_state(bundle):
    assets,service,version,source,payload,cached,client=bundle
    operation=acquire(bundle)
    assert service.cancel(operation['id'])['status']=='CANCELLED'
    service._execute(operation['id'])
    assert not (service.root/operation['id']/'source.zip').exists()
    service.retry(operation['id']);service._execute(operation['id'])
    assert service.operation(operation['id'])['status']=='READY'
    path=service.root/operation['id']/'source.zip'; path.write_bytes(b'x'+payload[1:])
    current=assets.version(version['id'])
    assert current['current_availability']=='UNKNOWN'
    assert current['verification_scope']=='LAST_RECORDED_CHECK'
    assert client.get(f"/api/data-asset-versions/{version['id']}/official-file").status_code==409
    refused = assets.version(version['id'])
    assert refused['availability'] == 'MISSING_OR_CHANGED'
    assert refused['last_official_check'] == current['last_official_check']
    assert client.post(f"/api/data-asset-versions/{version['id']}/references",json={'owner_kind':'EXTERNAL_CONSUMER','owner_id':'test'}).status_code==409
    previous=service.operation(operation['id'])['elapsed_seconds']
    service.check(version['id']);service._execute(operation['id'])
    assert service.operation(operation['id'])['status']=='FAILED'
    assert service.operation(operation['id'])['elapsed_seconds']>=previous
    assert cached.read_bytes()==payload and path.read_bytes()!=payload


def test_durable_queue_and_single_worker_lease(bundle):
    assets,service,version,source,payload,cached,client=bundle
    operation=acquire(bundle)
    service.start()
    other=OfficialAcquisitionService(assets,service.root.parent,runtime_root=service.runtime_root,capacity=service.capacity)
    with pytest.raises(RuntimeError):other.start()
    assets.acquisitions=service
    deadline=time.time()+10
    while service.operation(operation['id'])['status'] in {'QUEUED','RUNNING'} and time.time()<deadline:time.sleep(.03)
    assert service.operation(operation['id'])['status']=='READY'
    service.close()
    assert service.retry(operation['id'])['status']=='READY'


def worker_request(bundle,root):
    assets,service,version,source,*_=bundle
    operation=acquire(bundle)
    return dict(operation,source=source,registry_root=str(assets.registry.root),operation_root=str(root),
        runtime_root=str(root/'empty-runtime'),remaining_seconds=60,
        limits=dict(operation['limits'],max_network_bytes=1024**2))


def test_controlled_http_truncation_checkpoint_retry_and_cumulative_budget(bundle,tmp_path):
    payload=bundle[4]; requested=[]
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            start,end=map(int,self.headers['Range'].removeprefix('bytes=').split('-'));requested.append(start)
            self.send_response(206);self.send_header('Content-Range',f'bytes {start}-{end}/{len(payload)}');self.send_header('ETag','fixed');self.end_headers()
            self.wfile.write(payload[start:min(end+1,64)] if len(requested)==1 else payload[start:end+1])
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    root=tmp_path/'worker';root.mkdir();request=worker_request(bundle,root)
    calls=0
    def local_opener(req,timeout):
        nonlocal calls
        calls+=1
        assert req.full_url==bundle[3]['url']
        if calls==2:raise RuntimeError('controlled interruption')
        return urllib.request.urlopen(urllib.request.Request(f'http://127.0.0.1:{server.server_port}/source',headers=dict(req.header_items())),timeout=timeout)
    try:
        with pytest.raises(RuntimeError,match='controlled interruption'):run(request,opener=local_opener)
        checkpoint=json.loads((root/'transport/maniskill-unit-v1.progress.json').read_text())
        assert checkpoint['bytes']==64
        first=json.loads((root/'budget.json').read_text())['network_reserved_bytes']
        result=run(request,opener=local_opener)
        assert requested==[0,64] and result['readability']=='PASSED'
        assert result['network_reserved_bytes']>=first
        assert result['network_received_bytes']==len(payload)
        assert (root/'source.zip').read_bytes()==payload
    finally:server.shutdown();server.server_close();thread.join()


def test_network_zero_and_exhausted_time_remain_exhausted(bundle,tmp_path):
    root=tmp_path/'worker';root.mkdir();request=worker_request(bundle,root);request['limits']['max_network_bytes']=0
    with pytest.raises(ValueError,match='network budget'):run(request,opener=lambda *_:pytest.fail('network must not open'))
    assets,service,version,*_=bundle
    operation=service.operations(version['id'])['items'][0]
    with assets.repository.transaction() as db:
        record=service._get(db,operation['id']);service._save(db,record,status='FAILED',elapsed_seconds=record['limits']['max_seconds'])
    with pytest.raises(HTTPException):service.retry(operation['id'])


def test_private_redirects_protocols_and_hdf5_external_links_rejected(tmp_path,monkeypatch):
    for url in ['file:///etc/passwd','http://example.org/x','https://u:p@example.org/x','https://127.0.0.1/x','https://[::1]/x']:
        with pytest.raises(ValueError):public_url(url)
    path=tmp_path/'external.h5'
    with h5py.File(path,'w') as data:data['escape']=h5py.ExternalLink('/etc/passwd','data')
    with pytest.raises(ValueError,match='links'):scan_hdf5(path,{'benchmark_id':'libero'},1024)


def test_archive_traversal_symlink_and_expansion_budget(bundle,tmp_path):
    source=bundle[3]
    for name in ['../escape','/absolute','safe/../escape']:
        path=tmp_path/'unsafe.zip'
        with zipfile.ZipFile(path,'w') as out:out.writestr(name,b'bad')
        with pytest.raises(ValueError,match='Unsafe'):inspect_archive(path,source,tmp_path,1024)
    path=tmp_path/'link.zip'
    with zipfile.ZipFile(path,'w') as out:
        item=zipfile.ZipInfo('link');item.external_attr=(0o120777<<16);out.writestr(item,b'target')
    with pytest.raises(ValueError,match='link'):inspect_archive(path,source,tmp_path,1024)
    with pytest.raises(ValueError,match='budget'):inspect_archive(bundle[5],source,tmp_path,2)


def test_streaming_reader_pins_archive_and_releases_reference(bundle):
    assets,service,version,*_=bundle
    operation=acquire(bundle);service._execute(operation['id'])
    stream,*_=service.open_file(version['id'])
    try:
        with pytest.raises(HTTPException):assets.archive(version['id'],{'archived':True})
        assert stream.read(16)
    finally:stream.close()
    assert not assets.references(version['id'])['items']
    assert assets.archive(version['id'],{'archived':True})['archived']


def test_operation_symlink_preserved_and_rejected(bundle,tmp_path):
    assets,service,version,*_=bundle
    operation=acquire(bundle)
    outside=tmp_path/'outside';outside.mkdir()
    (service.root/operation['id']).symlink_to(outside,target_is_directory=True)
    service._execute(operation['id'])
    assert service.operation(operation['id'])['status']=='FAILED'
    assert not list(outside.iterdir())


def test_in_place_change_aborts_stream_and_retains_failure_evidence(bundle):
    assets,service,version,source,payload,*_=bundle
    operation=acquire(bundle);service._execute(operation['id'])
    stream,*_=service.open_file(version['id'])
    try:
        assert stream.read(8)==payload[:8]
        path=service.root/operation['id']/'source.zip'
        with path.open('r+b') as output:output.seek(16);output.write(b'CHANGED');output.flush()
        with pytest.raises(OSError,match='streaming'):stream.read(1024)
    finally:stream.close()
    current=assets.version(version['id'])
    assert current['availability']=='MISSING_OR_CHANGED'
    assert current['last_official_check']['check_kind']=='STREAM_FAILURE'
    assert current['last_official_check']['integrity']=='FAILED'
    assert not assets.references(version['id'])['items']


def test_redirect_never_reads_body_and_charges_persistent_hops(tmp_path):
    from local_platform.data_assets.acquisition_io import PublicRedirect
    from local_platform.data_assets.transfers import TransferBudget
    from types import SimpleNamespace
    budget=TransferBudget(tmp_path,tmp_path/'redirect-budget.json',{},max_network_bytes=200000,
        minimum_free_bytes=0,other_reserved_bytes=0,output_reserved_bytes=0,remaining_sources={})
    handler=PublicRedirect(budget,2,validate=lambda url:None)
    handler.request()
    opened=[]
    handler.parent=SimpleNamespace(open=lambda req,timeout:opened.append(req.full_url))
    class Body:
        closed=False
        def read(self,*_):pytest.fail('Redirect body must never be consumed')
        def close(self):self.closed=True
    request=urllib.request.Request('https://fixed.example/first');request.timeout=2
    body=Body();handler.http_error_302(request,body,302,'redirect',{'Location':'/next','Content-Length':str(2**40)})
    assert body.closed and opened==['https://fixed.example/next']
    state=json.loads((tmp_path/'redirect-budget.json').read_text())
    assert state['http_requests']==2 and state['network_reserved_bytes']==2*65536
    with pytest.raises(ValueError,match='request budget'):
        handler.http_error_302(request,Body(),302,'redirect',{'Location':'/next'})
    assert len(opened)==1
    exhausted=PublicRedirect(budget,3,validate=lambda url:None);exhausted.parent=handler.parent
    budget.max_network_bytes=2*65536
    with pytest.raises(ValueError,match='network budget'):
        exhausted.http_error_302(request,Body(),302,'redirect',{'Location':'/next'})
    assert len(opened)==1


def test_sigkill_scratch_recovered_only_under_operation_lease(bundle,tmp_path):
    import multiprocessing
    from local_platform.data_assets import acquisition_worker as worker
    root=tmp_path/'killed-worker';root.mkdir();request=worker_request(bundle,root)
    request['runtime_root']=str(bundle[1].runtime_root)
    context=multiprocessing.get_context('fork');ready=context.Event()
    def crash_target():
        def paused(path,source,directory,max_bytes):
            (directory/'trajectory.h5').write_bytes(b'owned interrupted extraction')
            ready.set();threading.Event().wait(20)
        worker.inspect_archive=paused
        worker.run(request)
    process=context.Process(target=crash_target);process.start()
    try:
        assert ready.wait(5)
        process.kill();process.join(5)
        assert process.exitcode!=0 and (root/'inspection/trajectory.h5').exists()
        result=worker.run(request)
        assert result['episodes']==2 and result['integrity']=='PASSED'
        assert not (root/'inspection').exists()
        assert json.loads((root/'budget.json').read_text())['scratch_cleanups']>=2
        assert bundle[5].read_bytes()==bundle[4]
        (root/'inspection').mkdir();(root/'inspection/unowned').write_text('keep')
        with pytest.raises(ValueError,match='Unrecognized'):worker.run(request)
        assert (root/'inspection/unowned').read_text()=='keep'
    finally:
        if process.is_alive():process.kill();process.join()


def test_tar_remains_archive_only_and_rejects_links_and_traversal(tmp_path):
    import tarfile
    path=tmp_path/'source.tar';source={'archive':'tar','benchmark_id':'robocasa'}
    with tarfile.open(path,'w') as out:
        item=tarfile.TarInfo('lerobot/data/item.parquet');item.size=4;out.addfile(item,io.BytesIO(b'data'))
    result=inspect_archive(path,source,tmp_path,1024)
    assert result['archive_readability']=='PASSED' and result['readability']=='NOT_SUPPORTED'
    assert result['task_result']=='NOT_CHECKED' and result['episodes'] is None
    for item in (tarfile.TarInfo('../escape'),tarfile.TarInfo('link')):
        if item.name=='link':item.type=tarfile.SYMTYPE;item.linkname='/etc/passwd'
        with tarfile.open(path,'w') as out:out.addfile(item)
        with pytest.raises(ValueError):inspect_archive(path,source,tmp_path,1024)


def test_cancel_running_worker_releases_pin_and_preserves_elapsed_budget(bundle,monkeypatch):
    from local_platform.data_assets import acquisition as module
    import sys
    from pathlib import Path
    assets,service,version,*_=bundle
    original=module.SupervisedProcess
    marker=service.root/'detached.pid'
    child=("import os,signal,time;from pathlib import Path;"
           "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
           f"Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(60)")
    worker=(f"import subprocess,sys,time;subprocess.Popen([sys.executable,'-c',{child!r}],"
            "close_fds=True,start_new_session=True);time.sleep(60)")
    def slow_worker(*args,**kwargs):
        return original([sys.executable,'-c',worker],**kwargs)
    monkeypatch.setattr(module,'SupervisedProcess',slow_worker)
    operation=acquire(bundle);thread=threading.Thread(target=service._execute,args=(operation['id'],));thread.start()
    deadline=time.time()+5
    while not marker.exists() and time.time()<deadline:time.sleep(.01)
    assert service.processes and marker.exists()
    descendant=int(marker.read_text())
    assert service.cancel(operation['id'])['status']=='CANCELLING'
    thread.join(5)
    assert not thread.is_alive()
    result=service.operation(operation['id'])
    assert result['status']=='CANCELLED' and result['elapsed_seconds']>0
    assert not Path(f'/proc/{descendant}').exists()
    assert not service.capacity.snapshot()['active']
    assert any(path.name.startswith('cleanup-') for path in (service.root/operation['id']).glob('*.json'))
    assert not assets.references(version['id'])['items']
    retried=service.retry(operation['id'])
    assert retried['elapsed_seconds']==result['elapsed_seconds']


def test_response_headers_bound_interim_responses_and_restore_body_stream():
    from local_platform.data_assets.acquisition_io import BoundedHTTPResponse,HEADER_LIMIT
    class Socket:
        def __init__(self,data):self.data=data
        def makefile(self,*args):return io.BytesIO(self.data)
    # Body size is independent of the header limit once header parsing finishes.
    body=b'x'*(HEADER_LIMIT+1)
    response=BoundedHTTPResponse(Socket(b'HTTP/1.1 200 OK\r\nContent-Length: '+str(len(body)).encode()+b'\r\n\r\n'+body))
    response.begin();assert response.read()==body
    for header in (
        b'HTTP/1.1 200 OK\r\n'+b'X-Large: '+b'a'*HEADER_LIMIT+b'\r\n\r\n',
        b'HTTP/1.1 100 Continue\r\nX-Data: '+b'a'*40000+b'\r\n\r\n'+b'HTTP/1.1 100 Continue\r\nX-Data: '+b'a'*40000+b'\r\n\r\nHTTP/1.1 200 OK\r\n\r\n'):
        response=BoundedHTTPResponse(Socket(header))
        with pytest.raises(ValueError,match='cumulative 64 KiB'):response.begin()


def test_first_http_request_reserves_header_budget_before_network(tmp_path):
    from local_platform.data_assets.acquisition_io import PublicRedirect,HEADER_LIMIT
    from local_platform.data_assets.transfers import TransferBudget
    state={}
    budget=TransferBudget(tmp_path,tmp_path/'budget.json',state,max_network_bytes=HEADER_LIMIT-1,
        minimum_free_bytes=0,other_reserved_bytes=0,output_reserved_bytes=0,remaining_sources={})
    handler=PublicRedirect(budget,3)
    with pytest.raises(ValueError,match='network budget'):handler.request()
    assert state.get('http_requests',0)==0
    budget.max_network_bytes=HEADER_LIMIT
    handler.request()
    restored=json.loads((tmp_path/'budget.json').read_text())
    assert restored['http_requests']==1 and restored['network_reserved_bytes']==HEADER_LIMIT


def test_legacy_check_is_history_without_losing_available_original(bundle):
    assets,service,version,*_=bundle
    operation=acquire(bundle);service._execute(operation['id'])
    with assets.repository.transaction() as db:
        state=json.loads(db.execute('SELECT current_state FROM official_bindings WHERE version_id=?',(version['id'],)).fetchone()[0])
        state.pop('checker_identity');state.pop('checker_identity_stable')
        legacy=dict(state,checked_at='2026-01-01T00:00:00Z')
        db.execute('UPDATE official_bindings SET current_state=? WHERE version_id=?',(json.dumps(state),version['id']))
        db.execute('INSERT INTO official_checks(version_id,report) VALUES (?,?)',(version['id'],json.dumps(legacy)))
    current=assets.version(version['id'])
    assert current['availability']=='AVAILABLE' and current['integrity']=='PASSED'
    assert current['readability']==current['archive_readability']=='PASSED'
    assert current['verification_scope']=='LAST_RECORDED_CHECK'
    assert current['last_official_check']['readability']=='PASSED'
    assert 'checker_identity' not in current['last_official_check']
    stream,*_=service.open_file(version['id']);stream.close()
    service.check(version['id']);service._execute(operation['id'])
    restored=assets.version(version['id'])
    assert restored['readability']=='PASSED' and 'format_notice' not in restored
    assert restored['last_official_check']['checker_identity']['libraries']['h5py']
    history=[json.loads(row[0]) for row in assets.repository.db.execute('SELECT report FROM official_checks ORDER BY id')]
    assert len(history)==3 and history[1]==legacy


@pytest.mark.parametrize('change',['source','library'])
def test_checker_drift_only_invalidates_format_evidence(bundle,monkeypatch,change):
    from copy import deepcopy
    from local_platform.data_assets import acquisition as module
    assets,service,version,*_=bundle
    operation=acquire(bundle);service._execute(operation['id'])
    original=assets.version(version['id'])['last_official_check']
    changed=deepcopy(original['checker_identity'])
    if change=='source':changed['source_sha256']['generation/source_replay.py']='0'*64
    else:changed['libraries']['numpy']='future-version'
    monkeypatch.setattr(module,'checker_identity',lambda:changed)
    current=assets.version(version['id'])
    assert current['availability']=='AVAILABLE' and current['integrity']=='PASSED'
    assert current['readability']=='PASSED'
    assert current['verification_scope']=='LAST_RECORDED_CHECK'
    with assets._transaction() as db:
        service.refresh(db,version_id=version['id'])
        refreshed=json.loads(db.execute('SELECT current_state FROM official_bindings WHERE version_id=?',(version['id'],)).fetchone()[0])
    assert refreshed['readability']=='NOT_CHECKED' and refreshed['format_notice']
    assert current['last_official_check']==original
    assert current['task_result']=='NOT_CHECKED'


def test_worker_rejects_checker_identity_drift_during_scan(bundle,tmp_path,monkeypatch):
    from copy import deepcopy
    from local_platform.data_assets import acquisition_worker as worker
    root=tmp_path/'identity-worker';root.mkdir();request=worker_request(bundle,root)
    request['runtime_root']=str(bundle[1].runtime_root)
    before=worker.checker_identity(runtime=True);after=deepcopy(before)
    after['source_sha256']['data_assets/acquisition_io.py']='0'*64
    calls=iter((before,after))
    monkeypatch.setattr(worker,'checker_identity',lambda **kwargs:next(calls))
    result=worker.run(request)
    assert result['availability']=='AVAILABLE' and result['integrity']=='PASSED'
    assert result['readability']==result['archive_readability']=='NOT_CHECKED'
    assert result['checker_identity']==before and result['checker_identity_stable'] is False
    assert result['errors'] and not (root/'inspection').exists()
