"""Relation projections use frozen evidence without rewriting stored identities."""
from copy import deepcopy
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.data_assets.api import mount_data_assets_api
from local_platform.data_assets.browse import AssetBrowser
from local_platform.data_assets.registry import digest
from local_platform.data_assets.dataset import atomic_json, read_manifest
from tests.data_assets.test_dataset_assets_bridge import published


def evidence(generation, identifier, benchmark="robocasa", *, source=None, retry=None, write=True):
    manifest = published(generation, identifier, family="family-" + identifier)
    plan = {"id": "plan-" + identifier, "recipe": {"id": manifest["recipe_id"],
        "task_id": manifest["task_id"], "benchmark_id": benchmark, "method": "SCRIPT_PLANNER"},
        "request": {"source_dataset_id": source["id"] if source else None},
        "source": {"manifest": deepcopy(source)} if source else None}
    plan["sha256"] = digest(plan)
    manifest.update(plan_sha256=plan["sha256"], source_dataset_id=source["id"] if source else None,
                    parent_dataset_id=retry["id"] if retry else None)
    manifest.pop("sha256")
    manifest["sha256"] = digest(manifest)
    atomic_json(generation.dataset_directory(identifier) / "manifest.json", manifest)
    job = {"id": manifest["generation_id"], "plan_id": plan["id"], "dataset_id": identifier,
           "created_at": manifest["created_at"], "status": "succeeded"}
    def persist():
        atomic_json(generation._resource("plans", plan["id"]), plan)
        atomic_json(generation._resource("jobs", job["id"]), job)
    if write:
        persist()
    return manifest, plan, persist


def link(assets, bridge, manifest):
    return assets.version(bridge.ensure_published(manifest)["version_id"])


def legacy(dataset_assets_bridge_services, identifier, **kwargs):
    generation, assets, bridge = dataset_assets_bridge_services
    manifest, plan, persist = evidence(generation, identifier, write=False, **kwargs)
    insert = assets._insert_version
    def historical_insert(db, asset_id, version_id, number, value):
        # Create the old descriptor at insertion time; the repository's
        # immutable-description trigger is kept active throughout this test.
        descriptor = deepcopy(value)
        descriptor["process"]["parent_version_ids"] = []
        insert(db, asset_id, version_id, number, descriptor)
    with patch.object(assets, "_insert_version", historical_insert):
        version = link(assets, bridge, manifest)
    assert version["descriptor"]["scope"]["benchmark_id"] is None
    assert version["descriptor"]["process"]["parent_version_ids"] == []
    persist()
    return manifest, version, plan


def test_benchmark_filter_pages_the_frozen_column_only(dataset_assets_bridge_services):
    generation, assets, bridge = dataset_assets_bridge_services
    for i in range(4):
        manifest, _, _ = evidence(generation, "new-" + str(i), benchmark="robocasa" if i < 3 else "libero")
        link(assets, bridge, manifest)
    # A version without a frozen benchmark is not re-resolved for filtering.
    _, unfrozen, _ = legacy(dataset_assets_bridge_services, "unfrozen")
    app = FastAPI()
    mount_data_assets_api(app, assets)
    with TestClient(app) as client:
        first = client.get("/api/data-assets?benchmark_id=robocasa&page_size=2").json()
        second = client.get("/api/data-assets?benchmark_id=robocasa&page_size=2&page=2").json()
        assert first["total"] == second["total"] == 3 and first["pages"] == second["pages"] == 2
        assert len(first["items"]) == 2 and len(second["items"]) == 1
        rows = first["items"] + second["items"]
        assert len({row["id"] for row in rows}) == 3 and unfrozen["asset_id"] not in {row["id"] for row in rows}
        for row in rows:
            assert row["latest_version"]["descriptor"]["scope"]["benchmark_id"] == "robocasa"
        assert client.get("/api/data-assets?benchmark_id=robocasa&page_size=2&page=3").json()["items"] == []
        browsed = client.get("/api/data-assets/browse?benchmark_id=robocasa&page_size=10").json()
        assert unfrozen["id"] not in {item["latest_version"]["id"] for item in browsed["items"]}


@pytest.mark.parametrize(("device", "method"), [("keyboard_mouse", "HUMAN_TELEOPERATION"),
                                                 ("external", "EXTERNAL_DEVICE_INPUT"), (None, None)])
def test_capture_method_survives_asset_binding(dataset_assets_bridge_services, device, method):
    generation, assets, bridge = dataset_assets_bridge_services
    browser = AssetBrowser(assets)
    manifest = published(generation, "capture-demo")
    manifest.update(generation_id=None, quality_origin="native_teleoperation", device=device)
    manifest.pop("sha256")
    manifest["sha256"] = digest(manifest)
    atomic_json(generation.dataset_directory(manifest["id"]) / "manifest.json", manifest)
    assert generation.dataset_view(manifest["id"]).get("trajectory_method") == method
    assert browser.read(dataset_id=manifest["id"])["datasets"][0].get("trajectory_method") == method
    version = link(assets, bridge, manifest)
    assert version["descriptor"]["process"]["kind"] == "DIRECT_IMPORT"
    assert version.get("trajectory_method") == method
    assert browser.read(dataset_id=manifest["id"])["items"][0]["latest_version"].get("trajectory_method") == method
    assert read_manifest(generation.dataset_directory(manifest["id"])) == manifest


