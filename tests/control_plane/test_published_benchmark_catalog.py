"""A cold replica and a failed reference publication against real project storage."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from functools import partial
from threading import Barrier
import json

from fastapi import HTTPException
import pytest

from local_platform.benchmark_resources.package_catalog import package_catalog
from local_platform.benchmark_resources.publish_catalog import publish_catalog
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
