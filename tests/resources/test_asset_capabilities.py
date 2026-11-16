"""Read-only asset summaries preserve historical evidence without granting execution."""
from copy import deepcopy
import hashlib
import json
import subprocess

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.asset_capabilities.api import mount_asset_capabilities_api
from local_platform.asset_capabilities import service as capability_module
from local_platform.asset_capabilities.service import AssetCapabilityService
from local_platform.asset_inspection.service import AssetInspectionService, encoded
from local_platform.resource_files.api import mount_resource_files_api
from local_platform.resource_files.service import ResourceFileService
from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resources.service import reference

XML = b'<mujoco><worldbody><geom type="sphere" size=".1"/></worldbody></mujoco>'


@pytest.fixture
def api(tmp_path, execution_capacity):
    resources = ResourceService(tmp_path)
    files = ResourceFileService(resources, tmp_path)
    inspections = AssetInspectionService(files, tmp_path, capacity=execution_capacity)
    summaries = AssetCapabilityService(files, inspections)
    app = FastAPI()
    mount_resource_api(app, resources)
    mount_resource_files_api(app, files)
    mount_asset_capabilities_api(app, summaries)
    with TestClient(app) as client:
        yield client, resources, files, inspections, summaries
    resources.close()


def create(api, *, asset_type='object', format='mjcf', name='Asset', uploaded=True, source=None):
    client = api[0]
    body = {'kind': 'asset', 'name': name, 'tags': ['fixture'], 'data': {
        'asset_type': asset_type, 'format': format, 'entrypoint': 'model.xml',
        'files': [{'path': 'model.xml', 'size_bytes': len(XML), 'sha256': hashlib.sha256(XML).hexdigest()}]}}
    if source:
        body['source'] = source
    result = client.post('/api/resources', json=body)
    assert result.status_code == 201, result.text
    record = result.json()
    if uploaded:
        response = client.put(f"/api/resource-files/{record['resource_id']}/versions/{record['version_id']}/content",
                              params={'path': 'model.xml'}, content=XML)
        assert response.status_code == 200, response.text
    return record


def adapted(api, asset, *, engine='mujoco', engine_version='3.16.0', method='converted', glb=False):
    data = {'asset': reference(asset), 'engine': engine, 'engine_version': engine_version,
            'method': method, 'limitations': ['Explicit conversion limitation']}
    if glb:
        data.update(files=[{'path': 'asset.glb', 'size_bytes': 16, 'sha256': 'e' * 64}], entrypoint='asset.glb')
    response = api[0].post('/api/resources', json={'kind': 'adaptation', 'name': 'Adapter', 'data': data})
    assert response.status_code == 201, response.text
    return response.json()


def fetch(api, record):
    response = api[0].get(f"/api/asset-capabilities/{record['resource_id']}/versions/{record['version_id']}")
    assert response.status_code == 200, response.text
    return response.json()


def save_native(api, record, *, identifier='ain-1', date='2026-01-01', status='completed',
                identity=None, load='passed', physics='passed', geometry=True, inspection_type='asset'):
    if identity is None:
        body = {'schema_version': 'asset-native-runtime.v1',
                'sources': {name: hashlib.sha256((capability_module.ROOT / name).read_bytes()).hexdigest()
                            for name in capability_module.native_sources()},
                'versions': {'python': '3.10.12', 'python_implementation': 'CPython', 'mujoco': '3.16.0', 'numpy': '2.2.6'}}
        identity = {**body, 'sha256': hashlib.sha256(encoded(body)).hexdigest()}
    geom = encoded({'schema_version': 'mujoco-geometry.v1', 'geoms': [], 'meshes': []})
    report = {'id': identifier, 'created_at': date, 'resource': reference(record),
              'inspection_type': inspection_type, 'status': status,
              'engine_load': {'status': load}, 'physics': {'status': physics},
              'model': {'engine': 'mujoco', 'engine_version': '3.16.0'}, 'runtime_identity': identity,
              'limitations': ['Short step is not a controller test']}
    if geometry:
        report['geometry'] = {'sha256': hashlib.sha256(geom).hexdigest(), 'byte_count': len(geom)}
    repo = api[1].repository
    with repo.transaction():
        repo.db.execute('INSERT INTO asset_inspections VALUES(?,?,?,?)',
                        (identifier, record['version_id'], date, json.dumps(report)))
        if geometry:
            repo.db.execute('INSERT INTO asset_inspection_geometry VALUES(?,?,?)',
                            (identifier, report['geometry']['sha256'], geom))
    return report


