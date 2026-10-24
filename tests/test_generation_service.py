import copy
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.generation import service as module
from local_platform.generation.api import mount_generation_api
from local_platform.generation.dataset import (atomic_json, export_dataset, read_manifest,
    read_episode, publish_dataset, write_episode)
from local_platform.generation.service import GenerationService, TERMINAL
from local_platform.server import Manager


@pytest.fixture
def setup(tmp_path, monkeypatch):
    recipe = {"id": "unit-script", "benchmark_id": "unit", "task_id": "unit-task", "backend_id": "unit-backend",
              "method": "SCRIPT_PLANNER", "provider": "test_provider", "release": "test.v1", "available": True,
              "robot_id": "unit-robot", "control_mode": "joint_position", "identity_sha256": "identity-one",
              "execution": {"python": sys.executable, "python_version": sys.version.split()[0], "versions": {}}}
    class FakeManager:
        directory = tmp_path / "data"
        compute_lock = threading.Lock()
        terminate = staticmethod(Manager.terminate)
    recipes = [recipe]
    worker = tmp_path / "worker.py"
    worker.write_text('''import argparse,json,time,sys
from pathlib import Path
import numpy as np
from local_platform.generation.dataset import write_episode,atomic_json
p=argparse.ArgumentParser(); p.add_argument('--spec'); p.add_argument('--output-dir'); args=p.parse_args()
out=Path(args.output_dir); spec=json.loads(Path(args.spec).read_text()); req=spec['request']; done=spec['resume']['completed_indices']
reports=[]; accepted=spec['resume']['accepted_episodes']
for index in range(req['max_candidates']):
 if index in done: continue
 if accepted>=req['target_episodes']: break
 candidate_id='candidate-'+format(index,'06d')
 arrays={'obs__rgb':np.zeros((3,4,4,3),np.uint8),'obs__qpos':np.zeros((3,2),np.float32),'command__joint_position':np.ones((2,2),np.float32),'rewards':np.array([0.,1.]),'terminated':np.array([False,True]),'truncated':np.array([False,False]),'sim_time_ns':np.array([0,10,20],np.int64)}
 meta={'task_id':'unit-task','profile':{'command_fields':{'command__joint_position':{'units':'rad'}}},'provenance':{'backend_id':'unit-backend','robot_id':'unit-robot','control_mode':'joint_position'},'quality':{'accepted':True,'native_success':True}}
 path=write_episode(out,candidate_id,arrays,meta)
 report={'candidate_id':candidate_id,'index':index,'seed':req['seed']+index,'status':'accepted','episode_path':path}
 reports.append(report); accepted+=1
 print(json.dumps(dict(report,type='candidate')),flush=True)
 if req['seed']==100 and index==0: time.sleep(30)
 if req['seed']==101 and index==0: sys.exit(1)
 if req['seed']==102 and index==0: sys.exit(0)
atomic_json(out/'provider-result.json',{'candidates':reports})
''')
    monkeypatch.setattr(module, "WORKER_SCRIPT", worker)
    service = GenerationService(FakeManager(), lambda: {"items": copy.deepcopy(recipes), "coverage": []})
    service.start()
    app = FastAPI()
    mount_generation_api(app, service)
    with TestClient(app) as client:
        yield service, client, recipes
    service.close()


def plan(client, **changes):
    response = client.post("/api/generation-plans", json={"recipe_id": "unit-script", **changes})
    assert response.status_code == 201, response.text
    return response.json()


def submit(client, p, key=None):
    return client.post("/api/generations", json={"plan_id": p["id"]}, headers={"Idempotency-Key": key} if key else {})


def wait(service, job_id, predicate=None):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        value = service.job(job_id)
        if predicate(value) if predicate else value["status"] in TERMINAL:
            return value
        time.sleep(.025)
    raise AssertionError(value)


@pytest.mark.parametrize("length,status", [("garbage", 400), ("-1", 400), (str(512 * 1024 * 1024 + 1), 413)])
def test_import_rejects_invalid_content_length_before_upload(setup, length, status):
    service, client, _ = setup
    response = client.post("/api/datasets/import", content=b"not-a-zip",
                           headers={"Content-Type": "application/zip", "Content-Length": length})
    assert response.status_code == status, response.text
    assert not (service.root / "uploads").exists()


