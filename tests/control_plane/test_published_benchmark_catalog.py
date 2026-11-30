"""A cold replica and a failed reference publication against real project storage."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from functools import partial
from threading import Barrier
from types import SimpleNamespace
import gzip
import hashlib
import json
import random
import zlib

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.benchmark_resources.api import mount_benchmark_resources_api
from local_platform.benchmark_resources.package_catalog import package_catalog
from local_platform.benchmark_resources.catalog import locations
from local_platform.benchmark_resources.publish_catalog import publish_catalog
from local_platform.benchmark_resources.geometry_pack import PACK
from local_platform.benchmark_resources.published import PublishedCatalogs
from local_platform.benchmark_resources.service import BenchmarkResources
from local_platform.benchmark_resources.workflow import BenchmarkWorkflow
from local_platform.cluster_execution.artifact_store.domain_files import DomainFiles
from local_platform.cluster_execution.artifact_store.repository import ArtifactStore
from local_platform.migration.importer import activate
from local_platform.resource_files.service import ResourceFileService
from local_platform.resources.service import ResourceService, content
from tests.control_plane import test_postgres_artifacts as artifact_cases
from tests.resources import test_benchmark_resources as benchmark_cases
from tests.resources import test_benchmark_workflow as workflow_cases
from tests.resources.test_benchmark_workflow import OBJECT, plan_and_create

api_db, base_rig = artifact_cases.api_db, artifact_cases.base_rig
controllers, objects = artifact_cases.controllers, artifact_cases.objects
browser, workflow = benchmark_cases.browser, workflow_cases.workflow


@pytest.mark.parametrize("stored_compressed", [True, False])
def test_full_catalogue_keeps_unpreviewable_assets_and_reads_sealed_ranges(
        browser, controllers, objects, tmp_path, monkeypatch, stored_compressed):
    _, local, project, source, _ = browser
    _, roots = locations("libero", {}, project)
    roots[1].path.mkdir(parents=True)
    texture = roots[1].path.parent / "textures/ceramic.png"
    texture.parent.mkdir()
    rng = random.Random(1130)
    texture.write_bytes(b"".join(rng.randbytes(8192) + bytes(8192) for _ in range(160)))
    uri = "/old/installation/robosuite/models/assets/textures/ceramic.png"
    portable = source / "assets/portable/model.xml"
    portable.parent.mkdir()
    portable.write_text(f'<mujoco><asset><texture file="{uri}"/></asset></mujoco>')
    unavailable = source / "assets/bottle/model.xml"
    unavailable.write_text('<mujoco><asset><mesh file="missing.obj"/></asset></mujoco>')
    directory = tmp_path / "full"
    package_catalog("libero", {}, project, directory)
    store = ArtifactStore(controllers[0].store, objects[1])
    with monkeypatch.context() as patch:
        if not stored_compressed:
            # The first production v2 packs stored every member verbatim.
            patch.setattr("local_platform.benchmark_resources.geometry_pack.zlib",
                          SimpleNamespace(compress=lambda raw, level: raw))
        receipt = publish_catalog(store, directory)
        assert publish_catalog(store, directory) == receipt
    pinned = tmp_path / "pinned.json"
    pinned.write_text(json.dumps({"libero": receipt["ref"]}))
    service = BenchmarkResources(local.manager, project=tmp_path / "cold", published=PublishedCatalogs(store, pinned))
    listing = service.listing("libero", "asset")
    assert {row["path"] for row in listing["items"]} == {
        "cup/model.xml", "bottle/model.xml", "shared/cup.obj", "portable/model.xml"}
    assets = {row["path"]: row["id"] for row in listing["items"]}
    broken = assets["bottle/model.xml"]
    assert "missing.obj" in service.detail("libero", "asset", broken)["preview_unavailable"]
    with pytest.raises(HTTPException) as error:
        service.bundle("libero", broken)
    assert error.value.status_code == 422
    cup = assets["cup/model.xml"]
    assert service.detail("libero", "asset", cup)["related"][0]["name"] == "Move a cup"
    catalog = service.catalog("libero", refresh=True)
    assert "packages" not in catalog and assets["portable/model.xml"] in catalog["package_index"]
    sealed = catalog["sealed"]
    assert set(sealed.files) == {"catalog.json", PACK}
    pack = sealed.row(PACK)
    # Overwriting the object's current version must not change any preview bytes.
    store.objects.client.put_object(Bucket=store.objects.bucket, Key=pack["object_key"], Body=b"replaced")
    portable_id = assets["portable/model.xml"]
    preview = service.bundle("libero", portable_id)
    members = {row["path"]: row for row in preview["files"]}
    for path, original in ((preview["texture_aliases"][uri], texture), ("portable/model.xml", portable)):
        assert service.content("libero", portable_id, path, members[path]["sha256"]) == original.read_bytes()
    app = FastAPI()
    mount_benchmark_resources_api(app, service)
    with TestClient(app) as http:
        file = members[preview["texture_aliases"][uri]]
        transfer = file["transfer"]
        assert transfer["encoding"] == ("deflate" if stored_compressed else "identity")
        parts = (transfer["size_bytes"] + transfer["part_bytes"] - 1) // transfer["part_bytes"]
        assert parts >= 3
        blocks = {}
        for i in reversed(range(parts)):
            reply = http.get(file["url"] + f"&part={i}")
            assert reply.status_code == 200 and len(reply.content) <= transfer["part_bytes"]
            assert reply.headers["etag"] == f'"{transfer["sha256"]}-part{i}"'
            blocks[i] = reply.content
        encoded = b"".join(blocks[i] for i in range(parts))
        assert hashlib.sha256(encoded).hexdigest() == transfer["sha256"]
        assert (zlib.decompress(encoded) if stored_compressed else encoded) == texture.read_bytes()
        if not stored_compressed:
            url = file["url"] + "&part=0"
            compressed = http.get(url, headers={"Accept": "application/gzip, application/octet-stream"})
            assert compressed.headers["content-type"] == "application/gzip" and compressed.headers["vary"] == "Accept"
            assert len(compressed.content) < len(blocks[0]) and gzip.decompress(compressed.content) == blocks[0]
            assert http.get(url, headers={"Accept": "application/gzip;q=0"}).content == blocks[0]
        raw_file = members["portable/model.xml"]
        assert raw_file["transfer"]["encoding"] == "identity"
        assert http.get(raw_file["url"] + "&part=0").content == portable.read_bytes()
        assert http.get(file["url"] + f"&part={parts}").status_code == 416
        assert http.get(file["url"].replace(file["sha256"], "0" * 64) + "&part=0").status_code == 409
        assert http.get(file["url"].replace(portable_id, cup) + "&part=0").status_code == 404
    assert service.detail("libero", "asset", portable_id)["reference_unavailable"]
    with pytest.raises(HTTPException) as denied:
        BenchmarkWorkflow(service, SimpleNamespace(resources=None), None).plan("libero", portable_id)
    assert denied.value.status_code == 422
    for row in service.bundle("libero", cup)["files"]:
        raw = (source / "assets" / row["path"]).read_bytes()
        assert service.content("libero", cup, row["path"], row["sha256"]) == raw
        assert hashlib.sha256(raw).hexdigest() == row["sha256"]
    with pytest.raises(ValueError, match="checksum"):
        store.objects.read_member(pack["object_key"], pack["version_id"], pack["size_bytes"], 0, 1, "0" * 64)
    with pytest.raises(ValueError, match="outside"):
        store.objects.read_member(pack["object_key"], pack["version_id"], pack["size_bytes"], pack["size_bytes"], 1, "0" * 64)
    assert store.objects.read_member(pack["object_key"], pack["version_id"], pack["size_bytes"], 0, 0,
                                     hashlib.sha256(b"").hexdigest()) == b""


def test_published_kitchen_layout_and_style_keep_the_original_yaml(browser, controllers, objects, tmp_path):
    _, local, project, _, _ = browser
    _, roots = locations("robocasa", {}, project)
    for root in roots:
        root.path.mkdir(parents=True, exist_ok=True)
    scenes = next(root.path for root in roots if root.key == "scenes")
    original = b"room:\r\n  walls: []\r\n"
    for name in ("kitchen_layouts/train/layout001.yaml", "kitchen_styles/test/style001.yaml"):
        path = scenes / name
        path.parent.mkdir(parents=True)
        path.write_bytes(original)
    directory = tmp_path / "kitchen"
    package_catalog("robocasa", {}, project, directory)
    store = ArtifactStore(controllers[0].store, objects[1])
    pinned = tmp_path / "kitchen-ref.json"
    pinned.write_text(json.dumps({"robocasa": publish_catalog(store, directory)["ref"]}))
    service = BenchmarkResources(local.manager, project=tmp_path / "cold", published=PublishedCatalogs(store, pinned))
    listing = service.listing("robocasa", "asset")
    assert listing["total"] == 2 and all("scene_definition" not in row for row in listing["items"])
    for row, kind, split in zip(listing["items"], ("layout", "style"), ("train", "test")):
        entry = service.detail("robocasa", "asset", row["id"])["scene_definition"]
        assert entry == {"kind": kind, "split": split, "yaml": original.decode(),
                         "sha256": hashlib.sha256(original).hexdigest()}
        with pytest.raises(HTTPException) as error:
            service.bundle("robocasa", row["id"])
        assert error.value.status_code == 422


def test_cold_catalogue_and_transactional_reference(browser, controllers, objects, api_db, postgres_credentials,
                                                    tmp_path, monkeypatch):
    _, local, project, source, _ = browser
    original = OBJECT.encode()
    (source / "assets/cup/model.xml").write_bytes(original)
    asset = next(a for a in local.catalog("libero")["assets"] if a["path"] == "cup/model.xml")
    package = tmp_path / "batch"
    package_catalog("libero", {}, project, package, selected=[asset["id"]])
    source.rename(tmp_path / "offline-installation")
    activate(postgres_credentials[0], empty=True)
    stores = [ArtifactStore(controller.store, objects[1]) for controller in controllers]
    receipt = publish_catalog(stores[0], package)
    assert publish_catalog(stores[1], package) == receipt
    pinned = tmp_path / "catalogs.json"
    pinned.write_text(json.dumps({"libero": receipt["ref"]}))
    monkeypatch.setenv("SIM_PLATFORM_DOMAIN_BACKEND", "postgresql")
    monkeypatch.setenv("SIM_PLATFORM_DATABASE_CREDENTIAL_FILE", str(api_db[0]))
    with ExitStack() as stack:
        replicas = []
        for i, store in enumerate(stores):
            root = tmp_path / f"api-{i}"
            resources = stack.enter_context(closing(ResourceService(root)))
            domain = DomainFiles(store, root)
            files = ResourceFileService(resources, root, domain_files=domain)
            service = BenchmarkResources(local.manager, project=root, published=PublishedCatalogs(store, pinned))
            replicas.append(BenchmarkWorkflow(service, files, None))
        first, peer = replicas
        assert [item["id"] for item in peer.browser.summary()["items"]] == ["libero"]
        plan = first.plan("libero", asset["id"])
        entry = plan["files"][0]
        assert peer.browser.content("libero", asset["id"], entry["path"], entry["sha256"]) == original
        save = first._save

        def fail_after_original(value, **kwargs):
            if value.get("derived_from"):
                assert peer.resources.list()["total"] == 0
                assert not peer.files.domain_files.lookup("resources/blobs", tree=True)
                raise ValueError("injected before committing the derived resource")
            return save(value, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(first, "_save", fail_after_original)
            with pytest.raises(ValueError, match="injected before committing"):
                first.create("libero", asset["id"], plan["snapshot_sha256"])
        assert peer.resources.list()["total"] == 0
        assert not peer.files.domain_files.lookup("resources/blobs", tree=True)
        result = first.create("libero", asset["id"], plan["snapshot_sha256"])
        assert peer.create("libero", asset["id"], plan["snapshot_sha256"]) == result
        assert peer.resources.list()["total"] == 2
        with peer.files.open_verified(entry) as stream:
            assert stream.read() == original
        # Two API replicas edit the same version under independent database sessions.
        start = Barrier(2)
        derived = result["asset"]

        def edit(replica, label):
            start.wait(timeout=5)
            try:
                return replica.resources.new_version(derived["resource_id"], derived["version_id"],
                                                     {**content(derived), "name": label})["revision"]
            except HTTPException as error:
                return error.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(edit, replicas, ("left", "right")))
        assert sorted(results) == [2, 409]
        assert len(peer.resources.versions(derived["resource_id"])["items"]) == 2
        with pytest.raises(HTTPException) as stale:
            peer.browser.content("libero", asset["id"], entry["path"], "0" * 64)
        assert stale.value.status_code == 409
        with pytest.raises(HTTPException) as missing:
            peer.browser.catalog("robotwin")
        assert missing.value.status_code == 404
    (package / "blobs" / entry["sha256"]).write_bytes(b"changed")
    with pytest.raises(ValueError, match="differs from its declaration"):
        publish_catalog(stores[0], package)


def test_published_catalogue_replays_preexisting_wavefront_material_reference(
        workflow, controllers, objects, tmp_path, monkeypatch):
    client, service, identifier, source = workflow
    model = source / "assets/cup/model.xml"
    model.write_text('<mujoco><asset><mesh file="visual.obj"/></asset></mujoco>')
    model.with_name("visual.obj").write_text("mtllib visual.mtl\nv 0 0 0\n")
    model.with_name("visual.mtl").write_text("newmtl original\n")
    with monkeypatch.context() as old:
        old.setattr(service, "_prepare", partial(service._prepare, obj_materials=True))
        historical, registered = plan_and_create(client, identifier)
    package = tmp_path / "batch"
    package_catalog("libero", {}, service.browser.project, package, selected=[identifier])
    store = ArtifactStore(controllers[0].store, objects[1])
    settings = tmp_path / "fixed.json"
    settings.write_text(json.dumps({"libero": publish_catalog(store, package)["ref"]}))
    source.rename(tmp_path / "retired-source")
    service.browser = BenchmarkResources(service.browser.manager, project=tmp_path / "cold",
                                        published=PublishedCatalogs(store, settings))
    assert service.plan("libero", identifier)["snapshot_sha256"] != historical["snapshot_sha256"]
    restored = service.create("libero", identifier, historical["snapshot_sha256"])
    assert restored["original"] == registered["original"]
