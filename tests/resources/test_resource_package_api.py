"""Package HTTP transfer uses exact refs, fresh storage and deterministic cleanup."""
import asyncio
import hashlib
import os
import tempfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from starlette.requests import ClientDisconnect

from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resources.service import reference
from local_platform.resource_files.service import ResourceFileService
from local_platform.resource_files.api import mount_resource_files_api
from local_platform.resource_files.packages import ResourcePackageService
from local_platform.resource_files.package_api import mount_resource_packages_api, ResourcePackageResponse


DATA = b'<mujoco><worldbody><geom type="sphere" size="0.1"/></worldbody></mujoco>'


@pytest.fixture
def peers(tmp_path):
    resources, clients, services = [], [], []
    try:
        for name in ('source', 'destination'):
            resource = ResourceService(tmp_path / name)
            files = ResourceFileService(resource, tmp_path / name)
            service = ResourcePackageService(files)
            app = FastAPI(); mount_resource_api(app, resource); mount_resource_files_api(app, files); mount_resource_packages_api(app, service)
            resources.append(resource); services.append(service); clients.append(TestClient(app))
        yield clients, services
    finally:
        for client in clients: client.close()
        for resource in resources: resource.close()


def create(client):
    response = client.post('/api/resources', json={'kind':'asset','name':'Byte-bearing resource','data':{
        'asset_type':'object','format':'mjcf','entrypoint':'model.xml','files':[{'path':'model.xml','size_bytes':len(DATA),'sha256':hashlib.sha256(DATA).hexdigest()}]}})
    assert response.status_code == 201
    asset = response.json()
    root = f"/api/resource-files/{asset['resource_id']}/versions/{asset['version_id']}"
    assert client.put(root+'/content?path=model.xml',content=DATA).status_code == 200
    scene = client.post('/api/resources', json={'kind':'scene','name':'Scene with actual asset','data':{'objects':[{
        'node_id':'object','asset':reference(asset),'position':[0,0,.1]}]}}).json()
    return asset, scene, root


def test_package_roundtrip_into_fresh_storage_and_idempotence(peers):
    (source, target), services = peers
    asset, scene, file_root = create(source)
    route=f"/api/resource-packages/{scene['resource_id']}/versions/{scene['version_id']}/export"
    response=source.get(route)
    assert response.status_code==200 and response.headers['content-type']=='application/zip'
    assert response.headers['x-content-type-options']=='nosniff'
    assert response.headers['content-disposition'].startswith('attachment;')
    assert int(response.headers['content-length'])==len(response.content)
    assert not list(services[0].files.root.glob('.package-*'))
    imported=target.post('/api/resource-packages/import',content=response.content,headers={'Content-Type':'application/zip'})
    assert imported.status_code==201,imported.text
    body=imported.json();assert body['roots']==[scene] and body['imported_versions']==2 and body['blob_count']==1 and body['byte_count']==len(DATA)
    assert target.get(file_root+'/content?path=model.xml').content==DATA
    assert target.get(file_root+'/checks').json()=={'items':[]}
    assert target.post('/api/resource-packages/import',content=response.content).json()['existing_versions']==2
    assert len(list(services[1].files.root.iterdir()))==1
    assert scene['executable'] is False


def test_missing_export_source_returns_error_not_partial_download(peers):
    (source,_),services=peers
    asset,scene,_=create(source)
    (services[0].files.root/hashlib.sha256(DATA).hexdigest()).unlink()
    response=source.get(f"/api/resource-packages/{scene['resource_id']}/versions/{scene['version_id']}/export")
    assert response.status_code==409
    assert not list(services[0].files.root.glob('.package-*'))


def test_bad_raw_uploads_leave_no_staging_or_metadata(peers,monkeypatch):
    (_,target),services=peers
    from local_platform.resource_files import package_api
    assert target.post('/api/resource-packages/import',content=b'not zip').status_code==422
    assert target.post('/api/resource-packages/import',content=b'x',headers={'Content-Length':'invalid'}).status_code==422
    assert target.post('/api/resource-packages/import',content=b'x',headers={'Content-Length':'2'}).status_code==422
    monkeypatch.setattr(package_api,'MAX_ARCHIVE_BYTES',8)
    assert target.post('/api/resource-packages/import',content=b'x'*9).status_code==413
    assert target.post('/api/resource-packages/import',content=iter([b'123456',b'789'])).status_code==413
    assert target.get('/api/resources').json()['total']==0
    assert list(services[1].files.root.iterdir())==[]


@pytest.mark.parametrize('stage',['start','body'])
def test_export_response_removes_temporary_archive_on_failed_send(tmp_path,stage):
    temporary=tempfile.NamedTemporaryFile(dir=tmp_path,prefix='.package-')
    temporary.write(b'zip bytes');temporary.seek(0)
    name=temporary.name
    response=ResourcePackageResponse(temporary,'bundle.zip')
    async def run():
        async def receive():return {'type':'http.disconnect'}
        async def send(message):
            if message['type']=='http.response.'+stage:raise OSError('connection closed')
        with pytest.raises(ClientDisconnect):
            await response({'type':'http','asgi':{'spec_version':'2.4'}},receive,send)
    asyncio.run(run())
    assert temporary.closed and not os.path.lexists(name)


def test_package_upload_disconnect_closes_temporary_file(peers):
    (_,target),services=peers
    service=services[1]
    app=FastAPI();router=mount_resource_packages_api(app,service)
    endpoint=next(route.endpoint for route in router.routes if route.path.endswith('/import'))
    class InterruptedRequest:
        headers={}
        async def stream(self):
            yield b'partial zip'
            raise ClientDisconnect()
    with pytest.raises(ClientDisconnect):asyncio.run(endpoint(InterruptedRequest()))
    assert list(service.files.root.iterdir())==[]


def test_package_cleanup_runs_off_the_event_loop(tmp_path):
    import threading
    from unittest.mock import Mock

    main = threading.get_ident()
    threads = []
    with tempfile.TemporaryFile(dir=tmp_path) as file:
        archive = Mock(wraps=file)
        archive.close.side_effect = lambda: threads.append(threading.get_ident())
        response = ResourcePackageResponse(archive, 'resource.zip')

        async def send(message):
            pass

        asyncio.run(response({'type': 'http', 'asgi': {'spec_version': '2.4'}}, None, send))
    assert len(threads) == 1 and threads[0] != main
