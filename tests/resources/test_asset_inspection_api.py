"""Native loading and browser bundles remain separate from resource execution eligibility."""
import fcntl
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import struct
import subprocess
import sys

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from PIL import Image
import pytest

from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resources.service import reference
from local_platform.resource_files.service import ResourceFileService
from local_platform.resource_files.api import mount_resource_files_api
from local_platform.asset_inspection.service import AssetInspectionService, encoded
from local_platform.asset_inspection.api import mount_asset_inspection_api

XML=b'<mujoco><option timestep=".002"/><worldbody><body pos="0 0 1"><freejoint/><geom type="sphere" size=".1" mass="1"/></body></worldbody></mujoco>'


def glb(document, binary=b''):
    data=json.dumps(document,separators=(',',':')).encode();data+=b' '*((-len(data))%4)
    result=struct.pack('<II',len(data),0x4e4f534a)+data
    if binary:
        binary+=b'\0'*((-len(binary))%4);result+=struct.pack('<II',len(binary),0x004e4942)+binary
    return struct.pack('<4sII',b'glTF',2,len(result)+12)+result


def triangle():
    binary=struct.pack('<9f',0,0,0,1,0,0,0,1,0)
    document={'asset':{'version':'2.0'},'buffers':[{'byteLength':len(binary)}],
        'bufferViews':[{'buffer':0,'byteLength':len(binary)}],
        'accessors':[{'bufferView':0,'componentType':5126,'count':3,'type':'VEC3','min':[0,0,0],'max':[1,1,0]}],
        'meshes':[{'primitives':[{'attributes':{'POSITION':0}}]}],'nodes':[{'mesh':0}],
        'scenes':[{'nodes':[0]}],'scene':0}
    return document,binary


@pytest.fixture
def api(tmp_path, execution_capacity):
    resources=ResourceService(tmp_path);files=ResourceFileService(resources,tmp_path)
    inspections=AssetInspectionService(files,tmp_path, capacity=execution_capacity)
    app=FastAPI();mount_resource_api(app,resources);mount_resource_files_api(app,files);mount_asset_inspection_api(app,inspections)
    with TestClient(app) as client:yield client,resources,files,inspections
    resources.close()


