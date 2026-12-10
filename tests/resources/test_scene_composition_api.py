"""Composition consumes immutable files and shares, but isolates, native lifecycle."""

import hashlib

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resources.service import reference
from local_platform.resource_files.service import ResourceFileService
from local_platform.resource_files.api import mount_resource_files_api
from local_platform.asset_inspection.service import AssetInspectionService, encoded
from local_platform.asset_inspection.api import mount_asset_inspection_api
from local_platform.scene_composition.service import SceneCompositionService
from local_platform.scene_composition.api import mount_scene_composition_api
from tests.resources.test_asset_inspection_api import create, fake_result


@pytest.fixture
def api(tmp_path, execution_capacity):
    resources=ResourceService(tmp_path);files=ResourceFileService(resources,tmp_path)
    assets=AssetInspectionService(files,tmp_path, capacity=execution_capacity);scenes=SceneCompositionService(files,tmp_path, capacity=execution_capacity)
    app=FastAPI();mount_resource_api(app,resources);mount_resource_files_api(app,files)
    mount_asset_inspection_api(app,assets);mount_scene_composition_api(app,scenes)
    with TestClient(app) as client:yield client,resources,files,assets,scenes
    resources.close()


def scene(client, assets=None, **overrides):
    if assets is None:assets=[create(client)]
    data={'objects':[{'node_id':f'object{i}','asset':reference(asset),'position':[float(i),0.,0.]} for i,asset in enumerate(assets)],
          'physics':{'engine':'mujoco','gravity_m_s2':[0.,0.,-9.81],'timestep_seconds':.002},**overrides}
    response=client.post('/api/resources',json={'kind':'scene','name':'Composed scene','data':data})
    assert response.status_code==201,response.text
    return response.json()


def route(record):return f"/api/scene-compositions/{record['resource_id']}/versions/{record['version_id']}"


def success():
    value=fake_result();value['schema_version']='scene-native-composition.v1';return value


def test_real_composition_persists_geometry_snapshot_and_scope(api,tmp_path):
    client,resources,files,assets,service=api
    first=create(client);second=create(client,name='second.xml')
    record=scene(client,[first,second],cameras=[{'name':'main','position':[3.,-3.,3.],'target':[0.,0.,1.],'fov_deg':55.}],
        lights=[{'name':'key','position':[2.,-2.,4.],'color':[1.,.5,.2],'intensity':.8}])
    response=client.post(route(record),json={'steps':7,'seed':5});assert response.status_code==201,response.text
    report=response.json();assert report['status']=='completed',report
    assert report['engine_load']['status']=='passed' and report['physics']['completed_steps']==7
    assert report['physics']['finite'] and report['task_execution']=='not_checked'
    assert report['resource']==reference(record) and report['inspection_type']=='scene'
    refs = {'references': [reference(record)]}
    summary = client.post('/api/scene-compositions/summaries', json=refs).json()['items'][0]
    assert summary['resource'] == reference(record) and summary['physics'] == 'passed'
    assert summary['preview']['url'] == report['geometry']['url']
    raw = client.get(summary['preview']['url']).content
    assert hashlib.sha256(raw).hexdigest() == summary['preview']['sha256'] == report['geometry']['sha256']
    refs['references'][0]['content_sha256'] = '0' * 64
    assert client.post('/api/scene-compositions/summaries', json=refs).status_code == 409
    geometry=client.get(report['geometry']['url']).json()
    assert {geom['node_id'] for geom in geometry['geoms']}=={'object0','object1'}
    positions={g['node_id']:g['position'] for g in geometry['geoms']}
    assert positions['object0']==[0,0,1] and positions['object1']==[1,0,1]
    assert set(geometry['node_poses'])=={'object0','object1'}
    composition=report['model']['composition'];assert composition['compiled_initial_state']['sha256']
    assert report['staging_cleanup']['status']=='completed'
    assert not list(service.directory.glob('request-*'))
    restarted=SceneCompositionService(files,tmp_path, capacity=service.capacity)
    assert restarted.history(record['resource_id'],record['version_id'])['items']==[report]
    assert client.get('/api/asset-inspections/reports/'+report['id']+'/geometry').status_code==404
    assert resources.get(record['resource_id'],record['version_id'])==record
    assert client.get('/api/resources/'+record['resource_id']+'/references').json()['external_items']==[]


def test_same_asset_multi_nodes_stages_complete_package_once(api):
    client,_,_,_,service=api
    asset=create(client,extras={'notes.txt':b'needed existence probe input'})
    record=scene(client,[asset,asset]);seen=[]
    def runner(request,scratch):
        paths=[node['entrypoint'] for node in request['nodes']]
        assert paths[0]==paths[1]
        from pathlib import Path
        assert (Path(paths[0]).parent/'notes.txt').read_bytes()==b'needed existence probe input'
        assert len(list((scratch/'files').rglob('*.*')))==2
        seen.append(request);return success()
    service.runner=runner
    report=client.post(route(record),json={}).json()
    assert report['status']=='completed' and len(seen)==1
    assert len(report['static_check']['components'])==2


