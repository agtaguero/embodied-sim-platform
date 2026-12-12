"""Resource version and dependency invariants through the actual HTTP contract."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.resources.service import ResourceService
from local_platform.resources.api import mount_resource_api
from local_platform.resources.service import digest, reference


def asset(name="Cube", **overrides):
    return {"kind": "asset", "name": name, "tags": ["demo"],
            "data": {"asset_type": "object", "format": "primitive"}, **overrides}


def scene(ref, **overrides):
    return {"kind": "scene", "name": "Tabletop", "data": {"objects": [
        {"node_id": "cube", "asset": ref, "position": [0., 0., .025]}], **overrides}}


def task(ref):
    return {"kind": "task", "name": "Push", "data": {"scene": ref,
        "template_id": "portable_panda_push_cube_v1", "control_mode": "joint_position",
        "observation_mode": "state", "success": {"rule": "cube_at_goal"}}}


@pytest.fixture
def api(tmp_path):
    service = ResourceService(tmp_path)
    app = FastAPI()
    mount_resource_api(app, service)
    with TestClient(app) as client:
        yield client, service
    service.close()


def post(client, body):
    response = client.post("/api/resources", json=body)
    assert response.status_code == 201, response.text
    return response.json()


def test_source_filter_applies_before_pagination(api):
    client, _ = api
    official = post(client, asset("Upstream", source={"origin": "official"}))
    post(client, asset("Project copy"))
    listing = client.get("/api/resources", params={"kind": "asset", "origin": "official", "page_size": 1}).json()
    assert listing["total"] == 1
    assert [item["version_id"] for item in listing["items"]] == [official["version_id"]]


def test_versions_compare_and_stale_writer(api):
    client, _ = api
    first = post(client, asset())
    assert first["metadata_only"] and first["executable"] is False
    assert first["validation"]["status"] == "not_checked"
    path = "/api/resources/" + first["resource_id"]
    changed = asset("Cube revised")
    second = client.post(path + "/versions", json={"expected_version_id": first["version_id"], "content": changed})
    assert second.status_code == 201
    second = second.json()
    assert second["revision"] == 2 and second["resource_id"] == first["resource_id"]
    assert client.get(path + "/versions/" + first["version_id"]).json()["name"] == "Cube"
    assert client.get(path).json()["name"] == "Cube revised"
    result = client.get(path + "/compare", params={"left": first["version_id"], "right": second["version_id"]}).json()
    assert result["changes"] == [{"path": "/name", "before": "Cube", "after": "Cube revised"}]
    assert client.post(path + "/versions", json={"expected_version_id": first["version_id"], "content": changed}).status_code == 409
    assert len(client.get(path + "/versions").json()["items"]) == 2


def test_official_edit_and_copy_are_custom_derivatives(api):
    client, _ = api
    first = post(client, asset(source={"origin": "official", "uri": "https://example.org/robot", "license": "BSD-3-Clause"}))
    assert first["official_identity"] == "unverified_claim"
    path = "/api/resources/" + first["resource_id"]
    result = client.post(path + "/versions", json={"expected_version_id": first["version_id"], "content": asset("Edited")}).json()
    assert result["resource_id"] != first["resource_id"]
    assert result["source"]["origin"] == "custom" and result["derived_from"] == reference(first)
    copied = client.post(path + "/copies", json={"name": "Copy"}).json()
    assert copied["source"]["origin"] == "custom" and copied["derived_from"] == reference(first)
    assert len(client.get(path + "/versions").json()["items"]) == 1
    assert client.delete(path).status_code == 409


def test_dependency_digest_kind_and_adaptation_binding(api):
    client, _ = api
    a, b = post(client, asset()), post(client, asset("Other"))
    broken = reference(a); broken["content_sha256"] = "0" * 64
    assert client.post("/api/resources", json=scene(broken)).status_code == 409
    broken = reference(a); broken["kind"] = "task"
    assert client.post("/api/resources", json=scene(broken)).status_code == 422
    adapted = post(client, {"kind": "adaptation", "name": "MuJoCo", "data": {
        "asset": reference(a), "engine": "mujoco", "engine_version": "3.16.0"}})
    value = scene(reference(b)); value["data"]["objects"][0]["adaptation"] = reference(adapted)
    assert client.post("/api/resources", json=value).status_code == 409


def test_reference_protection_and_dependency_bundle_roundtrip(api, tmp_path):
    client, _ = api
    a = post(client, asset())
    s = post(client, scene(reference(a)))
    t = post(client, task(reference(s)))
    instance = post(client, {"kind": "instance", "name": "Saved", "data": {
        "task": reference(t), "seed": 42, "sampling_method": "saved_state",
        "initial_state": {"object_poses": {"cube": {"position": [0., 0., .025]}}}}})
    path = "/api/resources/" + a["resource_id"]
    incoming = client.get(path + "/references").json()["items"]
    assert incoming == [{"source": reference(s), "path": "data.objects.0.asset"}]
    assert client.delete(path + "/versions/" + a["version_id"]).status_code == 409
    assert client.delete(path).status_code == 409
    bundle = client.get("/api/resources/" + instance["resource_id"] + "/export").json()
    assert bundle["includes_files"] is False and len(bundle["versions"]) == 4
    other = ResourceService(tmp_path / "second")
    try:
        result = other.import_bundle(bundle)
        assert result["imported_versions"] == 4
        assert result["roots"][0] == instance
        assert other.import_bundle(bundle)["existing_versions"] == 4
        other.close()
        other = ResourceService(tmp_path / "second")
        assert other.get(instance["resource_id"])["version_id"] == instance["version_id"]
    finally:
        other.close()
    for item in (instance, t, s, a):
        assert client.delete("/api/resources/" + item["resource_id"]).status_code == 200
    assert client.get("/api/resources").json()["total"] == 0


def test_import_conflict_rolls_back_new_dependencies(api):
    client, service = api
    original = post(client, asset())
    fresh = post(client, asset("Fresh"))
    s = post(client, {"kind": "scene", "name": "Two", "data": {"objects": [
        {"node_id": "a", "asset": reference(original)}, {"node_id": "b", "asset": reference(fresh)}]}})
    bundle = service.export(s["resource_id"])
    assert client.delete("/api/resources/" + s["resource_id"]).status_code == 200
    assert client.delete("/api/resources/" + fresh["resource_id"]).status_code == 200
    saved = next(record for record in bundle["versions"] if record["version_id"] == original["version_id"])
    saved["created_at"] = "different-import-identity"
    bundle["sha256"] = digest({key: value for key, value in bundle.items() if key != "sha256"})
    assert client.post("/api/resources/import", json=bundle).status_code == 409
    assert client.get("/api/resources").json()["total"] == 1


def test_import_tampering_and_unrelated_records_rejected(api):
    client, service = api
    a = post(client, asset())
    bundle = service.export(a["resource_id"])
    tampered = deepcopy(bundle); tampered["versions"][0]["name"] = "Changed"
    assert client.post("/api/resources/import", json=tampered).status_code == 409
    tampered["sha256"] = digest({key: value for key, value in tampered.items() if key != "sha256"})
    assert client.post("/api/resources/import", json=tampered).status_code == 409
    b = post(client, asset("Unrelated"))
    bundle["versions"].extend(service.export(b["resource_id"])["versions"])
    bundle["sha256"] = digest({key: value for key, value in bundle.items() if key != "sha256"})
    assert client.post("/api/resources/import", json=bundle).status_code == 422


@pytest.mark.parametrize("update", [
    {"executable": True}, {"data": {"asset_type": "object", "format": "primitive", "validation": "passed"}},
    {"data": {"asset_type": "object", "format": "urdf", "files": [{"path": "../robot.urdf", "size_bytes": 1, "sha256": "a" * 64}]}},
    {"data": {"asset_type": "object", "format": "urdf", "entrypoint": "missing.xml"}},
])
def test_rejects_fake_capabilities_and_unsafe_file_declarations(api, update):
    client, _ = api
    assert client.post("/api/resources", json=asset(**update)).status_code == 422


def test_scene_ranges_state_and_robot_consistency(api):
    client, _ = api
    a = post(client, asset())
    value = scene(reference(a), randomization=[{"node_id": "cube", "parameter": "position.x", "minimum": 2., "maximum": 1.}])
    assert client.post("/api/resources", json=value).status_code == 422
    value = scene(reference(a)); value["data"]["objects"][0]["quaternion"] = [2., 0., 0., 0.]
    assert client.post("/api/resources", json=value).status_code == 422
    s = post(client, scene(reference(a)))
    value = task(reference(s)); value["data"]["robot_node_id"] = "cube"
    assert client.post("/api/resources", json=value).status_code == 409
    t = post(client, task(reference(s)))
    instance = {"kind": "instance", "name": "Only seed", "data": {"task": reference(t), "seed": 42,
        "sampling_method": "seeded", "initial_state": {}}}
    assert client.post("/api/resources", json=instance).status_code == 422
    instance["data"]["initial_state"] = {"object_poses": {"unknown": {}}}
    assert client.post("/api/resources", json=instance).status_code == 409


def test_search_tags_and_pagination(api):
    client, _ = api
    post(client, asset("Alpha", tags=["red", "demo", "red"]))
    post(client, asset("Beta", tags=["blue"]))
    filtered = client.get("/api/resources", params={"kind": "asset", "tag": "red", "query": "ALPHA"}).json()
    assert filtered["total"] == 1 and filtered["items"][0]["tags"] == ["demo", "red"]
    assert client.get("/api/resources", params={"page_size": 1}).json()["total_pages"] == 2
    for page in (2, 2**63):
        empty = client.get("/api/resources", params={"tag": "red", "page": page}).json()
        assert empty["items"] == [] and empty["page"] == page
        assert empty["total"] == empty["total_pages"] == 1
    assert client.get("/api/resources", params={"page_size": 101}).status_code == 422


def test_transaction_serializes_competing_version_writers(api):
    client, service = api
    first = post(client, asset())
    def update(name):
        try:
            return service.new_version(first["resource_id"], first["version_id"], asset(name))["revision"]
        except Exception as exc:
            return getattr(exc, "status_code", None)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(update, ["A", "B"])) == [2, 409]


@pytest.mark.parametrize("unsafe_path", ["robot\x00.urdf", "robot\n.urdf", "robot\x7f.urdf"])
def test_file_paths_reject_control_characters(api, unsafe_path):
    client, _ = api
    value = asset(data={"asset_type": "robot", "format": "urdf", "entrypoint": unsafe_path,
                        "files": [{"path": unsafe_path, "size_bytes": 1, "sha256": "a" * 64}]})
    assert client.post("/api/resources", json=value).status_code == 422


@pytest.mark.parametrize("origin", ["official", "custom"])
def test_import_cannot_bypass_official_derivation(api, origin):
    client, service = api
    original = post(client, asset(source={"origin": "official"}))
    bundle = service.export(original["resource_id"])
    record = bundle["versions"][0]
    record["version_id"] = "ver_import_bypass"
    record["revision"] = 2
    record["name"] = "Edited official"
    record["source"]["origin"] = origin
    from local_platform.resources.service import content
    record["content_sha256"] = digest(content(record))
    bundle["roots"] = [reference(record)]
    bundle["sha256"] = digest({key: value for key, value in bundle.items() if key != "sha256"})
    assert client.post("/api/resources/import", json=bundle).status_code == 409
    assert service.get(original["resource_id"])["version_id"] == original["version_id"]


def test_import_runs_off_the_event_loop_and_rejects_deep_nesting(api, monkeypatch):
    import asyncio
    client, service = api
    on_loop = []
    original = service.import_bundle

    def observed(bundle, **options):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return original(bundle, **options)

    monkeypatch.setattr(service, "import_bundle", observed)
    assert client.post("/api/resources/import", content=b"[" * 100_000 + b"]" * 100_000).status_code == 422
    bundle = service.export(post(client, asset())["resource_id"])
    client.post("/api/resources/import", json=bundle)
    assert on_loop == [False]
