"""Control-plane/failure tests using explicitly fabricated sample evidence."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace

from fastapi import HTTPException
import numpy as np
from pydantic import ValidationError
import pytest

from local_platform.generation.dataset import digest, write_episode
from local_platform.generation.models import GenerationRequest
from local_platform.generation.service import GenerationService
from local_platform.resource_generation.bindings import ResourceGenerationBindings, RECIPE_ID, source_family
from local_platform.resource_generation.leases import ResourceInputLeases
from local_platform.resources.service import reference
from local_platform.server import Manager
from test_composed_tasks_api import application, make_scene, make_task, sample


@pytest.fixture
def setup(tmp_path):
    with application(tmp_path) as (client, resources, files, tasks):
        scene, _ = make_scene(client, native_robot=True)
        task = make_task(client, scene, max_steps=10)
        saved = sample(client, task, 2**63-1)
        instance = saved["instance"]
        bindings = ResourceGenerationBindings(tasks, tmp_path)
        recipe = {"id": RECIPE_ID, "task_id": RECIPE_ID, "provider": "composed_panda_push",
            "release": "v1", "method": "EXPERT_SCRIPT", "available": True,
            "execution": {"python": sys.executable, "versions": {},
                "resource_inputs_root": str(bindings.leases.directory),
                "composed_runtime_identity": saved["native_validation"]["runtime_identity"]}}
        recipe["identity_sha256"] = digest(recipe)
        bindings.recipe = lambda: deepcopy(recipe)
        manager = SimpleNamespace(directory=tmp_path, compute_lock=threading.Lock(), terminate=Manager.terminate)
        service = GenerationService(manager, lambda: [])
        service.resource_bindings = bindings
        yield service, bindings, client, resources, files, tasks, task, instance, recipe
        service.close()


def plan(setup, **changes):
    service, _, _, _, _, _, _, instance, _ = setup
    return service.create_plan({"recipe_id": RECIPE_ID, "resource_instances": [reference(instance)],
        "max_candidates": 1, "max_steps": 10, **changes})


def candidate(service, p, job, *, index=0, status="accepted", seed=None, provenance_changes=None):
    item = p["resource_binding"]["instances"][index]
    report = {"index": index, "candidate_id": f"candidate-{index:06d}", "status": status,
        "seed": item["instance"]["data"]["seed"] if seed is None else seed}
    if status == "accepted":
        arrays = {"obs__joint_position_rad": np.zeros((3, 7)), "state__object_position_m": np.zeros((3, 3)),
            "command__joint_position_targets": np.ones((2, 7)), "rewards": np.array([0., 1.]),
            "terminated": np.array([False, True]), "truncated": np.array([False, False]),
            "sim_time_ns": np.array([0, 10, 20], dtype=np.int64)}
        provenance = {"resource_binding_identity_sha256": p["resource_binding"]["identity_sha256"],
            "resource_instance_version_id": item["instance"]["version_id"],
            "resource_snapshot_sha256": item["snapshot"]["sha256"], "source_family_id": item["source_family_id"],
            **(provenance_changes or {})}
        metadata = {"task_id": p["recipe"]["task_id"], "profile": {"robot_id": "panda", "control_mode": "joint_position"},
            "provenance": provenance, "quality": {"accepted": True, "native_success": True},
            "source_family_id": item["source_family_id"]}
        report["episode_path"] = write_episode(service._job_dir(job["id"]), report["candidate_id"], arrays, metadata)
    else:
        report["reason"] = "time_limit" if status == "rejected" else "native_error"
    return report


def test_request_requires_unique_bounded_instance_references(setup):
    ref = reference(setup[7])
    for values in ([ref, ref], [{**ref, "kind": "task"}], [dict(ref, version_id="ver_"+str(i)) for i in range(17)]):
        with pytest.raises(ValidationError):
            GenerationRequest(recipe_id=RECIPE_ID, resource_instances=values)
    p = plan(setup, seed=1)
    assert p["request"]["seed"] == 1
    assert p["resource_binding"]["instances"][0]["snapshot"]["seed"] == 2**63-1
    assert setup[1].eligible_instances()["items"][0]["seed_text"] == str(2**63-1)


def test_unknown_or_nonresource_provider_cannot_accept_instances(setup):
    service = setup[0]
    service.recipe_resolver = lambda _: {"id": "old", "provider": "old", "available": True}
    with pytest.raises(HTTPException) as caught:
        service.create_plan({"recipe_id": "old", "resource_instances": [reference(setup[7])]})
    assert caught.value.status_code == 422


def test_freeze_rejects_duplicate_physical_inputs_or_different_task(setup):
    service, _, client, _, _, _, task, first, _ = setup
    second = sample(client, task, 17)["instance"]
    # Different instance IDs and seed labels do not create distinct physics.
    with pytest.raises(HTTPException) as caught:
        plan(setup, resource_instances=[reference(first), reference(second)], max_candidates=2)
    assert "重复" in caught.value.detail
    other = sample(client, make_task(client), 1)["instance"]
    with pytest.raises(HTTPException) as caught:
        plan(setup, resource_instances=[reference(first), reference(other)], max_candidates=2)
    assert "同一固定任务" in caught.value.detail
    with pytest.raises(HTTPException):
        plan(setup, max_candidates=2)
    with pytest.raises(HTTPException):
        plan(setup, max_steps=11)


def test_family_ignores_resource_aliases_but_not_physical_state(setup):
    item = plan(setup)["resource_binding"]["instances"][0]
    alias = deepcopy(item)
    for node in alias["nodes"]:
        node["asset"]["resource_id"] = "res_alias"
        node["asset"]["version_id"] = "ver_alias"
    alias["instance"]["version_id"] = "ver_other"
    alias["snapshot"]["seed"] = 3
    alias["snapshot"]["runtime_identity_sha256"] = "9"*64
    assert source_family(alias) == source_family(item)
    alias["snapshot"]["values"][1] += .01
    assert source_family(alias) != source_family(item)


def test_qualified_copy_runtime_drift_missing_file_and_pin_fail_closed(setup):
    service, bindings, _, resources, files, _, _, instance, recipe = setup
    copied = resources.copy(instance["resource_id"], "Unqualified copy")
    with pytest.raises(HTTPException):
        plan(setup, resource_instances=[reference(copied)])
    p = plan(setup)
    with bindings.repo.transaction():
        bindings.repo.unpin("generation_plan", p["id"])
    with pytest.raises(HTTPException) as caught:
        service.submit(p["id"])
    assert "保护引用" in caught.value.detail
    bindings.pin_plan(p)
    recipe["execution"]["composed_runtime_identity"]["sha256"] = "0"*64
    with pytest.raises(HTTPException):
        service.submit(p["id"])
    recipe["execution"] = deepcopy(p["execution"])
    file = p["resource_binding"]["files"][0]
    (files.root / file["sha256"]).write_bytes(b"corrupt")
    with pytest.raises(HTTPException):
        service.submit(p["id"])


def test_plan_archive_releases_only_its_pin_and_blocks_reuse(setup):
    service, bindings, *_ = setup
    p = plan(setup)
    job = service.submit(p["id"])
    with pytest.raises(HTTPException):
        service.archive_plan(p["id"])
    service._update(job["id"], status="failed")
    assert service.archive_plan(p["id"])["archived"]
    with pytest.raises(HTTPException):
        service.retry(job["id"])
    rows = bindings.repo.db.execute("SELECT owner_kind FROM resource_external_references WHERE owner_id IN (?,?)",
        (p["id"], job["id"])).fetchall()
    assert {row[0] for row in rows} == {"generation_job"}


def test_staging_uses_verified_files_inherited_lock_and_cleanup_ledger(setup):
    service, bindings, _, _, _, tasks, *_ = setup
    p = plan(setup)
    job = service.submit(p["id"])
    with bindings.prepare(p, job["id"]) as lease:
        directory = Path(lease["directory"])
        file = p["resource_binding"]["files"][0]
        assert (directory / file["path"]).stat().st_size == file["size_bytes"]
        assert not (directory / file["path"]).stat().st_mode & 0o222
        child = subprocess.Popen([sys.executable, "-c", "import time;time.sleep(20)"],
            pass_fds=lease["pass_fds"], start_new_session=True)
        try:
            other = ResourceInputLeases(tasks, service.manager.directory)
            with other._gate():
                row = bindings.repo.db.execute("SELECT document FROM asset_inspections WHERE id=?", ("rgin-"+job["id"],)).fetchone()
                assert json.loads(row[0])["status"] == "running"
                assert directory.exists()
        finally:
            Manager.terminate(child)
    assert not directory.parent.exists()
    record = bindings.repo.db.execute("SELECT document FROM asset_inspection_cleanup WHERE report_id=?", ("rgin-"+job["id"],)).fetchone()
    cleanup = json.loads(record[0])
    assert cleanup["status"] == "completed"
    assert any(file.get("retained_blob_sha256") for file in cleanup["files"])


def test_failure_staging_is_cleaned_and_report_durable(setup):
    service, bindings, *_ = setup
    p = plan(setup)
    job = service.submit(p["id"])
    with pytest.raises(RuntimeError):
        with bindings.prepare(p, job["id"]) as lease:
            raise RuntimeError("worker start failed")
    assert not Path(lease["directory"]).parent.exists()
    row = bindings.repo.db.execute("SELECT document FROM asset_inspections WHERE id=?", ("rgin-"+job["id"],)).fetchone()
    report = json.loads(row[0])
    assert report["status"] == "failed" and report["staging_cleanup"]["status"] == "completed"


def test_candidate_identity_success_publication_and_split_reuse(setup):
    service, bindings, client, _, _, _, task, *_ = setup
    p = plan(setup)
    job = service.submit(p["id"])
    with pytest.raises(ValueError, match="seed"):
        service._candidate(job["id"], candidate(service, p, job, status="rejected", seed=42))
    report = candidate(service, p, job)
    service._candidate(job["id"], report)
    published = service._publish_job(job["id"], p)
    assert published["status"] == "READY" and published["accepted_episodes"] == 1
    family = p["resource_binding"]["instances"][0]["source_family_id"]
    assert published["episodes"][0]["source_family_id"] == family
    assert service._families()[family] == "TRAIN"
    alternate = sample(client, task, 3)["instance"]
    with pytest.raises(HTTPException):
        plan(setup, resource_instances=[reference(alternate)], split="DEV")
    service._update(job["id"], status="failed", dataset_id=published["id"])
    retried = service.retry(job["id"])
    assert retried["accepted_episodes"] == 1
    assert service._candidates(retried["id"])[0]["seed"] == 2**63-1


@pytest.mark.parametrize("status", ["rejected", "error"])
def test_completed_failure_and_native_error_never_publish_success(setup, status):
    service = setup[0]
    p = plan(setup)
    job = service.submit(p["id"])
    service._candidate(job["id"], candidate(service, p, job, status=status))
    manifest = service._publish_job(job["id"], p)
    assert manifest["status"] == "REJECTED" and not manifest["native_success_verified"]
    assert manifest["episodes"] == []
    assert service._candidates(job["id"])[0]["status"] == status


def test_changed_provenance_cannot_publish_even_if_quality_claims_success(setup):
    service = setup[0]
    p = plan(setup)
    job = service.submit(p["id"])
    report = candidate(service, p, job, provenance_changes={"resource_snapshot_sha256": "0"*64})
    with pytest.raises(ValueError, match="provenance"):
        service._candidate(job["id"], report)
    assert not service._candidates(job["id"])


def test_restart_recovers_publication_and_asset_link_without_regeneration(setup):
    service, bindings, *_ = setup
    p = plan(setup)
    job = service.submit(p["id"])
    service._candidate(job["id"], candidate(service, p, job))
    published = service._publish_job(job["id"], p)
    class Assets:
        def ensure_published(self, manifest):
            assert manifest["sha256"] == published["sha256"]
            return {"status": "LINKED", "dataset_id": manifest["id"]}
    service.dataset_assets = Assets()
    service.start()
    restored = service.job(job["id"])
    assert restored["status"] == "succeeded"
    assert restored["stopped_reason"] == "recovered_atomic_publication"
    assert restored["data_asset_binding"]["status"] == "LINKED"
    assert not list(bindings.leases.directory.glob("request-*"))


def test_failed_asset_registration_keeps_published_bytes_for_idempotent_retry(setup):
    service = setup[0]
    p = plan(setup)
    job = service.submit(p["id"])
    service._candidate(job["id"], candidate(service, p, job))
    class Assets:
        available = False
        def reserve_families(self, families):
            pass
        def ensure_published(self, manifest):
            if not self.available:
                raise RuntimeError("registry temporarily unavailable")
            return {"status": "LINKED", "dataset_id": manifest["id"]}
    assets = Assets()
    service.dataset_assets = assets
    published = service._publish_job(job["id"], p)
    assert service.job(job["id"])["data_asset_registration_error"]
    assets.available = True
    assert service.dataset(published["id"])["sha256"] == published["sha256"]
    assert service.job(job["id"])["data_asset_binding"]["status"] == "LINKED"