def test_missing_scene_input_never_reaches_worker(api):
    client,_,files,_,service=api;asset=create(client);record=scene(client,[asset])
    (files.root/asset['data']['files'][0]['sha256']).unlink()
    service.runner=lambda *_:pytest.fail('worker must not run')
    result=client.post(route(record),json={}).json()
    assert result['status']=='failed' and result['static_check']['status']=='failed'
    assert result['engine_load']['status']=='not_checked'
    assert result['static_check']['components'][0]['node_id']=='object0'


@pytest.mark.parametrize('properties',[{'units':'cm'},{'coordinate_frame':'right_handed_y_up'},{'format':'glb'}])
def test_unadapted_input_capability_rejected_before_worker(api,properties):
    client,_,_,_,service=api;asset=create(client,**properties);record=scene(client,[asset])
    service.runner=lambda *_:pytest.fail('worker must not run')
    response=client.post(route(record),json={})
    assert response.status_code==422
    assert response.json()['detail']['node_ids']==['object0']


def test_declared_adaptation_is_selected_and_version_checked_natively(api):
    client,_,_,_,_=api;asset=create(client,units='cm')
    payload={'kind':'adaptation','name':'Converted','data':{'asset':reference(asset),'engine':'mujoco','engine_version':'not-installed','entrypoint':'model.xml','files':asset['data']['files']}}
    response=client.post('/api/resources',json=payload);assert response.status_code==201,response.text
    adaptation=response.json();record=scene(client,[asset],objects=[{'node_id':'converted','asset':reference(asset),'adaptation':reference(adaptation)}])
    report=client.post(route(record),json={}).json()
    assert report['engine_load']['status']=='failed',report
    assert report['physics']['status']=='not_checked'


def test_scope_recovery_does_not_interrupt_other_running_worker(api,tmp_path):
    client,resources,files,assets,scenes=api;asset=create(client);record=scene(client,[asset])
    def insert(kind,resource,id):
        report={'id':id,'resource':reference(resource),'status':'running','created_at':'2026-11-01T00:00:00Z','inspection_type':kind}
        with resources.repository.transaction():
            resources.repository.db.execute('INSERT INTO asset_inspections VALUES(?,?,?,?)',(id,resource['version_id'],report['created_at'],encoded(report).decode()))
            resources.repository.pin('asset_inspection',id,resource['version_id'])
    insert('asset',asset,'ain-asset-running');insert('scene',record,'ain-scene-running')
    SceneCompositionService(files,tmp_path, capacity=scenes.capacity)
    assert assets.history(asset['resource_id'],asset['version_id'])['items'][0]['status']=='running'
    assert scenes.history(record['resource_id'],record['version_id'])['items'][0]['status']=='interrupted'


def test_inspection_pins_scene_and_all_inputs_then_releases_on_failure(api):
    client,resources,_,_,service=api;asset=create(client);record=scene(client,[asset])
    def fail(request,scratch):
        assert client.delete('/api/resources/'+record['resource_id']).status_code==409
        assert client.delete('/api/resources/'+asset['resource_id']).status_code==409
        raise HTTPException(409, {'message': '节点输入已变化', 'node_ids': ['object0']})
    service.runner=fail;report=client.post(route(record),json={}).json()
    assert report['status']=='failed' and report['staging_cleanup']['status']=='completed'
    assert report['error']=='节点输入已变化' and report['node_ids']==['object0']
    assert client.delete('/api/resources/'+record['resource_id']).status_code==200
    assert client.delete('/api/resources/'+asset['resource_id']).status_code==200


@pytest.mark.parametrize('payload',[{'seed':True},{'seed':-1},{'seed':2**63},{'steps':101},{'unused':1}])
def test_strict_request_contract(api,payload):
    client,*_=api;record=scene(client)
    assert client.post(route(record),json=payload).status_code==422


def test_capabilities_limits_and_unsupported_physics_are_explicit(api):
    client,_,_,_,service=api
    capabilities=client.get('/api/scene-compositions/capabilities').json()
    assert capabilities['limits']['nodes']==64 and not capabilities['task_qualification']
    record=scene(client,physics={'engine':'mujoco','imaginary_field':42})
    report=client.post(route(record),json={}).json()
    assert report['engine_load']['status']=='failed' and report['physics']['status']=='not_checked'


def test_oversize_and_identity_changes_rejected(api,monkeypatch):
    client,_,_,_,service=api;asset=create(client);record=scene(client,[asset])
    monkeypatch.setattr('local_platform.scene_composition.service.MAX_BYTES',1)
    assert client.post(route(record),json={}).status_code==413
    monkeypatch.setattr('local_platform.scene_composition.service.MAX_BYTES',1024**3)
    monkeypatch.setattr(service,'_checker_identity',lambda:'changed')
    report=client.post(route(record),json={}).json()
    assert report['status']=='failed' and '重启' in report['error']