def test_unchecked_asset_does_not_infer_engine_from_format_or_files(api):
    record = create(api)
    item = fetch(api, record)
    assert item['resource'] == reference(record)
    assert item['engine'] is None and item['engine_version'] is None
    assert all(stage['status'] == 'not_checked' for stage in item['stages'].values())
    assert item['dependencies']['files'] == {'declared': 1, 'examined': 1, 'present_unverified': 1,
        'missing': 0, 'unsafe': 0, 'truncated': False, 'integrity': 'not_checked'}
    assert item['dependencies']['runtime']['status'] == 'unknown'
    assert item['dependencies']['interpreter']['status'] == 'present_unverified'
    assert item['preview'] is None and item['preview_reason']


def test_static_history_read_does_not_check_bytes_run_or_write(api, monkeypatch):
    client, resources, files, inspections, _ = api
    record = create(api)
    report = files.check(record['resource_id'], record['version_id'])
    assert report['status'] == 'passed'
    native = save_native(api, record)
    before = list(resources.repository.db.iterdump())
    def forbidden(*args, **kwargs):
        raise AssertionError('read-only summary performed an execution/check')
    for obj, method in [(files, 'check'), (files, 'status'), (files, 'open_verified'),
                        (inspections, 'inspect'), (subprocess, 'run')]:
        monkeypatch.setattr(obj, method, forbidden)
    response = client.post('/api/asset-capabilities/summaries', json={'references': [reference(record)]})
    assert response.status_code == 200, response.text
    item = response.json()['items'][0]
    assert item['stages']['static']['status'] == 'passed'
    assert item['stages']['static']['validity'] == 'historical'
    assert item['stages']['engine_load']['validity'] == 'historical'
    assert item['stages']['short_step']['status'] == 'passed'
    assert item['stages']['task']['status'] == 'not_checked'
    assert item['preview']['sha256'] == native['geometry']['sha256']
    assert 'model' not in item and 'runtime_identity' not in item
    assert list(resources.repository.db.iterdump()) == before


@pytest.mark.parametrize('change', ['missing', 'size', 'symlink', 'same_size_content'])
def test_file_observations_are_not_content_integrity(api, change):
    record = create(api)
    api[2].check(record['resource_id'], record['version_id'])
    path = api[2].root / record['data']['files'][0]['sha256']
    if change == 'missing':
        path.unlink()
    elif change == 'size':
        path.write_bytes(b'x')
    elif change == 'symlink':
        path.unlink(); path.symlink_to('/dev/null')
    else:
        path.write_bytes(b'x' * len(XML))
    item = fetch(api, record)
    assert item['stages']['static']['status'] == 'passed'
    assert item['dependencies']['files']['integrity'] == 'not_checked'
    assert item['stages']['static']['validity'] == ('historical' if change == 'same_size_content' else 'stale')
    if change == 'same_size_content':
        assert item['dependencies']['files']['present_unverified'] == 1


def test_checker_change_preserves_result_but_marks_stale(api, monkeypatch):
    record = create(api)
    api[2].check(record['resource_id'], record['version_id'])
    monkeypatch.setattr(capability_module.file_service, 'checker_identity', lambda: '0' * 64)
    item = fetch(api, record)
    assert item['stages']['static']['validity'] == 'stale'
    assert '检查器' in item['stages']['static']['reason']
    assert item['stages']['static']['status'] == 'passed'


