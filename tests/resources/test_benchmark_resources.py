"""Official browsing is isolated from editable resources and native admission."""
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.benchmark_resources.api import mount_benchmark_resources_api
from local_platform.benchmark_resources.catalog import BENCHMARKS, ROOT
from local_platform.benchmark_resources.files import visual_bundle, read_file
from local_platform.benchmark_resources.service import BenchmarkResources


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


@pytest.fixture
def browser(tmp_path, monkeypatch):
    monkeypatch.delenv('MS_ASSET_DIR', raising=False)
    for benchmark in BENCHMARKS:
        for name in ('tasks.json', 'source.json'):
            source = ROOT / 'config/runtime-specs' / benchmark / name
            if source.exists():
                write(tmp_path / source.relative_to(ROOT), source.read_bytes())
    source = tmp_path / '.runtimes/sources/libero-source/libero/libero'
    bddl = b'(define (problem demo) (:objects target - cup) (:fixtures table - table))'
    tasks = {'source': {'repository': 'https://example.com/official', 'revision': 'pinned'}, 'tasks': [
        {'id': 'do-not-infer-bottle', 'name': 'Move a cup', 'suite': 'suite', 'bddl_file': 'tasks/cup.bddl',
         'bddl_sha256': hashlib.sha256(bddl).hexdigest(), 'max_episode_steps': 50}]}
    write(tmp_path / 'config/runtime-specs/libero/tasks.json', json.dumps(tasks))
    write(source / 'tasks/cup.bddl', bddl)
    write(source / 'assets/cup/model.xml', '<mujoco><asset><mesh file="../shared/cup.obj" name="cup"/></asset><worldbody><geom type="mesh" mesh="cup"/></worldbody></mujoco>')
    write(source / 'assets/shared/cup.obj', 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n')
    write(source / 'assets/bottle/model.xml', '<mujoco><worldbody><geom type="sphere" size=".1"/></worldbody></mujoco>')
    calls = []
    manager = SimpleNamespace(config=lambda: {}, directory=tmp_path / 'data',
        store=SimpleNamespace(benchmark_previews=lambda *args: []),
        submit=lambda spec, key, **origin: calls.append((spec, key)) or {'id': 'admitted-run', 'status': 'queued'})
    service = BenchmarkResources(manager, project=tmp_path)
    app = FastAPI()
    mount_benchmark_resources_api(app, service)
    with TestClient(app) as client:
        yield client, service, tmp_path, source, calls


def test_all_six_catalogs_and_missing_installations_still_show_tasks(browser):
    client, service, _, _, _ = browser
    summary = client.get('/api/benchmark-resources').json()
    assert [item['id'] for item in summary['items']] == list(BENCHMARKS)
    for item in summary['items']:
        response = client.get('/api/benchmark-resources/' + item['id'])
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['total'] == item['task_count']
        assert all(row['read_only'] for row in result['items'])
        assert result['manifest_sha256'] == item['manifest_sha256']
    assert not (service.manager.directory / 'resources.sqlite3').exists()
    assert client.get('/api/benchmark-resources/unknown').status_code == 404


def test_task_detail_uses_the_deployed_camera_preview_profile(browser):
    _, service, _, _, _ = browser
    task = service.catalog('libero')['tasks'][0]

    def missing(handler, *, route):
        assert (handler, route) == ('service.evaluation', 'generic_run')
        raise ValueError('profile unavailable')

    service.manager.cluster_execution = SimpleNamespace(profile_for=missing)
    assert not service.detail('libero', 'task', task['id'])['preview_supported']
    service.manager.cluster_execution.profile_for = lambda handler, *, route: 'installed'
    assert service.detail('libero', 'task', task['id'])['preview_supported']


def test_dependencies_are_from_checked_declarations_and_reverse_linked(browser):
    client, service, _, source, _ = browser
    task = service.catalog('libero')['tasks'][0]
    result = client.get(f"/api/benchmark-resources/libero/task/{task['id']}").json()
    assert any(row['path'] == 'cup/model.xml' for row in result['related'])
    assert all('bottle' not in row['path'] for row in result['related'])
    cup = next(row for row in result['related'] if row['path'] == 'cup/model.xml')
    reverse = client.get(f"/api/benchmark-resources/libero/asset/{cup['id']}").json()
    assert reverse['related'][0]['id'] == task['id']
    assert client.get('/api/benchmark-resources/libero').json()['suite_check_supported'] is True
    assert result['links'][1] == {'rel': 'diagnose', 'label': '诊断试跑', 'href':
        f"#/resources/benchmarks?benchmark=libero&kind=task&id={task['id']}&action=diagnose"}
    matches = client.get('/api/benchmark-resources/libero', params={'native_id': 'do-not-infer-bottle'}).json()
    assert [row['id'] for row in matches['items']] == [task['id']]
    assert client.get('/api/benchmark-resources/libero', params={'native_id': 'do-not-infer'}).json()['total'] == 0
    write(source / 'tasks/cup.bddl', '(:objects target - bottle)')
    service.catalog('libero', refresh=True)
    result = service.detail('libero', 'task', task['id'])
    assert result['warnings'] and not result['related']


def test_visual_files_are_exact_dependencies_read_only_and_digest_bound(browser):
    client, service, _, source, _ = browser
    cup = next(row for row in service.catalog('libero')['assets'] if row['path'] == 'cup/model.xml')
    base = f"/api/benchmark-resources/libero/assets/{cup['id']}"
    result = client.get(base + '/bundle')
    assert result.status_code == 200, result.text
    bundle = result.json()
    assert {row['path'] for row in bundle['files']} == {'cup/model.xml', 'shared/cup.obj'}
    mesh = next(row for row in bundle['files'] if row['path'].endswith('.obj'))
    response = client.get(mesh['url'])
    assert hashlib.sha256(response.content).hexdigest() == mesh['sha256']
    assert client.get(base + '/file', params={'path': 'bottle/model.xml', 'sha256': mesh['sha256']}).status_code == 404
    assert client.get(base + '/file', params={'path': '../../settings.json', 'sha256': mesh['sha256']}).status_code == 404
    for method in ('post', 'put', 'patch'):
        assert getattr(client, method)(f"/api/benchmark-resources/libero/asset/{cup['id']}", json={}).status_code == 405
    assert client.delete(f"/api/benchmark-resources/libero/asset/{cup['id']}").status_code == 405
    write(source / 'assets/shared/cup.obj', 'v 4 5 6\n')
    assert client.get(mesh['url']).status_code == 409


def test_symlink_and_external_reference_do_not_expose_host_files(browser):
    _, service, project, source, _ = browser
    outside = project / 'private.obj'
    write(outside, 'private')
    (source / 'assets/shared/cup.obj').unlink()
    (source / 'assets/shared/cup.obj').symlink_to(outside)
    cup = next(row for row in service.catalog('libero')['assets'] if row['path'] == 'cup/model.xml')
    with pytest.raises(OSError):
        service.bundle('libero', cup['id'])
    write(source / 'assets/cup/model.xml', '<!DOCTYPE x [<!ENTITY y SYSTEM "file:///etc/passwd">]><mujoco/>')
    with pytest.raises(ValueError, match='外部实体'):
        service.bundle('libero', cup['id'])
    with pytest.raises(ValueError):
        read_file(source / 'assets', '../private.obj')


def test_explicit_refresh_updates_inventory_and_search_pages(browser):
    client, service, _, source, _ = browser
    before = service.listing('libero', 'asset')['total']
    write(source / 'assets/new/model.xml', '<mujoco><worldbody/></mujoco>')
    response = client.get('/api/benchmark-resources/libero', params={'kind': 'asset', 'refresh': 'true', 'query': 'new/', 'page_size': 1}).json()
    assert response['total'] == 1 and response['items'][0]['path'] == 'new/model.xml'
    assert service.listing('libero', 'asset')['total'] == before + 1
    assert client.get('/api/benchmark-resources/libero?page_size=10000').status_code == 422


def test_catalog_scan_does_not_hold_other_benchmarks(browser, monkeypatch):
    from local_platform.benchmark_resources import service as module

    _, resources, _, _, _ = browser
    warm = resources.catalog('libero')
    entered, release = Event(), Event()
    builds = []
    build = module.build_catalog

    def observed(benchmark, *args):
        builds.append(benchmark)
        if benchmark == 'robocasa':
            entered.set()
            assert release.wait(5)
        return build(benchmark, *args)

    monkeypatch.setattr(module, 'build_catalog', observed)
    with ThreadPoolExecutor(max_workers=3) as pool:
        cold = pool.submit(resources.catalog, 'robocasa')
        assert entered.wait(3)
        same = pool.submit(resources.catalog, 'robocasa')
        try:
            assert pool.submit(resources.catalog, 'libero').result(timeout=2) is warm
        finally:
            release.set()
        assert cold.result(timeout=3) is same.result(timeout=3)
    assert builds == ['robocasa']


def test_preview_uses_existing_admission_and_idempotency_not_a_new_worker(browser):
    client, service, _, _, calls = browser
    task = service.catalog('libero')['tasks'][0]
    path = f"/api/benchmark-resources/libero/tasks/{task['id']}/previews"
    assert client.get(path).json() == {'items': []}
    assert client.post(path, json={'seed': 42}).status_code == 422
    result = client.post(path, json={'seed': 7}, headers={'Idempotency-Key': 'preview-once'})
    assert result.status_code == 202, result.text
    spec, key = calls[0]
    assert (spec.benchmark_id, spec.task_id, spec.max_steps, spec.episodes, spec.capture_mode, spec.policy_id) == ('libero', task['native_id'], 1, 1, 'preview', 'zero')
    assert spec.seed == 7 and key == 'preview-once' and spec.max_wall_seconds == 120
    assert client.post(path, json={'seed': 7, 'path': '/etc/passwd'}, headers={'Idempotency-Key': 'bad'}).status_code == 422
    task = service.catalog('robodojo')['tasks'][0]
    with pytest.raises(HTTPException, match='RoboDojo'):
        service.start_preview('robodojo', task['id'], 0, 'key')


def test_preview_refresh_replay_and_cancel_use_the_original_run(browser, monkeypatch):
    from local_platform.runs.api import mount_runs_api
    from local_platform.runs.manager import Manager

    _, catalog_service, project, _, _ = browser
    task = catalog_service.catalog('libero')['tasks'][0]
    manager = Manager(project / 'preview-data')
    service = BenchmarkResources(manager, project=project)
    # Only the installed backend and its interpreter are supplied by the fixture.
    backend = {'id': 'mujoco', 'available': True, 'runtime_id': 'fixture', 'python': sys.executable,
               'python_version': sys.version.split()[0], 'versions': {}}
    monkeypatch.setattr(manager, 'inspect', lambda: ([{'id': 'libero', 'backends': [backend],
        'policies': [{'id': 'zero'}], 'tasks': [{'id': task['native_id']}]}], {}))
    monkeypatch.setattr('local_platform.runs.bindings.result_packages', lambda spec: ())
    app = FastAPI()
    mount_benchmark_resources_api(app, service)
    mount_runs_api(app, manager)
    url = f"/api/benchmark-resources/libero/tasks/{task['id']}/previews"
    key = {'Idempotency-Key': 'selected'}
    try:
        with TestClient(app) as client:
            saved = client.post(url, json={'seed': 7}, headers=key)
            assert saved.status_code == 202, saved.text
            run_id = saved.json()['id']
            other = client.post(url, json={'seed': 8}, headers={'Idempotency-Key': 'other'}).json()['id']
            spec = dict(benchmark_id='libero', task_id=task['native_id'], backend_id='mujoco', policy_id='zero',
                        episodes=1, max_steps=1, seed=7, capture_mode='preview', max_wall_seconds=120)
            ordinary = client.post('/api/runs', json=spec, headers={'Idempotency-Key': 'ordinary'})
            assert ordinary.status_code == 202, ordinary.text
            ordinary_id = ordinary.json()['id']
        with TestClient(app) as reloaded:
            assert reloaded.get('/api/runs/' + run_id).json()['id'] == run_id
            assert reloaded.post(url, json={'seed': 7}, headers=key).json()['id'] == run_id
            conflict = reloaded.post(url, json={'seed': 8}, headers=key)
            assert conflict.status_code == 409 and '幂等键' in conflict.json()['detail']
            assert reloaded.post(f'{url}/{ordinary_id}/cancel').status_code == 404
            assert reloaded.get(f'/api/runs/{ordinary_id}').json()['status'] == 'queued'
            assert reloaded.post(url, json={'seed': 7}, headers={'Idempotency-Key': 'ordinary'}).status_code == 409
            cancelled = reloaded.post(f'{url}/{run_id}/cancel')
            assert cancelled.status_code == 200 and cancelled.json()['status'] == 'cancelled'
            assert reloaded.get('/api/runs/' + other).json()['status'] == 'queued'
            assert {v['id'] for v in reloaded.get(url).json()['items']} == {run_id, other}
            assert reloaded.get('/api/runs').json()['total'] == 3
    finally:
        manager.store.db.close()
        manager.models.db.close()


def test_urdf_dependency_namespace_and_budget(tmp_path):
    write(tmp_path / 'robot/model.urdf', '<robot><link><visual><geometry><mesh filename="package://robot/part.obj"/></geometry></visual></link></robot>')
    write(tmp_path / 'robot/part.obj', 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n')
    asset = {'path': 'robot/model.urdf', 'format': 'urdf'}
    result = visual_bundle(tmp_path, asset, '/asset')
    assert len(result['files']) == 2
    write(tmp_path / 'robot/model.urdf', '<robot><mesh filename="https://example.com/a.obj"/></robot>')
    with pytest.raises(ValueError, match='相对路径'):
        visual_bundle(tmp_path, asset, '/asset')


def test_collada_mesh_uses_mesh_budget_and_tracks_image_dependencies(tmp_path):
    write(tmp_path / 'robot.urdf', '<robot><mesh filename="link.dae"/></robot>')
    dae = (b'<COLLADA xmlns="http://www.collada.org/2005/11/COLLADASchema">'
           b'<library_geometries><float_array>' + b'0 ' * (2 * 1024**2)
           + b'</float_array></library_geometries><library_images><image>'
           b'<init_from>paint.png</init_from></image></library_images></COLLADA>')
    write(tmp_path / 'link.dae', dae)
    write(tmp_path / 'paint.png', b'paint')
    asset = {'path': 'robot.urdf', 'format': 'urdf'}
    result = visual_bundle(tmp_path, asset, '/asset')
    rows = {row['path']: row for row in result['files']}
    assert set(rows) == {'robot.urdf', 'link.dae', 'paint.png'}
    assert rows['link.dae']['size_bytes'] == len(dae)
    assert rows['link.dae']['sha256'] == hashlib.sha256(dae).hexdigest()
    write(tmp_path / 'link.dae', '<!DOCTYPE COLLADA><COLLADA/>'.encode('utf-16'))
    with pytest.raises(ValueError):
        visual_bundle(tmp_path, asset, '/asset')


def test_catalog_identifies_the_xml_root_after_comments(tmp_path):
    from local_platform.benchmark_resources.catalog import AssetRoot, inventory

    write(tmp_path / 'long.xml', b'<!--' + b'x' * 70000 + b'--><mujoco/>')
    write(tmp_path / 'short.xml', '<mujoco><worldbody/></mujoco>')
    write(tmp_path / 'other.xml', '<!-- example <mujoco --><materials/>')
    write(tmp_path / 'wrong.xml', '<mujoco_export/>')
    write(tmp_path / 'utf16.xml', '<mujoco/>'.encode('utf-16'))
    write(tmp_path / 'doctype.xml', '<!DOCTYPE mujoco><mujoco/>')
    write(tmp_path / 'malformed.xml', '<!-- unfinished')
    (tmp_path / 'alias.xml').symlink_to(tmp_path / 'short.xml')
    entries, status, _ = inventory(AssetRoot('samples', 'fixtures', tmp_path))
    assert status == 'installed'
    assert entries == ['long.xml', 'short.xml', 'utf16.xml']


def test_wavefront_bundle_parses_only_dependency_directives(tmp_path, monkeypatch):
    from local_platform.benchmark_resources import files as visual

    asset = {'path': 'part.obj', 'format': 'obj'}
    (tmp_path / 'part.obj').write_bytes(
        b"# caf\xe9\no arm's bracket\r\n" + b'v 1 2 3\n' * 10_000
        + b'mtllib base.mtl "paint layer.mtl" # caf\xe9\nf 1 2 3\n')
    (tmp_path / 'base.mtl').write_bytes(b"newmtl arm's base\n")
    (tmp_path / 'paint layer.mtl').write_bytes(b'map_Kd -clamp on "paint sample.png"\n')
    (tmp_path / 'paint sample.png').write_bytes(b'preview')
    original = visual.shlex.split
    calls = []
    def split(line, **options):
        calls.append(line)
        return original(line, **options)
    monkeypatch.setattr(visual.shlex, 'split', split)

    result = visual_bundle(tmp_path, asset, '/asset')
    assert {row['path'] for row in result['files']} == {'part.obj', 'base.mtl', 'paint layer.mtl', 'paint sample.png'}
    assert len(calls) == 2
    (tmp_path / 'paint layer.mtl').write_bytes(b'map_Kd ../outside.png\n')
    with pytest.raises(ValueError):
        visual_bundle(tmp_path, asset, '/asset')


@pytest.mark.parametrize('directive', ['bump', 'NoRm', 'disp'])
def test_wavefront_preview_includes_maps_used_by_three_material_loader(tmp_path, directive):
    asset = {'path': 'part.obj', 'format': 'obj'}
    (tmp_path / 'part.obj').write_text('mtllib part.mtl\nv 0 0 0\n')
    (tmp_path / 'part.mtl').write_text(f'newmtl m\n{directive} -bm 0.5 normal.png\n')
    (tmp_path / 'normal.png').write_bytes(b'asset')
    result = visual_bundle(tmp_path, asset, '/asset')
    assert {item['path'] for item in result['files']} == {'part.obj', 'part.mtl', 'normal.png'}


def test_robocasa_relations_use_class_literals_and_inherited_categories(browser):
    _, service, project, _, _ = browser
    source = project / '.runtimes/sources/robocasa-source'
    write(source / 'robocasa/environments/kitchen/atomic/example.py', '''
class Base(Kitchen):
    def references(self):
        return dict(id=FixtureType.TOASTER_OVEN)
class AdjustToasterOvenTemperature(Base):
    def objects(self):
        return dict(obj_groups=['bread', 'plate'])
''')
    for path in ('fixtures/toaster_oven/a/model.xml', 'objects/bread/b/model.xml', 'objects/unrelated/c/model.xml'):
        write(source / 'robocasa/models/assets' / path, '<mujoco><worldbody/></mujoco>')
    catalog = service.catalog('robocasa')
    task = next(row for row in catalog['tasks'] if row['native_id'] == 'AdjustToasterOvenTemperature')
    detail = service.detail('robocasa', 'task', task['id'])
    assert {row['path'] for row in detail['related']} == {'toaster_oven/a/model.xml', 'bread/b/model.xml'}
    assert detail['evidence'][0]['path'].endswith('example.py')
    assert not detail['evidence'][0]['pinned']


def test_invalid_xml_is_a_reported_preview_error(browser):
    client, service, _, source, _ = browser
    cup = next(row for row in service.catalog('libero')['assets'] if row['path'] == 'cup/model.xml')
    write(source / 'assets/cup/model.xml', '<mujoco><worldbody>')
    response = client.get(f"/api/benchmark-resources/libero/assets/{cup['id']}/bundle")
    assert response.status_code == 422
    assert '实际文件暂不能预览' in response.json()['detail']


def test_invalid_usdz_is_a_reported_preview_error(browser):
    client, service, _, source, _ = browser
    write(source / 'assets/broken.usdz', b'not a ZIP file')
    asset = next(row for row in service.catalog('libero')['assets'] if row['path'] == 'broken.usdz')
    response = client.get(f"/api/benchmark-resources/libero/assets/{asset['id']}/bundle")
    assert response.status_code == 422
    assert '实际文件暂不能预览' in response.json()['detail']


@pytest.mark.parametrize("record", [[], {"buffers": {}}, {"accessors": [{"count": "many"}]},
                                     {"images": [{"uri": 42}]}])
def test_malformed_glb_is_rejected_at_the_individual_model(tmp_path, record):
    import struct

    data = json.dumps(record).encode()
    model = b"glTF" + struct.pack("<III", 2, len(data) + 20, len(data)) + b"JSON" + data
    (tmp_path / "bad.glb").write_bytes(model)
    with pytest.raises(ValueError, match="GLB"):
        visual_bundle(tmp_path, {"path": "bad.glb", "format": "glb"}, "/visual")
