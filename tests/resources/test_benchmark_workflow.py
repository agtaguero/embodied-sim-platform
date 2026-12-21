"""Fixed Benchmark references, atomic graphs and the existing native trial path."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.benchmark_resources.rigid import rigid_object
from local_platform.benchmark_resources.workflow import BenchmarkWorkflow
from local_platform.benchmark_resources.workflow_api import mount_benchmark_workflow_api
from local_platform.composed_tasks.service import ComposedTaskService
from local_platform.resource_files.service import ResourceFileService
from local_platform.resources.service import ResourceService, content, reference
from tests.resources.test_benchmark_resources import browser, write  # noqa: F401
from tests.resources.test_composed_tasks_api import fake_result

OBJECT = '<mujoco><worldbody><body><body name="object"><geom type="box" size=".025 .025 .025"/></body><site name="bottom_site" pos="0 0 -.025"/></body></worldbody></mujoco>'
PANDA = Path(os.environ.get('SIM_PLATFORM_TEST_PANDA_ASSETS',
    str(Path(__file__).resolve().parents[2] / '.runtimes/assets/mujoco-menagerie-b0655057a9df/franka_emika_panda')))


@pytest.fixture
def workflow(browser, execution_capacity):  # noqa: F811
    _, browser_service, root, source, _ = browser
    write(source / 'assets/cup/model.xml', OBJECT)
    browser_service.catalog('libero', refresh=True)
    identifier = next(row['id'] for row in browser_service.catalog('libero')['assets'] if row['path'] == 'cup/model.xml')
    resources = ResourceService(root / 'workflow-data')
    files = ResourceFileService(resources, root / 'workflow-data')
    tasks = ComposedTaskService(files, root / 'workflow-data', runner=fake_result, capacity=execution_capacity)
    service = BenchmarkWorkflow(browser_service, files, tasks)
    service.panda_root = root / 'panda'
    write(service.panda_root / 'panda.xml', '<mujoco><worldbody><body name="hand"><geom type="sphere" size=".1"/></body></worldbody></mujoco>')
    app = FastAPI()
    mount_benchmark_workflow_api(app, service)
    with TestClient(app) as client:
        yield client, service, identifier, source
    tasks.close()
    resources.close()


def test_snapshot_rechecks_each_read_file_before_publishing(workflow, monkeypatch):
    from local_platform.benchmark_resources import files

    client, _, identifier, source = workflow
    write(source / 'assets/cup/model.xml', '<mujoco><asset><mesh file="../shared/cup.obj"/></asset></mujoco>')
    original = files.read_file
    reads = []

    def read(root, path, **kwargs):
        data = original(root, path, **kwargs)
        reads.append(path)
        if path.endswith('.obj'):
            target = source / 'assets/cup/model.xml'
            target.write_bytes(target.read_bytes() + b'\n')
        return data

    monkeypatch.setattr(files, 'read_file', read)
    response = client.get(f'/api/benchmark-resources/libero/assets/{identifier}/reference-plan')
    assert response.status_code == 409
    assert reads == ['cup/model.xml', 'shared/cup.obj']


@pytest.mark.parametrize("suffix", ["xml", "urdf"])
def test_native_reference_ignores_optional_obj_material_but_requires_the_mesh(workflow, suffix):
    client, service, _, source = workflow
    root = source / "assets"
    entry = "fixture/native." + suffix
    model = ('<mujoco><asset><mesh file="visual.obj"/></asset></mujoco>' if suffix == "xml"
             else '<robot name="arm"><link name="part"><visual><geometry><mesh filename="visual.obj"/></geometry></visual></link></robot>')
    write(root / entry, model)
    mesh = root / "fixture/visual.obj"
    write(mesh, "mtllib material_0.mtl\nv 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n")
    catalog = service.browser.catalog("libero", refresh=True)
    identifier = next(item["id"] for item in catalog["assets"] if item["path"] == entry)
    base = f"/api/benchmark-resources/libero/assets/{identifier}"
    planned = client.get(base + "/reference-plan")
    assert planned.status_code == 200, planned.text
    plan = planned.json()
    assert {f["path"] for f in plan["files"]} == {entry, "fixture/visual.obj"}
    assert client.post(base + "/references", json={"snapshot_sha256": plan["snapshot_sha256"]}).status_code == 201
    mesh.unlink()
    assert client.get(base + "/reference-plan").status_code == 422


def test_registered_reference_with_obj_display_materials_still_replays(workflow, monkeypatch):
    from functools import partial

    client, service, identifier, source = workflow
    base = f"/api/benchmark-resources/libero/assets/{identifier}"
    root = source / "assets/cup"
    write(root / "model.xml", '<mujoco><asset><mesh file="visual.obj"/></asset></mujoco>')
    write(root / "visual.obj", "mtllib visual.mtl\nv 0 0 0\n")
    write(root / "visual.mtl", "newmtl original\n")
    with monkeypatch.context() as old:
        old.setattr(service, "_prepare", partial(service._prepare, obj_materials=True))
        historical, registered = plan_and_create(client, identifier)
    current = client.get(base + "/reference-plan").json()
    assert historical["snapshot_sha256"] != current["snapshot_sha256"]
    previous = {"snapshot_sha256": historical["snapshot_sha256"]}
    repeated = client.post(base + "/references", json=previous)
    assert repeated.status_code == 201
    assert reference(repeated.json()["original"]) == reference(registered["original"])
    write(root / "visual.mtl", "newmtl updated\n")
    assert client.post(base + "/references", json=previous).status_code == 409


def test_malformed_reference_xml_has_actionable_client_error(workflow):
    client, _, identifier, source = workflow
    (source / 'assets/cup/model.xml').write_bytes(b'<mujoco><worldbody>')
    base = f'/api/benchmark-resources/libero/assets/{identifier}'
    for response in (client.get(base + '/reference-plan'),
                     client.post(base + '/references', json={'snapshot_sha256': '0' * 64})):
        assert response.status_code == 422
        assert '模型 XML 格式无效' in response.json()['detail']


def plan_and_create(client, identifier, **options):
    base = f'/api/benchmark-resources/libero/assets/{identifier}'
    plan = client.get(base + '/reference-plan')
    assert plan.status_code == 200, plan.text
    response = client.post(base + '/references', json={'snapshot_sha256': plan.json()['snapshot_sha256'], **options})
    assert response.status_code == 201, response.text
    return plan.json(), response.json()


@pytest.mark.parametrize("benchmark", ["robodojo", "simpler"])
def test_component_revision_follows_selected_files_and_replays_existing_reference(workflow, benchmark):
    from local_platform.robodojo.artifacts import canonical
    from local_platform.resources.service import digest

    client, service, _, _ = workflow
    project = service.browser.project
    source = project / ".runtimes/sources" / (benchmark + "-source")
    spec = project / "config/runtime-specs" / benchmark
    raw = b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"
    if benchmark == "robodojo":
        revision = json.loads((spec / "source.json").read_bytes())["asset_revision"]
        root = project / "installed" / revision
        asset = root / "Assets/Object/piece.obj"
        write(asset, raw)
        source.mkdir(parents=True)
        (source / "Assets").symlink_to(root / "Assets", target_is_directory=True)
        inventory = [{"path":"Assets/Object/piece.obj", "size_bytes":len(raw), "lfs_sha256":hashlib.sha256(raw).hexdigest(),
                      "git_blob_sha1":"a" * 40}]
        write(root / "assets.inventory.json", json.dumps(inventory))
        write(spec / "asset-source.json", json.dumps({"revision":revision, "components":{"assets":{
            "file_count":1, "total_bytes":len(raw), "inventory_sha256":hashlib.sha256(canonical(inventory)).hexdigest()}}}))
    else:
        native = source / "ManiSkill2_real2sim"
        asset = native / "data/piece.obj"
        write(asset, raw)
        for args in (["init","-q"], ["add","data/piece.obj"],
                     ["-c","user.name=fixture","-c","user.email=fixture@example.invalid","commit","-qm","fixture"]):
            subprocess.run(["git","-C",str(native),*args], check=True)
        revision = subprocess.check_output(["git","-C",str(native),"rev-parse","HEAD"],text=True).strip()
        spec_file = spec / "tasks.json"
        manifest = json.loads(spec_file.read_bytes())
        manifest["source"]["native_revision"] = revision
        write(spec_file, json.dumps(manifest))
    catalog = service.browser.catalog(benchmark, refresh=True)
    asset_id = next(row["id"] for row in catalog["assets"] if row["path"] == "piece.obj")
    base = f"/api/benchmark-resources/{benchmark}/assets/{asset_id}"
    plan = client.get(base + "/reference-plan").json()
    response = client.post(base + "/references", json={"snapshot_sha256":plan["snapshot_sha256"]})
    assert response.status_code == 201, response.text
    original = response.json()["original"]
    assert original["source"]["upstream_version"] == revision
    old_value = content(original)
    old_manifest = old_value["data"]["declared_properties"]["benchmark_reference"]
    old_manifest.pop("asset_upstream_version")
    old_value["source"]["upstream_version"] = catalog["source"]["revision"]
    old_request = {"snapshot_sha256":digest(old_manifest)}
    assert client.post(base + "/references", json=old_request).status_code == 409
    with service.resources.repository.transaction():
        old = service._save(old_value)
    replayed = client.post(base + "/references", json=old_request)
    assert replayed.status_code == 201, replayed.text
    assert reference(replayed.json()["original"]) == reference(old)
    assert reference(original) != reference(old)
    write(asset, raw + b"# edited after planning\n")
    assert client.post(base + "/references", json=old_request).status_code == 409
    assert client.post(base + "/references", json={"snapshot_sha256":plan["snapshot_sha256"]}).status_code == 409
    new_plan = client.get(base + "/reference-plan").json()
    amended = client.post(base + "/references", json={"snapshot_sha256":new_plan["snapshot_sha256"]}).json()["original"]
    assert amended["source"]["upstream_version"].startswith("installed-snapshot:")
    if benchmark == "robodojo":
        write(asset, raw)
        for metadata in ({"revision": revision}, {"revision": revision, "components": {"assets": {
                "file_count": 1, "total_bytes": len(raw), "inventory_sha256": "0"*64}}}):
            write(spec / "asset-source.json", json.dumps(metadata))
            snapshot = client.get(base + "/reference-plan")
            assert snapshot.status_code == 200
            assert snapshot.json()["snapshot_sha256"] != plan["snapshot_sha256"]
            saved = client.post(base + "/references", json={"snapshot_sha256": snapshot.json()["snapshot_sha256"]})
            assert saved.status_code == 201
            assert saved.json()["original"]["source"]["upstream_version"].startswith("installed-snapshot:")
        assert service.resources.get(original["resource_id"], original["version_id"])["source"]["upstream_version"] == revision


def test_reference_recreates_deleted_fixed_content_alongside_an_edited_version(workflow):
    client, service, identifier, _ = workflow
    plan, saved = plan_and_create(client, identifier)
    asset = saved['asset']
    modified = content(asset)
    modified['name'] = 'Revised display name'
    edited = service.resources.new_version(asset['resource_id'], asset['version_id'], modified)
    service.resources.delete(asset['resource_id'], asset['version_id'])
    with pytest.raises(HTTPException) as stale:
        service._save(content(asset), require_existing=True)
    assert stale.value.status_code == 409

    endpoint = f'/api/benchmark-resources/libero/assets/{identifier}/references'
    response = client.post(endpoint, json={'snapshot_sha256': plan['snapshot_sha256']})
    assert response.status_code == 201, response.text
    replacement = response.json()['asset']
    assert replacement['resource_id'] == asset['resource_id']
    assert replacement['version_id'] not in (asset['version_id'], edited['version_id'])
    assert replacement['content_sha256'] == asset['content_sha256']
    assert service.resources.get(edited['resource_id'], edited['version_id']) == edited
    assert client.post(endpoint, json={'snapshot_sha256': plan['snapshot_sha256']}).json()['asset'] == replacement


def test_reference_freezes_original_and_derived_bytes_and_reuses_identity(workflow):
    client, service, identifier, source = workflow
    plan, saved = plan_and_create(client, identifier)
    assert plan['can_create_task'] and not plan['native_checked']
    assert saved['asset']['derived_from'] == reference(saved['original'])
    assert saved['original']['source']['origin'] == 'official'
    assert saved['asset']['source']['origin'] == 'custom'
    assert not saved['asset']['executable']
    assert saved['placement_height_m'] == .025
    assert (source / 'assets/cup/model.xml').read_text() == OBJECT
    assert plan_and_create(client, identifier)[1]['asset'] == saved['asset']
    assert service.resources.list()['total'] == 2
    edited = content(saved['asset'])
    edited['name'] = 'User edited derived asset'
    service.resources.new_version(saved['asset']['resource_id'], saved['asset']['version_id'], edited)
    assert plan_and_create(client, identifier)[1]['asset'] == saved['asset']
    for record in (saved['original'], saved['asset']):
        assert service.files.check(record['resource_id'], record['version_id'])['status'] == 'passed'
    derived = saved['asset']['data']['files'][0]
    with service.files.open_verified(derived) as stream:
        assert ET.fromstring(stream.read()).find('worldbody/body/freejoint') is not None
    write(source / 'assets/cup/model.xml', OBJECT.replace('.025', '.03'))
    newer = plan_and_create(client, identifier)[1]
    assert newer['asset']['resource_id'] != saved['asset']['resource_id']
    with service.files.open_verified(saved['original']['data']['files'][0]) as stream:
        assert stream.read().decode() == OBJECT


def test_stale_plan_and_missing_robot_do_not_register_partial_resources(workflow):
    client, service, identifier, source = workflow
    base = f'/api/benchmark-resources/libero/assets/{identifier}'
    plan = client.get(base + '/reference-plan').json()
    write(source / 'assets/cup/model.xml', OBJECT.replace('.025', '.03'))
    stale = client.post(base + '/references', json={'snapshot_sha256': plan['snapshot_sha256']})
    assert stale.status_code == 409 and '已变化' in stale.json()['detail']
    assert service.resources.list()['total'] == 0
    service.panda_root = source / 'absent'
    plan = client.get(base + '/reference-plan').json()
    assert not plan['robot_available']
    assert client.post(base + '/references', json={'snapshot_sha256': plan['snapshot_sha256'], 'create_task': True}).status_code == 422
    assert service.resources.list()['total'] == 0


@pytest.mark.parametrize('create_task', [False, True])
def test_reference_retry_after_lost_response(workflow, create_task):
    client, service, identifier, _ = workflow
    url = f'/api/benchmark-resources/libero/assets/{identifier}'
    body = {'snapshot_sha256': client.get(url + '/reference-plan').json()['snapshot_sha256'],
            'create_task': create_task}
    first = client.post(url + '/references', json=body)
    count = service.resources.list()['total']
    # A fresh client has no first response and resends the same snapshot.
    with TestClient(client.app) as reloaded:
        second = reloaded.post(url + '/references', json=body)
    assert first.status_code == second.status_code == 201
    left, right = first.json(), second.json()
    for field in ('original', 'asset'):
        assert reference(left[field]) == reference(right[field])
    if create_task:
        for field in ('scene', 'task'):
            assert left[field]['resource_id'] != right[field]['resource_id']
    assert service.resources.list()['total'] == count + (2 if create_task else 0)


def test_graph_is_atomic_and_uses_existing_trial_lifecycle(workflow, monkeypatch):
    client, service, identifier, _ = workflow
    original_check = service.tasks._check_limits
    def reject(_):
        raise HTTPException(422, 'synthetic composition limit')
    monkeypatch.setattr(service.tasks, '_check_limits', reject)
    base = f'/api/benchmark-resources/libero/assets/{identifier}'
    plan = client.get(base + '/reference-plan').json()
    response = client.post(base + '/references', json={'snapshot_sha256': plan['snapshot_sha256'], 'create_task': True})
    assert response.status_code == 422
    assert service.resources.list()['total'] == 0
    assert not list(service.files.root.glob('.benchmark-reference-*'))
    monkeypatch.setattr(service.tasks, '_check_limits', original_check)
    _, saved = plan_and_create(client, identifier, create_task=True, name='New composition')
    scene, task = saved['scene'], saved['task']
    assert task['data']['scene'] == reference(scene)
    assert scene['data']['objects'][1]['asset'] == reference(saved['asset'])
    assert service.tasks.validate(reference(task))['native_checked'] is False
    instance = service.tasks.sample(task=reference(task), seed=42, name='Fake worker lifecycle')['instance']
    trial = service.tasks.trial(instance=reference(instance), max_steps=3)
    assert trial['status'] == 'completed' and trial['result']['success'] is False
    assert service.tasks.get_trial(trial['id'])['scene'] == reference(scene)
    with pytest.raises(HTTPException):
        service.resources.delete(saved['asset']['resource_id'])


def test_corrupt_cas_is_not_overwritten_by_a_repeated_reference(workflow):
    client, service, identifier, _ = workflow
    _, saved = plan_and_create(client, identifier)
    file = saved['asset']['data']['files'][0]
    blob = service.files.root / file['sha256']
    blob.write_bytes(b'corrupt')
    base = f'/api/benchmark-resources/libero/assets/{identifier}'
    plan = client.get(base + '/reference-plan').json()
    assert client.post(base + '/references', json={'snapshot_sha256': plan['snapshot_sha256']}).status_code == 409
    assert blob.read_bytes() == b'corrupt'
    assert service.resources.list()['total'] == 2


@pytest.mark.parametrize('change', [
    lambda text: text.replace('<body name="object">', '<body name="object" pos="1 0 0">'),
    lambda text: text.replace('<body name="object">', '<body name="object"><joint/>'),
    lambda text: text.replace('<geom ', '<geom contype="0" conaffinity="0" '),
    lambda text: text.replace('</mujoco>', '<include file="other.xml"/></mujoco>'),
])
def test_conversion_does_not_silently_flatten_articulations_or_invent_collision(change):
    with pytest.raises(ValueError):
        rigid_object(change(OBJECT).encode())


def test_other_engine_models_keep_reference_but_do_not_claim_native_support(workflow, monkeypatch):
    client, service, identifier, source = workflow
    catalog = deepcopy(service.browser.catalog('libero'))
    item = next(row for row in catalog['assets'] if row['id'] == identifier)
    item.update(path='cup/model.obj', format='obj')
    write(source / 'assets/cup/model.obj', 'v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n')
    monkeypatch.setattr(service.browser, 'catalog', lambda *_: catalog)
    plan, saved = plan_and_create(client, identifier)
    assert not plan['can_add_to_scene'] and not plan['can_create_task']
    assert saved['asset'] == saved['original']
    base = f'/api/benchmark-resources/libero/assets/{identifier}'
    assert client.post(base + '/references', json={'snapshot_sha256': plan['snapshot_sha256'], 'create_task': True}).status_code == 422


@pytest.mark.native
@pytest.mark.egl
def test_reference_composition_sample_and_rendered_native_trial(workflow):
    pytest.importorskip('mujoco')
    client, service, identifier, _ = workflow
    if not (PANDA / 'panda.xml').is_file():
        pytest.skip('Complete Panda installation is unavailable')
    service.panda_root = PANDA
    service.tasks.runner = service.tasks._run_worker
    _, saved = plan_and_create(client, identifier, create_task=True)
    sampled = service.tasks.sample(task=reference(saved['task']), seed=42, name='Native reference initial state')
    trial = service.tasks.trial(instance=reference(sampled['instance']), render=True)
    assert trial['status'] == 'completed', trial
    assert trial['result']['success'] is True
    assert trial['result']['renders']['after_png_base64']
    assert trial['result']['composition']['nodes']['object']['asset'] == reference(saved['asset'])