def test_generation_publishes_independent_training_dataset_and_idempotency(setup):
    service, client, _ = setup
    p = plan(client, target_episodes=2)
    first = submit(client, p, "once")
    assert first.status_code == 202
    job_id = first.json()["id"]
    assert submit(client, p, "once").json()["id"] == job_id
    job = wait(service, job_id)
    assert job["status"] == "succeeded", job
    assert job["accepted_episodes"] == 2
    dataset = client.get("/api/datasets/" + job["dataset_id"]).json()
    assert dataset["status"] == "READY" and dataset["native_success_verified"]
    assert service.dataset_directory(dataset["id"]).parent == service.datasets
    assert client.get("/api/datasets/" + dataset["id"] + "/download").status_code == 200
    assert client.get("/api/generations/" + job_id + "/logs").json()["lines"]
    assert submit(client, p).status_code == 409


def test_capability_and_frozen_identity_block_before_gpu(setup):
    service, client, recipes = setup
    recipes[0]["available"] = False
    recipes[0]["reason"] = "not natively validated"
    blocked = plan(client)
    assert blocked["status"] == "BLOCKED"
    assert submit(client, blocked).status_code == 409
    recipes[0]["available"] = True
    ready = plan(client)
    recipes[0]["identity_sha256"] = "changed-thresholds"
    assert submit(client, ready).status_code == 409
    assert service.list_jobs()["items"] == []


def test_partial_and_explicit_retry_resume_candidates(setup):
    service, client, _ = setup
    p = plan(client, target_episodes=2, seed=101)
    first = submit(client, p).json()
    partial = wait(service, first["id"])
    assert partial["status"] == "partial" and partial["accepted_episodes"] == 1
    assert partial["stopped_reason"] == "worker_error"
    retry = client.post("/api/generations/" + first["id"] + "/retry", headers={"Idempotency-Key": "retry"})
    assert retry.status_code == 202, retry.text
    finished = wait(service, retry.json()["id"])
    assert finished["status"] == "succeeded", finished
    assert finished["lineage_id"] == first["id"] and finished["retry_of"] == first["id"]
    manifest = service.dataset(finished["dataset_id"])
    assert [v["candidate_id"] for v in manifest["episodes"]] == ["candidate-000000", "candidate-000001"]
    # The fixture intentionally emits byte-identical trajectories for both seeds;
    # content identity also prevents them becoming separate split families.
    assert len({v["source_family_id"] for v in manifest["episodes"]}) == 1
    assert manifest["parent_dataset_id"] == partial["dataset_id"]


def test_supervisor_enforces_total_episode_budget_before_acceptance(setup):
    service, client, _ = setup
    p = plan(client, target_episodes=2, max_bytes=3500)
    job = wait(service, submit(client, p).json()["id"])
    assert job["status"] == "partial", job
    assert job["accepted_episodes"] == 1 and job["rejected_candidates"] == 1
    assert service._candidates(job["id"])[-1]["reason"] == "byte_budget"
    assert service.dataset(job["dataset_id"])["size_bytes"] <= 3500


def test_cancel_preserves_candidate_boundary_and_releases_compute(setup):
    service, client, _ = setup
    first = submit(client, plan(client, target_episodes=2, seed=100)).json()
    wait(service, first["id"], lambda job: job["accepted_episodes"] == 1)
    assert client.post("/api/generations/" + first["id"] + "/cancel").json()["status"] == "cancelled"
    deadline = time.monotonic() + 10
    while service.processes and time.monotonic() < deadline:
        time.sleep(.025)
    assert not service.processes
    assert service.job(first["id"])["stopped_reason"] == "user_cancelled"
    retried = client.post("/api/generations/" + first["id"] + "/retry").json()
    assert wait(service, retried["id"])["status"] == "succeeded"


def test_missing_final_report_is_not_a_successful_job(setup):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client, seed=102)).json()["id"])
    assert job["status"] == "partial" and job["stopped_reason"] == "worker_report_missing"
    assert service.dataset(job["dataset_id"])["accepted_episodes"] == 1