@pytest.mark.parametrize('change', ['source', 'digest', 'legacy'])
def test_native_identity_never_confers_current_execution(api, change):
    record = create(api)
    report = save_native(api, record)
    identity = report['runtime_identity']
    if change == 'source':
        identity['sources'][capability_module.native_sources()[0]] = '0' * 64
        identity['sha256'] = hashlib.sha256(encoded({key: value for key, value in identity.items() if key != 'sha256'})).hexdigest()
    elif change == 'digest':
        identity['sha256'] = '0' * 64
    else:
        identity = {'sha256': 'f' * 64}
    save_native(api, record, identifier='ain-2', date='2026-01-02', identity=identity)
    item = fetch(api, record)
    assert item['stages']['engine_load']['status'] == 'passed'
    assert item['stages']['engine_load']['validity'] == ('historical' if change == 'legacy' else 'stale')
    assert item['dependencies']['runtime']['status'] == 'unknown'
    assert item['preview']['historical'] is True


def test_newer_interrupted_check_does_not_erase_usable_historical_preview(api):
    record = create(api)
    old = save_native(api, record)
    save_native(api, record, identifier='ain-2', date='2026-01-02', status='interrupted', geometry=False)
    item = fetch(api, record)
    assert item['stages']['engine_load']['status'] == 'unknown'
    assert item['stages']['engine_load']['validity'] == 'unknown'
    assert item['preview']['report_id'] == old['id']


def test_native_load_failure_does_not_promote_short_step_or_preview(api):
    record = create(api)
    save_native(api, record, load='failed', physics='not_checked')
    item = fetch(api, record)
    assert item['stages']['engine_load']['status'] == 'failed'
    assert item['stages']['short_step']['status'] == 'not_checked'
    assert item['preview'] is None


def test_preview_requires_geometry_metadata_match_and_asset_scope(api):
    record = create(api)
    report = save_native(api, record)
    with api[1].repository.transaction():
        api[1].repository.db.execute('UPDATE asset_inspection_geometry SET sha256=?', ('0' * 64,))
    save_native(api, record, identifier='scene-report', date='2026-01-02', inspection_type='scene')
    item = fetch(api, record)
    assert item['preview'] is None
    assert item['stages']['engine_load']['evidence']['id'] == report['id']


def test_glb_preview_is_only_visual_even_for_declared_isaac_adaptation(api):
    asset = create(api, format='glb', uploaded=False)
    item = fetch(api, asset)
    assert item['preview']['kind'] == 'glb' and item['engine'] is None
    adapter = adapted(api, asset, engine='isaacsim', engine_version='5.1', glb=True)
    item = fetch(api, adapter)
    assert item['engine'] == 'isaacsim' and item['method'] == 'converted'
    assert item['preview']['kind'] == 'glb'
    assert all(stage['status'] == 'not_checked' for stage in item['stages'].values())
    assert item['dependencies']['files']['missing'] == 1


def test_adaptation_binding_is_to_exact_source_version_and_bounded(api, monkeypatch):
    first = create(api, asset_type='robot')
    api[2].check(first['resource_id'], first['version_id'])
    save_native(api, first)
    initial_adapter = adapted(api, first)
    body = {key: deepcopy(first[key]) for key in ('kind', 'name', 'description', 'tags', 'source', 'data', 'derived_from')}
    body['name'] = 'Revised robot'
    result = api[0].post(f"/api/resources/{first['resource_id']}/versions", json={
        'expected_version_id': first['version_id'], 'content': body})
    assert result.status_code == 201, result.text
    second = result.json()
    second_adapter = adapted(api, second)
    assert fetch(api, first)['adaptations']['items'][0]['resource'] == reference(initial_adapter)
    newer_summary = fetch(api, second)
    assert newer_summary['adaptations']['items'][0]['resource'] == reference(second_adapter)
    assert newer_summary['stages']['static']['status'] == 'not_checked'
    assert newer_summary['stages']['engine_load']['status'] == 'not_checked'
    assert newer_summary['preview'] is None
    assert fetch(api, initial_adapter)['asset_type'] == 'robot'
    assert fetch(api, initial_adapter)['source_asset'] == reference(first)
    adapted(api, first)
    monkeypatch.setattr(capability_module, 'MAX_ADAPTATIONS', 1)
    result = fetch(api, first)['adaptations']
    assert result['total'] == 2 and result['truncated'] is True and len(result['items']) == 1