def test_new_binding_freezes_verified_benchmark_and_parent(dataset_assets_bridge_services):
    generation, assets, bridge = dataset_assets_bridge_services
    source, _, _ = evidence(generation, "parent")
    parent = link(assets, bridge, source)
    child_manifest, _, _ = evidence(generation, "child", source=source)
    child = link(assets, bridge, child_manifest)
    assert child["descriptor"]["scope"]["benchmark_id"] == "robocasa"
    assert child["trajectory_method"] == generation.dataset_view("child")["trajectory_method"] == "SCRIPT_PLANNER"
    assert child["descriptor"]["process"]["parent_version_ids"] == [parent["id"]]
    assert child["resolved_parent_versions"][0]["version_id"] == parent["id"]
    assert child["resolved_parent_versions"][0]["status"] == "verified"
    assert assets.references(parent["id"])["items"] == [{"kind": "DERIVED_VERSION", "id": child["id"]}]


@pytest.mark.parametrize("relation", ["source", "retry"])
def test_legacy_parent_projection_protects_archive_and_dataset_deletion(dataset_assets_bridge_services, relation):
    generation, assets, bridge = dataset_assets_bridge_services
    parent_manifest, parent, _ = legacy(dataset_assets_bridge_services, "parent")
    manifest, old_child, _ = legacy(dataset_assets_bridge_services, "child", **{relation: parent_manifest})
    child = assets.version(old_child["id"])
    resolved = child["resolved_parent_versions"]
    assert len(resolved) == 1
    assert resolved[0]["relation"] == ("source_dataset" if relation == "source" else "retry_parent")
    assert resolved[0]["version_id"] == parent["id"] and resolved[0]["identity_verified"]
    assert child["descriptor"] == old_child["descriptor"]
    assert child["descriptor_sha256"] == old_child["descriptor_sha256"]
    assert assets.references(parent["id"])["items"] == [{"kind": "DERIVED_VERSION", "id": child["id"]}]
    assert bridge.deletion_references(parent_manifest["id"]) == [{"kind": "data_asset_derived_version", "id": child["id"]}]
    with pytest.raises(HTTPException, match="引用"):
        assets.archive(parent["id"], {"archived": True})
    assets.archive(child["id"], {"archived": True})
    assets.archive(parent["id"], {"archived": True})
    with pytest.raises(HTTPException, match="父版本"):
        assets.archive(child["id"], {"archived": False})
    assets.archive(parent["id"], {"archived": False})
    assert not assets.archive(child["id"], {"archived": False})["archived"]
    assert read_manifest(generation.dataset_directory(manifest["id"])) == manifest


def test_unbound_parent_becomes_resolved_when_explicitly_linked(dataset_assets_bridge_services):
    generation, assets, bridge = dataset_assets_bridge_services
    parent_manifest, _, _ = evidence(generation, "parent")
    _, child, _ = legacy(dataset_assets_bridge_services, "child", source=parent_manifest)
    unresolved = assets.version(child["id"])["resolved_parent_versions"][0]
    assert unresolved["status"] == "unbound" and unresolved["version_id"] is None
    assert assets.repository.db.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 1
    parent = link(assets, bridge, parent_manifest)
    resolved = assets.version(child["id"])["resolved_parent_versions"][0]
    assert resolved["status"] == "verified" and resolved["version_id"] == parent["id"]
    assert assets.version(child["id"])["descriptor"] == child["descriptor"]


@pytest.mark.parametrize("damage", ["plan", "child_manifest", "parent_arrays", "parent_manifest"])
def test_corrupt_evidence_does_not_claim_verified_relations(dataset_assets_bridge_services, damage):
    generation, assets, _ = dataset_assets_bridge_services
    parent_manifest, parent, _ = legacy(dataset_assets_bridge_services, "parent")
    child_manifest, child, plan = legacy(dataset_assets_bridge_services, "child", source=parent_manifest)
    if damage == "plan":
        generation._resource("plans", plan["id"]).write_text("{}")
    elif damage == "child_manifest":
        (generation.dataset_directory(child_manifest["id"]) / "manifest.json").write_text("{}")
    elif damage == "parent_arrays":
        (generation.dataset_directory(parent_manifest["id"]) / "episodes/episode-one.npz").write_bytes(b"changed")
    else:
        (generation.dataset_directory(parent_manifest["id"]) / "manifest.json").write_text("{}")
    current = assets.version(child["id"])
    relation = current["resolved_parent_versions"][0]
    if damage == "parent_arrays":
        assert relation["status"] == "verified"  # frozen lineage identity only
        assert relation["file_check_scope"] == "LAST_RECORDED_CHECK"
    else:
        assert relation["status"] in {"conflict", "unavailable"}
    assert current["descriptor"] == child["descriptor"]
    if damage in {"plan", "child_manifest"}:
        assert current["resolved_scope"]["benchmark_id"] is None
        assert current["resolved_scope"]["status"] == "unresolved"
        assert "trajectory_method" not in current
    if damage == "parent_arrays":
        assert relation["identity_verified"]
        with pytest.raises(HTTPException, match="引用"):
            assets.archive(parent["id"], {"archived": True})


def test_unknown_benchmark_not_guessed_and_official_publication_is_unchanged(dataset_assets_bridge_services):
    _, assets, _ = dataset_assets_bridge_services
    _, child, _ = legacy(dataset_assets_bridge_services, "unknown", benchmark="invented-new-benchmark")
    assert assets.version(child["id"])["resolved_scope"]["benchmark_id"] is None
    assert assets.list_assets(benchmark_id="invented-new-benchmark")["total"] == 0
    source = assets.sources()["items"][0]
    official = assets.register({"name": "official", "official_source_id": source["id"]})["latest_version"]
    assert official["resolved_scope"]["status"] == "declared"
    assert official["descriptor"]["publication"]["kind"] == "OFFICIAL_RELEASE"
    assert official["resolved_scope"]["benchmark_id"] == source["benchmark_id"]