def test_cancel_retry_waits_for_pending_candidate_and_publication(setup, monkeypatch):
    service, client, _ = setup
    pending, release = threading.Event(), threading.Event()
    record_candidate = service._candidate

    def delayed_candidate(job_id, report):
        if not pending.is_set():
            pending.set()
            assert release.wait(timeout=10)
        return record_candidate(job_id, report)

    monkeypatch.setattr(service, "_candidate", delayed_candidate)
    first = submit(client, plan(client, target_episodes=2, seed=100)).json()
    try:
        assert pending.wait(timeout=5)
        assert client.post("/api/generations/" + first["id"] + "/cancel").status_code == 200
        rejected = client.post("/api/generations/" + first["id"] + "/retry")
        assert rejected.status_code == 409, rejected.text
        assert len(service.list_jobs()["items"]) == 1
    finally:
        release.set()
    deadline = time.monotonic() + 10
    while first["id"] in service.processes and time.monotonic() < deadline:
        time.sleep(.025)
    assert first["id"] not in service.processes
    settled = service.job(first["id"])
    assert settled["accepted_episodes"] == 1 and settled["dataset_id"]
    retry = client.post("/api/generations/" + first["id"] + "/retry")
    assert retry.status_code == 202, retry.text
    finished = wait(service, retry.json()["id"])
    assert finished["status"] == "succeeded" and finished["accepted_episodes"] == 2
    assert [entry["index"] for entry in service._candidates(finished["id"])] == [0, 1]


def test_restart_never_implicitly_repeats_job(setup):
    service, client, _ = setup
    service.manager.compute_lock.acquire()
    first = submit(client, plan(client)).json()
    service.close()
    service.manager.compute_lock.release()
    assert service.job(first["id"])["status"] == "interrupted"
    service.start()
    time.sleep(.05)
    assert service.job(first["id"])["status"] == "interrupted"


def test_restart_recovers_already_published_dataset_without_replay(setup):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()["id"])
    dataset_id = job["dataset_id"]
    service.close()
    # Simulate crash between atomic dataset rename and terminal job write.
    service._update(job["id"], status="running", dataset_id=None, finished_at=None)
    service.start()
    recovered = service.job(job["id"])
    assert recovered["status"] == "succeeded"
    assert recovered["dataset_id"] == dataset_id
    assert recovered["stopped_reason"] == "recovered_atomic_publication"
    assert len(service.list_datasets()["items"]) == 1


def test_augmentation_requires_compatible_complete_source_fields(setup):
    service, client, recipes = setup
    generated = wait(service, submit(client, plan(client)).json()["id"])
    augmentation = dict(recipes[0], id="unit-augment", method="DEMO_AUGMENT", source_required_fields=["state__object_pose"])
    recipes.append(augmentation)
    response = client.post("/api/generation-plans", json={"recipe_id": "unit-augment", "source_dataset_id": generated["dataset_id"]})
    assert response.status_code == 201
    assert response.json()["status"] == "BLOCKED"
    assert any("state__object_pose" in reason for reason in response.json()["reasons"])
    augmentation["source_required_fields"] = ["command__joint_position"]
    augmentation["backend_id"] = "other-engine"
    response = client.post("/api/generation-plans", json={"recipe_id": "unit-augment", "source_dataset_id": generated["dataset_id"]})
    assert any("SAME_BINDING" in reason for reason in response.json()["reasons"])


@pytest.fixture
def portable_source(setup, tmp_path):
    service, client, recipes = setup
    recipe = dict(recipes[0], id="unit-portable-augment", provider="portable_mujoco", method="DEMO_AUGMENT")
    recipes.append(recipe)
    arrays = {"command__ee_target_world_m": np.zeros((2, 3)), "state__tcp_position_m": np.zeros((3, 3)),
              "state__cube_position_m": np.zeros((3, 3)), "obs__joint_position_rad": np.zeros((3, 7)),
              "rewards": np.ones(2), "terminated": np.array([False, True]), "truncated": np.zeros(2, bool),
              "sim_time_ns": np.array([0, 10, 20], np.int64)}
    metadata = {"task_id": recipe["task_id"], "profile": {"robot_id": recipe["robot_id"]},
                "provenance": {"backend_id": recipe["backend_id"], "robot_id": recipe["robot_id"],
                               "control_mode": recipe["control_mode"],
                               "scene": {"cube_position_m": [0., 0., .1], "reference_yaw_rad": 0.}},
                "quality": {"accepted": True, "native_success": True}, "source_family_id": "source-one"}
    relative = write_episode(tmp_path / "source", "source-episode", arrays, metadata)
    published = publish_dataset(tmp_path / "source", service.datasets,
                                {"id": "portable-source", "created_at": "2026", "status": "READY", "task_id": recipe["task_id"]}, [relative])
    metadata, arrays = read_episode(service.dataset_directory(published["id"]), relative)
    return service, client, recipe, metadata, arrays


def test_portable_augmentation_source_contract_can_freeze_before_execution(portable_source):
    service, client, recipe, _, _ = portable_source
    response = client.post("/api/generation-plans", json={"recipe_id": recipe["id"], "source_dataset_id": "portable-source"})
    assert response.status_code == 201 and response.json()["status"] == "READY", response.text
    assert service.list_jobs()["items"] == []