def test_file_observation_budget_is_shared_and_explicit(api, monkeypatch):
    first, second = create(api), create(api)
    monkeypatch.setattr(capability_module, 'MAX_FILE_OBSERVATIONS', 1)
    response = api[0].post('/api/asset-capabilities/summaries', json={'references': [reference(first), reference(second)]})
    one, two = response.json()['items']
    assert one['dependencies']['files']['examined'] == 1
    assert two['dependencies']['files']['examined'] == 0 and two['dependencies']['files']['truncated'] is True


def test_missing_interpreter_not_dependency_ready(api, tmp_path):
    record = create(api)
    api[3].python = str(tmp_path / 'missing-interpreter')
    item = fetch(api, record)
    assert item['dependencies']['interpreter']['status'] == 'missing'
    assert item['dependencies']['runtime']['status'] == 'unknown'


def test_limitations_are_bounded_with_explicit_omission():
    values = capability_module._limitations({'limitations': ['x' * 1000, *[str(i) for i in range(30)]]}, None)
    assert len(values) == 20 and max(map(len, values)) <= 500
    assert '截断' in values[1] and '未在摘要展开' in values[-1]


def test_batch_bounds_exact_references_and_unsupported_kind(api):
    record = create(api)
    ref = reference(record)
    for refs in ([], [ref] * 21, [ref, ref]):
        assert api[0].post('/api/asset-capabilities/summaries', json={'references': refs}).status_code == 422
    stale = {**ref, 'content_sha256': 'f' * 64}
    assert api[0].post('/api/asset-capabilities/summaries', json={'references': [stale]}).status_code == 409
    wrong = {**ref, 'kind': 'scene'}
    assert api[0].post('/api/asset-capabilities/summaries', json={'references': [wrong]}).status_code == 409
    missing = {**ref, 'version_id': 'ver-missing'}
    assert api[0].post('/api/asset-capabilities/summaries', json={'references': [missing]}).status_code == 404
    scene = api[0].post('/api/resources', json={'kind': 'scene', 'name': 'Scene', 'data': {'objects': [
        {'node_id': 'cube', 'asset': ref}]}}).json()
    assert api[0].post('/api/asset-capabilities/summaries', json={'references': [reference(scene)]}).status_code == 422


def test_asset_subtype_filter_latest_versions_search_and_pagination(api):
    first = create(api, asset_type='robot', name='Robot one')
    create(api, asset_type='robot', name='Robot two')
    create(api, asset_type='object', name='Object')
    adapted(api, first)
    response = api[0].get('/api/resources', params={'asset_type': 'robot', 'page_size': 1, 'page': 2, 'query': 'Robot', 'tag': 'fixture'})
    result = response.json()
    assert result['total'] == 2 and len(result['items']) == 1 and result['total_pages'] == 2
    assert result['items'][0]['kind'] == 'asset'
    assert api[0].get('/api/resources', params={'kind': 'adaptation', 'asset_type': 'robot'}).status_code == 422
    assert api[0].get('/api/resources', params={'asset_type': 'unknown'}).status_code == 422
    body = {key: deepcopy(first[key]) for key in ('kind', 'name', 'description', 'tags', 'source', 'data', 'derived_from')}
    body['data']['asset_type'] = 'gripper'
    changed = api[0].post(f"/api/resources/{first['resource_id']}/versions", json={
        'expected_version_id': first['version_id'], 'content': body})
    assert changed.status_code == 201, changed.text
    assert api[0].get('/api/resources', params={'asset_type': 'robot'}).json()['total'] == 1
    assert api[0].get('/api/resources', params={'asset_type': 'gripper'}).json()['total'] == 1
    assert fetch(api, first)['asset_type'] == 'robot'
