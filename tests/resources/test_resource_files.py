"""Actual resource bytes stay bound to declared immutable metadata versions."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os

from fastapi import FastAPI
import pytest

from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resource_files.api import mount_resource_files_api
from local_platform.resource_files.service import ResourceFileService, FILE_BYTES
from tests.control_plane.authenticated import authenticated_client


XML = b'<mujoco model="cube"><worldbody><geom type="box" size=".1 .1 .1"/></worldbody></mujoco>'


def declaration(path, data):
    return {'path': path, 'size_bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def asset(files=None, format='mjcf'):
    files = files if files is not None else {'scene.xml': XML}
    return {'kind': 'asset', 'name': 'Saved model', 'data': {'asset_type': 'object', 'format': format,
            'entrypoint': next(iter(files), None), 'files': [declaration(path, data) for path, data in files.items()]}}


def base(record):
    return f"/api/resource-files/{record['resource_id']}/versions/{record['version_id']}"


@pytest.fixture
def api(tmp_path):
    resources = ResourceService(tmp_path)
    files = ResourceFileService(resources, tmp_path, blob_root=tmp_path / 'mounted-volume')
    app = FastAPI()
    mount_resource_api(app, resources)
    mount_resource_files_api(app, files)
    with authenticated_client(app) as client:
        yield client, resources, files
    resources.close()


def create(client, spec=None):
    response = client.post('/api/resources', json=spec or asset())
    assert response.status_code == 201, response.text
    return response.json()


def put(client, record, data=XML, path='scene.xml'):
    return client.put(base(record) + '/content', params={'path': path}, content=data,
                      headers={'Content-Type': 'application/octet-stream'})


def test_upload_readback_check_and_restart(api, tmp_path):
    client, resources, files = api
    record = create(client)
    assert client.get(base(record)).json()['files'][0]['status'] == 'missing'
    assert client.post(base(record) + '/checks').json()['integrity'] == 'failed'
    assert put(client, record).status_code == 200
    response = client.get(base(record) + '/content', params={'path': 'scene.xml'})
    assert response.content == XML
    assert response.headers['x-content-type-options'] == 'nosniff'
    assert response.headers['content-disposition'].startswith('attachment;')
    assert response.headers['etag'] == '"' + hashlib.sha256(XML).hexdigest() + '"'
    assert client.get(base(record)).json()['complete'] is True
    report = client.post(base(record) + '/checks').json()
    assert report['status'] == 'passed' and report['native_execution'] is False
    assert report['resource']['content_sha256'] == record['content_sha256']
    assert len(report['checker_sha256']) == 64
    assert client.get('/api/resources/' + record['resource_id']).json() == record
    other = ResourceService(tmp_path)
    try:
        restarted = ResourceFileService(other, tmp_path, blob_root=files.root)
        assert restarted.checks(record['resource_id'], record['version_id'])['items'][0] == report
        assert restarted.status(record['resource_id'], record['version_id'])['complete'] is True
    finally:
        other.close()


def test_bad_upload_never_publishes_and_staging_is_cleaned(api):
    client, _, files = api
    record = create(client)
    assert put(client, record, b'x' * len(XML)).status_code == 422
    assert put(client, record, b'short').status_code == 422
    assert put(client, record, XML + b'extra').status_code == 422
    assert list(files.root.iterdir()) == []
    assert client.get(base(record) + '/content', params={'path': 'scene.xml'}).status_code == 409


def test_chunked_oversize_and_incomplete_stream(api):
    client, _, files = api
    record = create(client)
    response = client.put(base(record) + '/content', params={'path': 'scene.xml'}, content=iter([XML, b'extra']))
    assert response.status_code == 413
    response = client.put(base(record) + '/content', params={'path': 'scene.xml'}, content=iter([b'short']))
    assert response.status_code == 422
    assert list(files.root.iterdir()) == []


def test_version_binding_and_duplicate_content(api):
    client, _, files = api
    first = create(client)
    assert put(client, first).status_code == 200
    second = create(client)
    assert client.get(base(second)).json()['complete'] is True
    assert put(client, second).status_code == 200
    assert len(list(files.root.iterdir())) == 1
    changed = b'<mujoco/>'
    newer = client.post('/api/resources/' + first['resource_id'] + '/versions', json={
        'expected_version_id': first['version_id'], 'content': asset({'scene.xml': changed})}).json()
    assert put(client, newer).status_code == 422
    assert client.get(base(first) + '/content', params={'path': 'scene.xml'}).content == XML
    assert put(client, newer, changed).status_code == 200
    assert len(list(files.root.iterdir())) == 2


@pytest.mark.parametrize('path', ['../scene.xml', '/scene.xml', 'scene.xml/../x', 'other.xml'])
def test_unknown_or_traversal_path_is_not_a_storage_path(api, path):
    client, _, _ = api
    record = create(client)
    assert put(client, record, path=path).status_code == 404
    assert client.get(base(record) + '/content', params={'path': path}).status_code == 404


def test_corrupt_blob_is_visible_never_served_or_overwritten(api):
    client, _, files = api
    record = create(client)
    assert put(client, record).status_code == 200
    blob = files.root / hashlib.sha256(XML).hexdigest()
    blob.write_bytes(b'x' * len(XML))
    assert client.get(base(record)).json()['files'][0]['status'] == 'corrupt'
    assert client.get(base(record) + '/content', params={'path': 'scene.xml'}).status_code == 409
    assert client.post(base(record) + '/checks').json()['integrity'] == 'failed'
    assert put(client, record).status_code == 409
    assert blob.read_bytes() == b'x' * len(XML)


@pytest.mark.parametrize('special', ['symlink', 'fifo', 'directory'])
def test_nonregular_blob_refused(api, tmp_path, special):
    client, _, files = api
    record = create(client)
    blob = files.root / hashlib.sha256(XML).hexdigest()
    if special == 'symlink':
        outside = tmp_path / 'outside'; outside.write_bytes(XML); blob.symlink_to(outside)
    elif special == 'fifo':
        os.mkfifo(blob)
    else:
        blob.mkdir()
    assert client.get(base(record)).json()['files'][0]['status'] == 'corrupt'
    assert put(client, record).status_code == 409


def test_partial_upload_cannot_pass_dependency_check(api):
    client, _, _ = api
    xml = b'<mujoco><asset><mesh name="m" file="mesh.stl"/></asset></mujoco>'
    record = create(client, asset({'models/scene.xml': xml, 'models/mesh.stl': b'mesh'}))
    assert put(client, record, xml, 'models/scene.xml').status_code == 200
    assert client.post(base(record) + '/checks').json()['status'] == 'failed'
    assert put(client, record, b'mesh', 'models/mesh.stl').status_code == 200
    report = client.post(base(record) + '/checks').json()
    assert report['status'] == 'passed'  # Only declaration and dependency checks, no STL parser/engine.
    assert report['native_execution'] is False
    assert report['inspection']['dependencies'][0]['to'] == 'models/mesh.stl'


def test_dependency_missing_or_malformed_document_is_report_not_500(api):
    client, _, _ = api
    for data in (b'<mujoco><asset><mesh file="absent.stl"/></asset></mujoco>', b'<mujoco>'):
        record = create(client, asset({'scene.xml': data}))
        assert put(client, record, data).status_code == 200
        response = client.post(base(record) + '/checks')
        assert response.status_code == 201 and response.json()['status'] == 'failed'
        assert response.json()['integrity'] == 'passed'


def test_empty_and_unsupported_files_and_oversized_declarations(api):
    client, _, _ = api
    empty = create(client, asset({}, 'primitive'))
    assert client.get(base(empty)).json()['complete'] is False
    assert client.post(base(empty) + '/checks').json()['status'] == 'failed'
    other = create(client, asset({'data.bin': b''}, 'other'))
    assert put(client, other, b'', 'data.bin').status_code == 200
    assert client.post(base(other) + '/checks').json()['status'] == 'unsupported'
    spec = asset(); spec['data']['files'][0]['size_bytes'] = FILE_BYTES + 1
    oversized = create(client, spec)
    assert put(client, oversized).status_code == 413
    assert client.get(base(oversized)).status_code == 413


def test_parallel_retries_deduplicate_without_staging_leak(api):
    client, _, files = api
    record = create(client)
    with ThreadPoolExecutor(max_workers=4) as pool:
        statuses = list(pool.map(lambda _: put(client, record).status_code, range(8)))
    assert statuses == [200] * 8
    assert len(list(files.root.iterdir())) == 1


def test_checks_bounded_and_delete_cascades_but_keeps_shared_blob(api):
    client, resources, files = api
    record = create(client)
    assert put(client, record).status_code == 200
    for _ in range(22):
        assert client.post(base(record) + '/checks').status_code == 201
    assert len(client.get(base(record) + '/checks').json()['items']) == 20
    assert client.delete('/api/resources/' + record['resource_id']).status_code == 200
    assert client.get(base(record)).status_code == 404
    assert resources.repository.db.execute('SELECT COUNT(*) FROM resource_file_checks').fetchone()[0] == 0
    assert len(list(files.root.iterdir())) == 1


def test_deleted_version_during_upload_cannot_publish(api):
    client, resources, files = api
    record = create(client)
    file, temporary = files.begin_upload(record['resource_id'], record['version_id'], 'scene.xml')
    try:
        temporary.write(XML)
        resources.delete(record['resource_id'])
        with pytest.raises(Exception) as exc:
            files.finish_upload(record['resource_id'], record['version_id'], file, temporary, len(XML), hashlib.sha256(XML).hexdigest())
        assert exc.value.status_code == 404
    finally:
        temporary.close()
    assert list(files.root.iterdir()) == []


def test_server_mounts_configurable_storage(tmp_path, monkeypatch):
    monkeypatch.setenv('SIM_PLATFORM_RESOURCE_BLOBS', str(tmp_path / 'mounted'))
    # The module-level app must use the same metadata owner as the explicit app.
    monkeypatch.setenv('SIM_PLATFORM_DATA', str(tmp_path / 'server'))
    from local_platform.app.factory import create_app
    app = create_app(tmp_path / 'server')
    try:
        assert app.state.resource_files.root == tmp_path / 'mounted'
        client = authenticated_client(app)
        try:
            response = client.get('/api/resource-files/absent/versions/absent')
            assert response.status_code == 404 and response.json()['detail'] == '资源或版本不存在'
        finally:
            client.close()
    finally:
        app.state.resources.close()
        app.state.data_assets.close()
        app.state.manager.close()


def test_checker_disk_drift_rejected_without_false_new_identity(api, monkeypatch):
    client, _, _ = api
    from local_platform.resource_files import service
    record = create(client)
    assert put(client, record).status_code == 200
    initial = client.post(base(record) + '/checks').json()
    monkeypatch.setattr(service, 'checker_identity', lambda: '0' * 64)
    response = client.post(base(record) + '/checks')
    assert response.status_code == 409 and '重启' in response.json()['detail']
    assert client.get(base(record) + '/checks').json()['items'] == [initial]


def test_stat_failure_closes_unmanaged_descriptor(api, monkeypatch):
    client, _, files = api
    record = create(client)
    assert put(client, record).status_code == 200
    declaration = record['data']['files'][0]
    opened = []
    original_open = os.open
    def tracking_open(*args, **kwargs):
        fd = original_open(*args, **kwargs)
        opened.append(fd)
        return fd
    with monkeypatch.context() as patch:
        patch.setattr(os, 'open', tracking_open)
        patch.setattr(os, 'fstat', lambda fd: (_ for _ in ()).throw(OSError('volume stat failure')))
        with pytest.raises(Exception) as exc:
            with files.open_verified(declaration):
                pass
        assert exc.value.status_code == 409
    assert len(opened) == 2  # Storage lease and verified content descriptor.
    for descriptor in opened:
        with pytest.raises(OSError):
            os.fstat(descriptor)