def create(client,data=XML,format='mjcf',name='model.xml',extras=None,**properties):
    payload={name:data,**(extras or {})}
    response=client.post('/api/resources',json={'kind':'asset','name':'Inspection asset','data':{
        'asset_type':'object','format':format,'entrypoint':name,'files':[{'path':path,'size_bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()} for path,raw in payload.items()],**properties}})
    assert response.status_code==201,response.text
    record=response.json()
    for path,raw in payload.items():
        uploaded=client.put(f"/api/resource-files/{record['resource_id']}/versions/{record['version_id']}/content",params={'path':path},content=raw)
        assert uploaded.status_code==200,uploaded.text
    return record


def route(record):return f"/api/asset-inspections/{record['resource_id']}/versions/{record['version_id']}"


def fake_result():
    return {'schema_version':'asset-native-inspection.v1','engine_load':{'status':'passed'},
        'physics':{'status':'passed','requested_steps':10,'completed_steps':10},'model':{'engine':'mujoco','engine_version':'3.16.0'},
        'runtime_identity':{'sha256':'1'*64},'geometry':{'schema_version':'mujoco-geometry.v1','complete':True,'geoms':[],'meshes':[],'omitted_geoms':[]},'limitations':[]}


def test_real_subprocess_load_step_geometry_and_restart(api,tmp_path):
    client,resources,files,service=api;record=create(client)
    response=client.post(route(record),json={'steps':7});assert response.status_code==201,response.text
    report=response.json();assert report['status']=='completed',report
    assert report['engine_load']['status']=='passed' and report['physics']['status']=='passed'
    assert report['physics']['completed_steps']==7 and report['physics']['simulation_seconds']==pytest.approx(.014)
    assert report['task_execution']=='not_checked'
    response=client.get(report['geometry']['url'])
    assert hashlib.sha256(response.content).hexdigest()==report['geometry']['sha256']
    geometry=response.json()
    assert geometry['geoms'][0]['type']=='sphere' and geometry['geoms'][0]['position'][2]==1
    assert hashlib.sha256(encoded(geometry)).hexdigest()==report['geometry']['sha256']
    assert client.get('/api/resources/'+record['resource_id']).json()==record
    assert client.get('/api/resources/'+record['resource_id']+'/references').json()['external_items']==[]
    assert not list(service.directory.glob('request-*'))
    restarted=AssetInspectionService(files,tmp_path, capacity=service.capacity)
    assert restarted.history(record['resource_id'],record['version_id'])['items']==[report]


def test_compile_failure_is_not_static_failure_or_physics_pass(api):
    client,_,_,_=api;record=create(client,b'<mujoco><worldbody><geom type="not-a-type"/></worldbody></mujoco>')
    report=client.post(route(record),json={}).json()
    assert report['static_check']['status']=='passed'
    assert report['engine_load']['status']=='failed' and report['physics']['status']=='not_checked'
    assert not report['geometry']['complete']


def test_missing_native_import_preserves_load_diagnosis_and_unavailable_identity(api):
    client, _, _, service = api
    record = create(client)
    result = fake_result()
    result.update(engine_load={'status': 'failed', 'diagnosis': "ModuleNotFoundError: No module named 'mujoco'"},
                  physics={'status': 'not_checked', 'requested_steps': 10, 'completed_steps': 0},
                  model={}, runtime_identity=None)
    result['geometry']['complete'] = False
    service.runner = lambda *args: result
    report = client.post(route(record), json={}).json()
    assert report['status'] == 'completed'
    assert report['engine_load'] == result['engine_load']
    assert report['physics']['status'] == 'not_checked'
    assert report['runtime_identity'] is None
    result['engine_load'] = {'status': 'passed'}
    report = client.post(route(record), json={}).json()
    assert report['status'] == 'failed' and '运行身份' in report['error']


def test_missing_blob_or_dtd_never_reaches_worker(api):
    client,_,files,service=api;record=create(client)
    (files.root/record['data']['files'][0]['sha256']).unlink()
    service.runner=lambda *args:pytest.fail('worker must not run')
    report=client.post(route(record),json={}).json()
    assert report['status']=='failed' and report['engine_load']['status']=='not_checked'
    assert client.delete('/api/resources/'+record['resource_id']).status_code==200


def test_engine_version_binding_and_declared_units(api):
    client,_,_,_=api;asset=create(client)
    adaptation=client.post('/api/resources',json={'kind':'adaptation','name':'wrong engine version','data':{
        'asset':reference(asset),'engine':'mujoco','engine_version':'0.0.0','entrypoint':'model.xml','files':asset['data']['files']}}).json()
    report=client.post(route(adaptation),json={}).json()
    assert report['engine_load']['status']=='failed' and report['physics']['status']=='not_checked'
    assert '0.0.0' in report['engine_load']['diagnosis']
    centimeters=create(client,units='cm')
    assert client.post(route(centimeters),json={}).status_code==422


@pytest.mark.parametrize('value',[0,101,True,'10',1.5])
def test_step_contract_is_strict(api,value):
    client,_,_,_=api;record=create(client)
    assert client.post(route(record),json={'steps':value}).status_code==422


def test_worker_failure_unpins_and_cleans_staging(api):
    client,resources,_,service=api;record=create(client)
    def fail(request,scratch):
        assert Path(request['entrypoint']).read_bytes()==XML
        with pytest.raises(HTTPException) as error:resources.delete(record['resource_id'])
        assert error.value.status_code==409
        raise HTTPException(503,'worker unavailable')
    service.runner=fail
    report=client.post(route(record),json={}).json();assert report['status']=='failed'
    assert report['error']=='worker unavailable' and not list(service.directory.glob('request-*'))
    assert client.delete('/api/resources/'+record['resource_id']).status_code==200


def test_native_gate_busy_and_orphan_recovery(api,tmp_path):
    client,resources,files,service=api;record=create(client)
    with (service.directory/'worker.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        assert client.post(route(record),json={}).status_code==409
        fcntl.flock(lock,fcntl.LOCK_UN)
    pending={'id':'ain-orphan','resource':reference(record),'created_at':'old','status':'running'}
    with resources.repository.transaction():
        resources.repository.db.execute('INSERT INTO asset_inspections VALUES(?,?,?,?)',(pending['id'],record['version_id'],'old',json.dumps(pending)))
        resources.repository.pin('asset_inspection',pending['id'],record['version_id'])
    recovered=AssetInspectionService(files,tmp_path, capacity=service.capacity).history(record['resource_id'],record['version_id'])['items'][0]
    assert recovered['status']=='interrupted'
    assert client.delete('/api/resources/'+record['resource_id']).status_code==200


def _pending_staging(resources, service, record, name):
    pending = {'id': name, 'resource': reference(record), 'created_at': 'old', 'status': 'running'}
    with resources.repository.transaction():
        resources.repository.db.execute('INSERT INTO asset_inspections VALUES(?,?,?,?)',
            (pending['id'], record['version_id'], 'old', json.dumps(pending)))
        resources.repository.pin('asset_inspection', pending['id'], record['version_id'])
    scratch = service._create_staging(pending)
    (scratch / 'files').mkdir()
    (scratch / 'files' / 'model.xml').write_bytes(XML)
    return pending, scratch


def test_owned_orphan_recovery_inventories_files_and_preserves_unknown_directories(api, tmp_path):
    client, resources, files, service = api
    record = create(client)
    with service._gate():
        pending, scratch = _pending_staging(resources, service, record, 'ain-owned-orphan')
        (scratch / 'stderr.log').write_text('diagnostic')
    unknown = service.directory / 'request-unknown'
    unknown.mkdir(); (unknown / 'unowned.txt').write_text('keep')
    restarted = AssetInspectionService(files, tmp_path, capacity=service.capacity)
    report = restarted.history(record['resource_id'], record['version_id'])['items'][0]
    assert report['status'] == 'interrupted' and report['staging_cleanup']['status'] == 'completed'
    assert not scratch.exists() and (unknown / 'unowned.txt').read_text() == 'keep'
    journal = json.loads(resources.repository.db.execute(
        'SELECT document FROM asset_inspection_cleanup WHERE report_id=?', (pending['id'],)).fetchone()[0])
    assert journal['status'] == 'completed'
    item = next(item for item in journal['files'] if item['path'] == 'files/model.xml')
    assert item['sha256'] == item['retained_blob_sha256'] == hashlib.sha256(XML).hexdigest()
    assert report['staging_cleanup']['inventory_sha256'] == hashlib.sha256(encoded(journal)).hexdigest()
    assert client.delete('/api/resources/' + record['resource_id']).status_code == 200
    assert resources.repository.db.execute('SELECT COUNT(*) FROM asset_inspection_cleanup').fetchone()[0] == 0


def test_recovery_does_not_unlink_symlinks_or_release_protected_input(api, tmp_path):
    client, resources, files, service = api
    record = create(client)
    outside = tmp_path / 'keep.txt'; outside.write_text('keep')
    with service._gate():
        pending, scratch = _pending_staging(resources, service, record, 'ain-symlink-orphan')
        (scratch / 'unsafe').symlink_to(outside)
    restarted = AssetInspectionService(files, tmp_path, capacity=service.capacity)
    report = restarted.history(record['resource_id'], record['version_id'])['items'][0]
    assert report['staging_cleanup']['status'] == 'retained'
    assert outside.read_text() == 'keep' and (scratch / 'unsafe').is_symlink()
    assert client.delete('/api/resources/' + record['resource_id']).status_code == 409
    assert client.post(route(record), json={}).status_code == 409
    (scratch / 'unsafe').unlink()
    restarted = AssetInspectionService(files, tmp_path, capacity=service.capacity)
    assert not scratch.exists()
    assert restarted.history(record['resource_id'], record['version_id'])['items'][0]['staging_cleanup']['status'] == 'completed'
    assert client.delete('/api/resources/' + record['resource_id']).status_code == 200


def test_cleanup_restarts_from_durable_inventory_after_partial_deletion(api, tmp_path, monkeypatch):
    client, resources, files, service = api
    record = create(client)
    with service._gate():
        pending, scratch = _pending_staging(resources, service, record, 'ain-partial-cleanup')
    original = Path.unlink
    def interrupted(path, *args, **kwargs):
        if path == scratch / 'files' / 'model.xml': raise OSError('simulated cleanup interruption')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'unlink', interrupted)
    restarted = AssetInspectionService(files, tmp_path, capacity=service.capacity)
    assert restarted.history(record['resource_id'], record['version_id'])['items'][0]['staging_cleanup']['status'] == 'retained'
    assert not (scratch / '.asset-inspection-owner.json').exists()
    journal = json.loads(resources.repository.db.execute(
        'SELECT document FROM asset_inspection_cleanup WHERE report_id=?', (pending['id'],)).fetchone()[0])
    assert journal['status'] == 'deleting' and len(journal['files']) == 2
    monkeypatch.setattr(Path, 'unlink', original)
    restarted = AssetInspectionService(files, tmp_path, capacity=service.capacity)
    assert not scratch.exists()
    report = restarted.history(record['resource_id'], record['version_id'])['items'][0]
    assert report['staging_cleanup']['status'] == 'completed' and report['staging_cleanup']['file_count'] == 2
    assert client.delete('/api/resources/' + record['resource_id']).status_code == 200


def test_inherited_worker_gate_prevents_recovery_until_child_exits(api, tmp_path):
    client, resources, files, service = api
    record = create(client)
    child = None
    try:
        with service._gate():
            pending, scratch = _pending_staging(resources, service, record, 'ain-child-active')
            child = subprocess.Popen([sys.executable, '-c',
                "import sys; print('ready', flush=True); sys.stdin.read(1)"],
                pass_fds=(service._gate_fd,), stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            assert child.stdout.readline().strip() == 'ready'
        restarted = AssetInspectionService(files, tmp_path, capacity=service.capacity)
        assert scratch.exists()
        assert restarted.history(record['resource_id'], record['version_id'])['items'][0]['status'] == 'running'
        assert client.post(route(record), json={}).status_code == 409
        child.stdin.close(); child.wait(timeout=5)
        restarted = AssetInspectionService(files, tmp_path, capacity=service.capacity)
        assert not scratch.exists()
        assert restarted.history(record['resource_id'], record['version_id'])['items'][0]['status'] == 'interrupted'
    finally:
        if child is not None and child.poll() is None:
            child.kill(); child.wait(timeout=5)


def test_real_worker_launch_inherits_the_exclusive_gate(api, monkeypatch):
    client, _, _, service = api
    record = create(client)
    from local_platform.asset_inspection.service import SupervisedProcess
    original = SupervisedProcess
    inherited, launched = [], []
    def run(*args, **kwargs):
        inherited.extend(kwargs['pass_fds'])
        assert len(kwargs['pass_fds']) == 3 and service._gate_fd in kwargs['pass_fds']
        assert kwargs['env']['SIM_PLATFORM_CPU_SLOTS'] == kwargs['env']['OMP_NUM_THREADS']
        assert kwargs['env']['CUDA_VISIBLE_DEVICES'] == ''
        os.fstat(kwargs['pass_fds'][0])
        launched.append(original(*args, **kwargs))
        return launched[-1]
    monkeypatch.setattr('local_platform.asset_inspection.service.SupervisedProcess', run)
    report = client.post(route(record), json={}).json()
    assert report['physics']['status'] == 'passed' and len(inherited) == 3
    assert report['staging_cleanup']['status'] == 'completed'
    # The verified receipt is kept as lease-journal evidence, not as a file
    # in the shared service directory.
    [process] = launched
    assert process._cleanup_confirmed and process.returncode == 0
    assert not list(service.directory.glob('cleanup-*'))
    assert not service.capacity.snapshot()['active']


def test_constructor_error_reaps_registered_child_before_deleting_inputs(api, monkeypatch):
    from local_platform.asset_inspection.service import SupervisedProcess
    client, _, _, service = api
    record = create(client)
    children = []

    def fail_after_registration(command, **kwargs):
        child = SupervisedProcess([sys.executable, '-c', 'import time; time.sleep(60)'], **kwargs)
        children.append(child)
        raise RuntimeError('fixture error after supervisor registration')

    monkeypatch.setattr('local_platform.asset_inspection.service.SupervisedProcess', fail_after_registration)
    try:
        report = client.post(route(record), json={}).json()
        assert report['status'] == 'failed'
        assert 'after supervisor registration' in report['error']
        assert report['staging_cleanup']['status'] == 'completed'
        assert len(children) == 1 and children[0].returncode is not None
        assert not service.processes and not service.capacity.snapshot()['active']
    finally:
        for child in children:
            child.stop_and_reap()


def test_same_service_inspections_overlap_without_recovering_active_siblings(api, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    import time
    client, resources, files, service = api
    record = create(client)
    service.capacity.configure(2)
    ready, finish, leases = threading.Condition(), threading.Event(), []
    def worker(request, scratch):
        lease = service._assert_execution()
        with ready:
            leases.append(lease.id)
            ready.notify_all()
        assert finish.wait(5)
        lease.assert_current()
        return fake_result()
    monkeypatch.setattr(service, 'runner', worker)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(service.inspect, record['resource_id'], record['version_id']) for _ in range(2)]
        try:
            with ready:
                deadline = time.monotonic() + 3
                while len(leases) < 2 and time.monotonic() < deadline:
                    ready.wait(.05)
            assert len(set(leases)) == 2 and service.capacity.snapshot()['cpu_used'] == 2
            competing = AssetInspectionService(files, tmp_path, capacity=service.capacity)
            assert all(report['status'] == 'running' for report in competing.history(record['resource_id'], record['version_id'])['items'])
            with pytest.raises(HTTPException) as error:
                competing.inspect(record['resource_id'], record['version_id'])
            assert error.value.status_code == 409
        finally:
            finish.set()
        assert all(future.result(3)['status'] == 'completed' for future in futures)
    assert service.capacity.snapshot()['cpu_used'] == 0
    assert not resources.incoming(record['resource_id'])['external_items']


def test_inspection_lost_lease_cannot_publish_geometry(api, monkeypatch):
    from local_platform.execution_capacity import LeaseLostError
    client, resources, _, service = api
    record = create(client)
    def lose_lease(request, scratch):
        service._assert_execution().release('failed')
        return fake_result()
    monkeypatch.setattr(service, 'runner', lose_lease)
    with pytest.raises(LeaseLostError):
        service.inspect(record['resource_id'], record['version_id'])
    rows = service.history(record['resource_id'], record['version_id'])['items']
    assert len(rows) == 1 and rows[0]['status'] == 'running'
    assert resources.repository.db.execute('SELECT count(*) FROM asset_inspection_geometry').fetchone()[0] == 0
    service.close()


def test_geometry_corruption_and_history_retention(api):
    client,resources,_,service=api;record=create(client)
    service.runner=lambda *args:fake_result()
    reports=[client.post(route(record),json={}).json() for _ in range(12)]
    assert len(client.get(route(record)).json()['items'])==10
    assert client.get(reports[0]['geometry']['url']).status_code==404
    with resources.repository.transaction():resources.repository.db.execute('UPDATE asset_inspection_geometry SET body=? WHERE report_id=?',(b'{}',reports[-1]['id']))
    assert client.get(reports[-1]['geometry']['url']).status_code==409
    assert client.delete('/api/resources/'+record['resource_id']).status_code==200
    assert resources.repository.db.execute('SELECT COUNT(*) FROM asset_inspection_geometry').fetchone()[0]==0


def test_bad_worker_result_cannot_leave_nonfinite_or_oversized_report(api,monkeypatch):
    client,_,_,service=api;record=create(client)
    result=fake_result();result['model']['mass']=float('nan');service.runner=lambda *args:result
    report=client.post(route(record),json={}).json();assert report['status']=='failed'
    assert 'model' not in report
    result=fake_result();result['model']['label']='x'*2000;service.runner=lambda *args:result
    monkeypatch.setattr('local_platform.asset_inspection.service.MAX_REPORT',1000)
    report=client.post(route(record),json={}).json();assert report['status']=='failed' and 'model' not in report
    assert client.delete('/api/resources/'+record['resource_id']).status_code==200


def test_valid_glb_bundle_is_local_visual_only(api):
    client,_,_,_=api;doc,raw=triangle();record=create(client,glb(doc,raw),'glb','models/triangle.glb')
    response=client.get(route(record)+'/visual-bundle');assert response.status_code==200,response.text
    result=response.json();assert result['format']=='glb'
    assert result['files'][0]['url'].startswith('/api/resource-files/')
    assert client.get(result['files'][0]['url']).content==glb(doc,raw)
    assert client.get(route(record)).json()['items']==[]
    assert client.post(route(record),json={}).status_code==422


@pytest.mark.parametrize('fault',['cycle','parents','count','draw','extension','instance','scene','depth'])
def test_glb_visual_profile_rejects_unbounded_or_unsupported_scene(api,fault):
    client,_,_,_=api;doc,raw=triangle()
    if fault=='cycle':doc['nodes'][0]['children']=[0]
    elif fault=='parents':doc['nodes']=[{'children':[1,1]},{}]
    elif fault=='count':doc['accessors'][0]['count']=1000001
    elif fault=='draw':doc['accessors'][0]['count']=900000;doc['nodes']=[{'mesh':0} for _ in range(3)];doc['scenes'][0]['nodes']=[0,1,2]
    elif fault=='extension':doc['extensionsRequired']=['KHR_draco_mesh_compression']
    elif fault=='instance':doc['nodes'][0]['extensions']={'EXT_mesh_gpu_instancing':{}}
    elif fault=='scene':doc.pop('scenes')
    else:doc['nodes']=[{'children':[i+1]} for i in range(130)]+[{}]
    record=create(client,glb(doc,raw),'glb','asset.glb')
    assert client.get(route(record)+'/visual-bundle').status_code==422


def test_glb_local_image_dimensions_and_network_rejection(api,monkeypatch):
    client,_,_,_=api;doc,raw=triangle();doc['images']=[{'uri':'texture.png'}]
    image=BytesIO();Image.new('RGB',(8,8)).save(image,format='PNG')
    record=create(client,glb(doc,raw),'glb','models/asset.glb',{'models/texture.png':image.getvalue()})
    assert client.get(route(record)+'/visual-bundle').status_code==200
    monkeypatch.setattr('local_platform.asset_inspection.visual.MAX_IMAGE_PIXELS',63)
    assert client.get(route(record)+'/visual-bundle').status_code==422
    doc['images'][0]['uri']='https://example.org/texture.png'
    record=create(client,glb(doc,raw),'glb','asset.glb')
    assert client.get(route(record)+'/visual-bundle').status_code==422


def test_glb_memory_limit_and_missing_dependency(api,monkeypatch):
    client,_,files,_=api;doc,raw=triangle();record=create(client,glb(doc,raw),'glb','asset.glb')
    monkeypatch.setattr('local_platform.asset_inspection.visual.MAX_VISUAL_BYTES',10)
    assert client.get(route(record)+'/visual-bundle').status_code==413
    monkeypatch.undo();(files.root/record['data']['files'][0]['sha256']).unlink()
    assert client.get(route(record)+'/visual-bundle').status_code==409