@pytest.mark.parametrize("invalid,reason", [
    ("profile_robot", "profile.robot_id"), ("success_false", "quality.native_success"),
    ("success_number", "quality.native_success"), ("scene_missing", "provenance.scene"),
    ("cube_short", "cube_position_m"), ("cube_nan", "cube_position_m"),
    ("yaw_missing", "reference_yaw_rad"), ("yaw_infinite", "reference_yaw_rad"),
    ("yaw_bool", "reference_yaw_rad"), ("command__ee_target_world_m", "command__ee_target_world_m"),
    ("state__tcp_position_m", "state__tcp_position_m"), ("state__cube_position_m", "state__cube_position_m"),
    ("obs__joint_position_rad", "obs__joint_position_rad"),
])
def test_portable_augmentation_blocks_incompatible_source_before_compute(portable_source, monkeypatch, invalid, reason):
    service, client, recipe, metadata, arrays = portable_source
    if invalid == "profile_robot": metadata["profile"]["robot_id"] = "other-robot"
    elif invalid == "success_false": metadata["quality"]["native_success"] = False
    elif invalid == "success_number": metadata["quality"]["native_success"] = 1
    elif invalid == "scene_missing": metadata["provenance"].pop("scene")
    elif invalid == "cube_short": metadata["provenance"]["scene"]["cube_position_m"] = [0., 0.]
    elif invalid == "cube_nan": metadata["provenance"]["scene"]["cube_position_m"][0] = float("nan")
    elif invalid == "yaw_missing": metadata["provenance"]["scene"].pop("reference_yaw_rad")
    elif invalid == "yaw_infinite": metadata["provenance"]["scene"]["reference_yaw_rad"] = float("inf")
    elif invalid == "yaw_bool": metadata["provenance"]["scene"]["reference_yaw_rad"] = True
    else: arrays[invalid] = arrays[invalid][:, :-1]
    # Isolate plan admission from the already-tested archive/array integrity reader.
    monkeypatch.setattr(module, "iter_episodes", lambda directory: iter([(metadata, arrays)]))
    response = client.post("/api/generation-plans", json={"recipe_id": recipe["id"], "source_dataset_id": "portable-source"})
    assert response.status_code == 201, response.text
    frozen = response.json()
    assert frozen["status"] == "BLOCKED" and any(reason in entry for entry in frozen["reasons"])
    assert submit(client, frozen).status_code == 409
    assert service.list_jobs()["items"] == [] and not service.processes


def test_import_subprocess_and_quality_claim_are_explicit(setup, monkeypatch):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()["id"])
    archive = service.download(job["dataset_id"])
    # Native worker fixture is replaced only for import; actual bounded parser runs.
    monkeypatch.setattr(module, "WORKER_SCRIPT", Path(module.__file__).with_name("worker.py"))
    response = client.post("/api/datasets/import", content=archive.read_bytes(), headers={"Content-Type": "application/zip"})
    assert response.status_code == 201, response.text
    imported = response.json()
    assert imported["format_verified"] is True
    assert imported["native_success_verified"] is False
    assert imported["id"] != job["dataset_id"]
    assert imported["episodes"][0]["source_family_id"] == service.dataset(job["dataset_id"])["episodes"][0]["source_family_id"]
    response = client.post("/api/datasets/import", content=b"not a zip", headers={"Content-Type": "application/zip"})
    assert response.status_code == 422


def test_import_cannot_change_episode_name_to_cross_split(setup, monkeypatch, tmp_path):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()["id"])
    original = service.dataset(job["dataset_id"])
    metadata, arrays = read_episode(service.dataset_directory(original["id"]), original["episodes"][0]["path"])
    metadata.update(split="DEV", source_family_id="forged-family")
    forged_raw = tmp_path / "forged"
    relative = write_episode(forged_raw, "renamed-episode", arrays, metadata)
    manifest = publish_dataset(forged_raw, tmp_path / "datasets", {"id": "renamed-dataset", "status": "READY", "created_at": "2026", "task_id": "unit-task"}, [relative])
    archive = export_dataset(tmp_path / "datasets" / manifest["id"], tmp_path / "forged.zip")
    monkeypatch.setattr(module, "WORKER_SCRIPT", Path(module.__file__).with_name("worker.py"))
    response = client.post("/api/datasets/import", content=archive.read_bytes(), headers={"Content-Type": "application/zip"})
    assert response.status_code == 409, response.text
    assert len(service.list_datasets()["items"]) == 1
