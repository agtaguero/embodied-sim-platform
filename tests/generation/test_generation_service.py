import copy
import io
import json
import sys
import threading
import time

import numpy as np
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.generation_control import service as module
from local_platform.generation_control.api import mount_generation_api
from local_platform.data_assets.dataset import atomic_json, export_dataset, read_episode, publish_dataset, write_episode
from local_platform.generation_control.service import GenerationService, TERMINAL
from local_platform.runs.manager import Manager


@pytest.fixture
def setup(tmp_path, monkeypatch, execution_capacity):
    recipe = {"id": "unit-script", "benchmark_id": "unit", "task_id": "unit-task", "backend_id": "unit-backend",
              "method": "SCRIPT_PLANNER", "provider": "test_provider", "release": "test.v1", "available": True,
              "robot_id": "unit-robot", "control_mode": "joint_position", "identity_sha256": "identity-one",
              "execution": {"python": sys.executable, "python_version": sys.version.split()[0], "versions": {}}}
    class FakeManager:
        directory = tmp_path / "data"
        compute_lock = execution_capacity
        terminate = staticmethod(Manager.terminate)
    recipes = [recipe]
    worker = tmp_path / "worker.py"
    worker.write_text('''import argparse,json,time,sys
from pathlib import Path
import numpy as np
from local_platform.data_assets.dataset import write_episode,atomic_json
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
    monkeypatch.setattr(module, "provider_resource_mode", lambda provider: "cpu_shared")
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
        if predicate(value) if predicate else (value["status"] in TERMINAL and job_id not in service.executing):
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


def test_slow_selected_recipe_check_leaves_job_list_responsive(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    service, client, recipes = setup
    entered, release = threading.Event(), threading.Event()

    def resolve(recipe_id):
        entered.set()
        assert release.wait(5)
        return recipes[0]

    monkeypatch.setattr(service, "recipe_resolver", resolve)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(plan, client)
        try:
            assert entered.wait(2)
            assert pool.submit(service.list_jobs).result(timeout=1)["items"] == []
        finally:
            release.set()
        assert pending.result()["status"] == "READY"


def test_archive_during_slow_submit_prevents_dispatch_and_keeps_jobs_readable(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    service, client, recipes = setup
    frozen = plan(client)
    entered, release = threading.Event(), threading.Event()

    def resolve(recipe_id):
        entered.set()
        assert release.wait(5)
        return recipes[0]

    monkeypatch.setattr(service, "recipe_resolver", resolve)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(submit, client, frozen)
        try:
            assert entered.wait(2)
            assert pool.submit(service.list_jobs).result(timeout=1)["items"] == []
            pool.submit(service.archive_plan, frozen["id"]).result(timeout=1)
        finally:
            release.set()
        response = pending.result()
    assert response.status_code == 409
    assert "已归档" in response.json()["detail"]
    assert service.list_jobs()["items"] == []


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


def test_generation_http_replay_is_scoped_to_operation_and_plan(setup):
    service, client, _ = setup
    key = {"Idempotency-Key": "one-user-action"}
    request = {"recipe_id": "unit-script", "seed": 12}
    saved = client.post("/api/generation-plans", json=request, headers=key)
    assert saved.status_code == 201
    plan_id = saved.json()["id"]
    other_request = {**request, "seed": 13}
    conflict = client.post("/api/generation-plans", json=other_request, headers=key)
    assert conflict.status_code == 409 and "幂等键" in conflict.json()["detail"]
    other_id = client.post("/api/generation-plans", json=other_request).json()["id"]
    submitted = client.post("/api/generations", json={"plan_id": plan_id}, headers=key)
    assert submitted.status_code == 202, submitted.text
    job_id = submitted.json()["id"]
    assert wait(service, job_id)["status"] == "succeeded"
    with TestClient(client.app) as reloaded:
        assert reloaded.get(f"/api/generation-plans/{plan_id}").json()["id"] == plan_id
        job = reloaded.get(f"/api/generations/{job_id}").json()
        assert (job["id"], job["plan_id"], job["accepted_episodes"]) == (job_id, plan_id, 1)
        assert reloaded.post("/api/generations", json={"plan_id": plan_id}, headers=key).json()["id"] == job_id
        conflict = reloaded.post("/api/generations", json={"plan_id": other_id}, headers=key)
        assert conflict.status_code == 409 and "幂等键" in conflict.json()["detail"]
        url = f"/api/generations/{job_id}/logs"
        logs = reloaded.get(url).json()
        assert logs["lines"] and reloaded.get(url, params={"cursor": logs["cursor"]}).json()["lines"] == []
        assert len(reloaded.get("/api/generations").json()["items"]) == 1


@pytest.mark.parametrize("ending", [b"", b"\n"])
def test_file_log_tail_reads_only_the_suffix_and_handles_split_utf8(ending):
    assert module._log_tail(io.BytesIO(), 2) == []
    class SuffixOnly(io.BytesIO):
        def read(self, size):
            assert self.tell() > 0
            return super().read(size)

    last = [json.dumps({"cursor": i, "message": "日志🌍" * 5000}, ensure_ascii=False).encode() for i in (2, 3)]
    stream = SuffixOnly(b"earlier\n" * 50000 + b"\n".join(last) + ending)
    assert module._log_tail(stream, 2) == last
    assert module._log_tail(io.BytesIO(last[0] + ending), 2) == last[:1]


def test_generation_log_tail_preserves_forward_cursor(setup):
    service, client, _ = setup
    job_id = submit(client, plan(client)).json()["id"]
    assert wait(service, job_id)["status"] == "succeeded"
    url = f"/api/generations/{job_id}/logs"
    for index in range(2001):
        service.log(job_id, f"line {index}")
    first = client.get(url).json()
    assert len(first["lines"]) == first["cursor"] == 2000
    tail = client.get(url, params={"tail": 2}).json()
    assert [row["message"] for row in tail["lines"]] == ["line 1999", "line 2000"]
    assert tail["cursor"] == tail["lines"][-1]["cursor"] > first["cursor"]
    assert client.get(url, params={"cursor": first["cursor"]}).json()["lines"][-2:] == tail["lines"]
    after = client.get(url, params={"tail": 2, "cursor": tail["cursor"] - 1}).json()
    assert after["lines"] == tail["lines"][-1:]
    assert client.get(url, params={"tail": 2, "cursor": tail["cursor"]}).json() == {
        "lines": [], "cursor": tail["cursor"]}
    for invalid in (0, 2001):
        assert client.get(url, params={"tail": invalid}).status_code == 422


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
    while (service.processes or service.executing) and time.monotonic() < deadline:
        time.sleep(.025)
    assert not service.processes and not service.executing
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
    while (first["id"] in service.processes or first["id"] in service.executing) and time.monotonic() < deadline:
        time.sleep(.025)
    assert first["id"] not in service.processes and first["id"] not in service.executing
    settled = service.job(first["id"])
    assert settled["accepted_episodes"] == 1 and settled["dataset_id"]
    retry = client.post("/api/generations/" + first["id"] + "/retry")
    assert retry.status_code == 202, retry.text
    finished = wait(service, retry.json()["id"])
    assert finished["status"] == "succeeded" and finished["accepted_episodes"] == 2
    assert [entry["index"] for entry in service._candidates(finished["id"])] == [0, 1]


def test_restart_never_implicitly_repeats_job(setup):
    service, client, _ = setup
    with service.manager.compute_lock.claim("test", "restart-blocker", timeout=0):
        first = submit(client, plan(client)).json()
        service.close()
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
    assert recovered["recovery_reason"] == "recovered_atomic_publication"
    assert recovered["stopped_reason"] == "completed"
    assert len(service.list_datasets()["items"]) == 1


@pytest.mark.parametrize("seed,reason", [(101, "worker_error"), (102, "worker_report_missing")])
def test_restart_preserves_worker_failure_after_atomic_publication(setup, seed, reason):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client, seed=seed)).json()["id"])
    assert job["status"] == "partial"
    assert service.dataset(job["dataset_id"])["status"] == "READY"
    service.close()
    service._update(job["id"], status="running", dataset_id=None, error=None)
    service.start()
    recovered = service.job(job["id"])
    assert recovered["status"] == "partial"
    assert recovered["stopped_reason"] == reason
    assert recovered["error"] == job["error"]
    assert recovered["dataset_id"] == job["dataset_id"]


@pytest.mark.parametrize("change", ["missing", "wrong_plan", "wrong_counts", "truncated"])
def test_restart_cannot_infer_execution_success_from_ready_dataset(setup, change):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()["id"])
    service.close()
    path = service._job_dir(job["id"]) / "completion.json"
    if change == "missing":
        path.unlink()
    elif change == "truncated":
        path.write_text('{"plan_sha256":')
    else:
        value = json.loads(path.read_text())
        if change == "wrong_plan":
            value["plan_sha256"] = "wrong"
        else:
            value["counts"]["accepted_episodes"] += 1
        atomic_json(path, value)
    service._update(job["id"], status="running", dataset_id=None)
    service.start()
    recovered = service.job(job["id"])
    assert recovered["status"] == "interrupted"
    assert recovered["stopped_reason"] == "completion_unverified"
    assert recovered["dataset_id"] == job["dataset_id"]
    assert len(service.list_datasets()["items"]) == 1


def test_import_reports_asset_binding_failure_and_explicitly_relinks_without_reimport(setup, monkeypatch):
    from fastapi import HTTPException
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()["id"])
    archive = service.download(job["dataset_id"])
    monkeypatch.setattr(module, "WORKER_SCRIPT", module.ROOT / "local_platform/generation/worker.py")

    class Assets:
        failing = True
        reserve_families = staticmethod(lambda _: None)

        def ensure_published(self, manifest):
            if self.failing:
                raise HTTPException(409, "asset association unavailable")
            return {"version_id": "version-one", "dataset_id": manifest["id"]}

    assets = Assets()
    service.dataset_assets = assets
    response = client.post("/api/datasets/import", content=archive.read_bytes(),
                           headers={"Content-Type": "application/zip"})
    assert response.status_code == 201, response.text
    imported = response.json()
    assert imported["data_asset_registration_error"] == "asset association unavailable"
    assert imported["data_asset_binding"] is None
    dataset_id = imported["id"]
    original_bytes = (service.dataset_directory(dataset_id) / "manifest.json").read_bytes()
    listed = next(value for value in client.get("/api/datasets").json()["items"] if value["id"] == dataset_id)
    assert listed["data_asset_registration_error"] == imported["data_asset_registration_error"]
    assets.failing = False
    # Display GETs preserve the last recorded error; explicit registration retries.
    assert client.get("/api/datasets/" + dataset_id).json()["data_asset_registration_error"] == imported["data_asset_registration_error"]
    service._link_dataset(service.dataset(dataset_id))
    repaired = client.get("/api/datasets/" + dataset_id).json()
    assert repaired["data_asset_registration_error"] is None
    assert repaired["data_asset_binding"]["version_id"] == "version-one"
    assert (service.dataset_directory(dataset_id) / "manifest.json").read_bytes() == original_bytes
    assert len(service.list_datasets()["items"]) == 2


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


def test_import_subprocess_and_quality_claim_are_explicit(setup, monkeypatch):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()["id"])
    archive = service.download(job["dataset_id"])
    # Native worker fixture is replaced only for import; actual bounded parser runs.
    monkeypatch.setattr(module, "WORKER_SCRIPT", module.ROOT / "local_platform/generation/worker.py")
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
    monkeypatch.setattr(module, "WORKER_SCRIPT", module.ROOT / "local_platform/generation/worker.py")
    response = client.post("/api/datasets/import", content=archive.read_bytes(), headers={"Content-Type": "application/zip"})
    assert response.status_code == 409, response.text
    assert len(service.list_datasets()["items"]) == 1


def test_retired_resource_input_cannot_create_or_publish_generation(setup):
    service, client, recipes = setup
    response = client.post('/api/generation-plans', json={
        'recipe_id': recipes[0]['id'], 'resource_instances': []})
    assert response.status_code == 422
    response = client.post('/api/generation-plans', json={'recipe_id': 'custom.composed_panda_push_v1'})
    assert response.status_code == 404
    with pytest.raises(ValueError, match='已退役'):
        service._publish_job('unused', {'resource_binding': {'instances': ['old']}})
    assert service.list_jobs()['items'] == []


def test_archive_plan_retains_history_and_blocks_new_submission(setup):
    service, client, _ = setup
    from types import SimpleNamespace
    released = []
    service.dataset_assets = SimpleNamespace(release_archived_plan_references=released.append)
    frozen = plan(client)
    response = client.delete('/api/generation-plans/' + frozen['id'])
    assert response.status_code == 200 and response.json()['archived']
    assert released == [frozen['id']]
    assert client.get('/api/generation-plans/' + frozen['id']).json() == frozen
    assert submit(client, frozen).status_code == 409


def test_native_validation_executes_ready_dependencies_without_admitting_production(setup):
    service, client, recipes = setup
    recipes[0].update(available=False, reason='no current evidence', dependencies_ready=True, dependency_reason='')
    assert plan(client)['status'] == 'BLOCKED'
    validation = plan(client, purpose='NATIVE_VALIDATION')
    assert validation['status'] == 'READY'
    result = submit(client, validation)
    assert result.status_code == 202, result.text
    job = wait(service, result.json()['id'])
    assert job['status'] == 'succeeded' and job['purpose'] == 'NATIVE_VALIDATION'
    assert service.dataset(job['dataset_id'])['purpose'] == 'NATIVE_VALIDATION'
    assert not service.catalog()['items'][0]['available']
    assert plan(client)['status'] == 'BLOCKED'  # Generation alone is not admission evidence.


@pytest.mark.parametrize('dependencies_ready', [False, None])
def test_native_validation_requires_explicit_dependency_readiness(setup, dependencies_ready):
    service, client, recipes = setup
    recipes[0].update(available=False, validation_status='dependencies_checked',
                      dependencies_ready=dependencies_ready, dependency_reason='official source missing')
    validation = plan(client, purpose='NATIVE_VALIDATION')
    assert validation['status'] == 'BLOCKED'
    assert 'official source missing' in validation['reasons']
    assert submit(client, validation).status_code == 409
    assert service.list_jobs()['items'] == []


@pytest.mark.parametrize('change', ['dependencies', 'identity', 'code'])
def test_native_validation_rechecks_dependencies_identity_and_code_at_submission(setup, monkeypatch, change):
    service, client, recipes = setup
    recipes[0].update(available=False, dependencies_ready=True)
    validation = plan(client, purpose='NATIVE_VALIDATION')
    assert validation['status'] == 'READY'
    if change == 'dependencies':
        recipes[0].update(dependencies_ready=False, dependency_reason='asset changed')
    elif change == 'identity':
        recipes[0]['identity_sha256'] = 'changed'
    else:
        monkeypatch.setattr(module, 'code_identity', lambda: 'new-code')
    assert submit(client, validation).status_code == 409
    assert service.list_jobs()['items'] == []


def test_validation_purpose_is_validated_and_part_of_idempotency(setup):
    _, client, recipes = setup
    recipes[0]['dependencies_ready'] = True
    assert client.post('/api/generation-plans', json={'recipe_id':'unit-script','purpose':'BYPASS'}).status_code == 422
    args = {'recipe_id':'unit-script'}
    headers = {'Idempotency-Key':'purpose-bound'}
    first = client.post('/api/generation-plans', json=args, headers=headers)
    assert first.status_code == 201 and first.json()['request']['purpose'] == 'DATASET'
    assert client.post('/api/generation-plans', json={**args,'purpose':'NATIVE_VALIDATION'}, headers=headers).status_code == 409


@pytest.mark.parametrize('damage', ['missing_npz', 'corrupt_npz', 'corrupt_manifest', 'null_manifest'])
def test_start_isolates_damaged_publication_and_recovers_other_jobs(setup, damage):
    service, client, _ = setup
    jobs = [wait(service, submit(client, plan(client, seed=seed)).json()['id']) for seed in (7, 8)]
    service.close()
    broken = service.dataset_directory(jobs[0]['dataset_id'])
    if damage in {'corrupt_manifest', 'null_manifest'}:
        (broken / 'manifest.json').write_text('null' if damage == 'null_manifest' else '{broken')
    else:
        path = next(broken.rglob('*.npz'))
        path.unlink() if damage == 'missing_npz' else path.write_bytes(b'corrupt evidence')
    evidence = {str(p.relative_to(broken)): p.read_bytes() for p in broken.rglob('*') if p.is_file()}
    for job in jobs:
        service._update(job['id'], status='running', dataset_id=None, finished_at=None)
    service.start()
    failed, recovered = [service.job(job['id']) for job in jobs]
    assert failed['status'] == 'failed' and failed['stopped_reason'] == 'recovery_failed'
    assert failed['recovery_reason'] == 'published_dataset_unreadable'
    assert recovered['status'] == 'succeeded' and recovered['dataset_id'] == jobs[1]['dataset_id']
    assert service.thread.is_alive()
    assert {str(p.relative_to(broken)): p.read_bytes() for p in broken.rglob('*') if p.is_file()} == evidence


def test_import_preserves_cross_instance_family_and_hashes_archive_once(setup, monkeypatch, tmp_path):
    from types import SimpleNamespace
    from fastapi import HTTPException
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()['id'])
    original = service.dataset(job['dataset_id'])
    metadata, arrays = read_episode(service.dataset_directory(original['id']), original['episodes'][0]['path'])
    metadata = {k: v for k, v in metadata.items() if k not in {'sha256', 'schema_version', 'array_file', 'array_sha256', 'size_bytes', 'arrays', 'T', 'uncompressed_bytes', 'candidate_id'}}
    monkeypatch.setattr(module, 'WORKER_SCRIPT', module.ROOT / 'local_platform/generation/worker.py')
    receiver = GenerationService(SimpleNamespace(directory=tmp_path/'receiver', compute_lock=service.manager.compute_lock), lambda: [])
    calls = []
    real_digest = module.file_digest
    monkeypatch.setattr(module, 'file_digest', lambda path: (calls.append(path), real_digest(path))[1])

    def archive(name, values, split='TRAIN', family='mimicgen-original-pool'):
        raw = tmp_path/name
        paths = []
        for index, value in enumerate(values):
            changed = dict(arrays, obs__qpos=np.full_like(arrays['obs__qpos'], value))
            paths.append(write_episode(raw, f'candidate-{index:06d}', changed,
                                       dict(metadata, source_family_id=family, split=split)))
        published = publish_dataset(raw, tmp_path/'foreign', {'id': name, 'status': 'READY', 'created_at': '2026', 'task_id': 'unit-task'}, paths)
        return export_dataset(tmp_path/'foreign'/published['id'], tmp_path/(name+'.zip'))

    source = archive('foreign-train', [1., 2.])
    imported = receiver.import_archive(source)
    assert calls == [source]
    assert {e['source_family_id'] for e in imported['episodes']} == {'mimicgen-original-pool'}
    for entry in imported['episodes']:
        meta, _ = read_episode(receiver.dataset_directory(imported['id']), entry['path'])
        assert meta['provenance']['import_origin_sha256'] == imported['source_archive_sha256'] == real_digest(source)
    for name, values, family in [('related-dev', [3.], 'mimicgen-original-pool'), ('renamed-dev', [1.], 'renamed-family')]:
        with pytest.raises(HTTPException) as error:
            receiver.import_archive(archive(name, values, 'DEV', family))
        assert error.value.status_code == 409
    assert len(receiver.list_datasets()['items']) == 1


def test_linked_dataset_polling_does_not_repeat_integrity_scan(setup, monkeypatch):
    from types import SimpleNamespace
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()['id'])
    calls = []
    service.dataset_assets = SimpleNamespace(ensure_published=lambda manifest: (calls.append(manifest['id']), {'version_id': 'version-one'})[1])
    service._link_dataset(service.dataset(job['dataset_id']))
    for _ in range(4):
        assert service.dataset_view(job['dataset_id'])['data_asset_binding']['version_id'] == 'version-one'
    assert calls == [job['dataset_id']]


def test_completion_preserves_committed_cancellation(setup):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()['id'])
    service._update(job['id'], status='cancelled', stopped_reason='user_cancelled', error='cancel reason')
    status = service._finish_job(job['id'], service.dataset(job['dataset_id']),
                                {'interrupted': False, 'worker_returncode': 0, 'error': None, 'stopped_reason': 'completed'})
    assert status == 'cancelled'
    assert service.job(job['id'])['stopped_reason'] == 'user_cancelled'
    assert service.job(job['id'])['error'] == 'cancel reason'


def test_completion_reads_and_updates_under_same_lock(setup, monkeypatch):
    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()['id'])
    service._update(job['id'], status='running')
    entered, release, acquired = threading.Event(), threading.Event(), threading.Event()
    original = service._completion_status
    def delayed(*args):
        entered.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(service, '_completion_status', delayed)
    manifest = service.dataset(job['dataset_id'])
    errors = []
    def finish():
        try:
            service._finish_job(job['id'], manifest, {'interrupted': False, 'worker_returncode': 0, 'error': None, 'stopped_reason': 'completed'})
        except BaseException as exc:
            errors.append(exc)
    def contender():
        with service.lock:
            acquired.set()
    thread = threading.Thread(target=finish)
    other = threading.Thread(target=contender)
    thread.start()
    try:
        assert entered.wait(5)
        other.start()
        assert not acquired.wait(.1)
    finally:
        release.set(); thread.join(5); other.join(5)
    assert not errors and acquired.is_set()


def test_inherited_lease_release_retries_without_blocking_control_lock(setup):
    from local_platform.execution_capacity import InheritedLeaseBusy
    service, _, _ = setup
    entered, release = threading.Event(), threading.Event()
    calls = []
    class Lease:
        def release(self, *, outcome):
            calls.append(outcome)
            if not release.is_set():
                entered.set()
                raise InheritedLeaseBusy('helper still alive')
    # Keep the actual dispatcher cleanup helper running until the inherited FD closes.
    service._job_dir('cleanup-test').mkdir(parents=True)
    thread = threading.Thread(target=service._release_capacity, args=('cleanup-test', Lease(), 'completed'))
    thread.start()
    try:
        assert entered.wait(3)
        assert service.lock.acquire(timeout=1)
        service.lock.release()
    finally:
        release.set(); thread.join(3)
    assert not thread.is_alive() and len(calls) >= 2 and set(calls) == {'completed'}


def test_streamed_import_writes_every_chunk_in_order(setup, monkeypatch):
    from local_platform.generation_control import api as generation_api
    service, client, _ = setup
    monkeypatch.setattr(generation_api, "UPLOAD_WRITE_BYTES", 7)
    received = []
    monkeypatch.setattr(service, "import_archive", lambda path, key: received.append(path.read_bytes()) or {"id": "captured"})
    chunks = [bytes([index]) * (index + 1) for index in range(40)]
    response = client.post("/api/datasets/import", content=iter(chunks), headers={"Content-Type": "application/zip"})
    assert response.status_code == 201, response.text
    assert received == [b"".join(chunks)]
    assert not list((service.root / "uploads").iterdir())


def test_close_releases_every_lease_even_when_one_helper_still_holds_its_own(setup):
    from local_platform.execution_capacity import InheritedLeaseBusy
    service, _, _ = setup
    released = []

    class Lease:
        def __init__(self, name, busy):
            self.name, self.busy = name, busy

        def release(self, *, outcome):
            if self.busy:
                self.busy = False
                raise InheritedLeaseBusy('helper still alive')
            released.append((self.name, outcome))

    for name in ('held', 'free'):
        service._job_dir(name).mkdir(parents=True)
    service.capacity_leases.update({'held': Lease('held', True), 'free': Lease('free', False)})
    with pytest.raises(InheritedLeaseBusy):
        service.close()
    assert released == [('free', 'interrupted')]
    assert set(service.capacity_leases) == {'held'} and service.threads == []
    service.close()
    assert released == [('free', 'interrupted'), ('held', 'interrupted')] and not service.capacity_leases


def test_source_options_filter_page_cache_and_recheck_changed_manifests(setup, monkeypatch):
    from local_platform.data_assets.dataset import DATASET_SCHEMA
    from local_platform.native.content import digest

    service, client, _ = setup
    def write(name, task, split):
        manifest = dict(schema_version=DATASET_SCHEMA, id=name, task_id=task, split=split, status='READY',
                        created_at=name, accepted_episodes=1, episodes=[{}], execution={'private': 'details'})
        directory = service.datasets / name
        directory.mkdir(exist_ok=True)
        atomic_json(directory / 'manifest.json', dict(manifest, sha256=digest(manifest)))
    for name, task, split in [('a', 'pick', 'TRAIN'), ('b', 'pick', 'DEV'), ('c', 'pick', 'TEST'), ('d', 'other', 'TRAIN')]:
        write(name, task, split)
    reads = []
    original = module.read_manifest
    def read(path):
        reads.append(path.name)
        return original(path)
    monkeypatch.setattr(module, 'read_manifest', read)
    path = '/api/generation-source-datasets?task_id=pick&page_size=1'
    page = client.get(path).json()
    assert page == {'items': [dict(id='b', task_id='pick', split='DEV', accepted_episodes=1, created_at='b')],
                    'pages': 2, 'invalid_dataset_ids': []}
    assert client.get(path + '&page=2').json()['items'][0]['id'] == 'a'
    assert len(reads) == 4
    write('b', 'other', 'DEV')
    assert client.get(path).json()['pages'] == 1
    assert len(reads) == 5


def test_sync_import_replays_after_publication_and_across_concurrent_requests(setup, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path

    service, client, _ = setup
    job = wait(service, submit(client, plan(client)).json()["id"])
    archive = service.download(job["dataset_id"]).read_bytes()
    monkeypatch.setattr(module, "WORKER_SCRIPT", module.ROOT / "local_platform/generation/worker.py")
    headers = {"Content-Type": "application/zip", "Prefer": "respond-async", "Idempotency-Key": "repeat-sync"}
    write = service.records.write

    def lost_receipt(path, value):
        if Path(path).parent.name == "keys":
            raise OSError("simulated interruption after publication")
        return write(path, value)

    with monkeypatch.context() as crash:
        crash.setattr(service.records, "write", lost_receipt)
        assert client.post("/api/datasets/import", content=archive, headers=headers).status_code == 422
    ids = {item["id"] for item in service.list_datasets()["items"]} - {job["dataset_id"]}
    assert len(ids) == 1
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: client.post("/api/datasets/import", content=archive, headers=headers), range(2)))
    assert [r.status_code for r in responses] == [201, 201]
    assert {r.json()["id"] for r in responses} == ids
    assert client.post("/api/datasets/import", content=archive + b"changed", headers=headers).status_code == 409
    assert len(service.list_datasets()["items"]) == 2


def test_cluster_sync_import_retries_fresh_work_for_the_same_logical_dataset(setup, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from local_platform.cluster_execution.runner import RemoteWorkerRunner

    service, _, _ = setup
    profile = SimpleNamespace(handlers=())
    cluster = SimpleNamespace(executor=SimpleNamespace(configuration=SimpleNamespace(artifact_backend="s3")),
                              profile_for=lambda *args, **kwargs: profile)
    monkeypatch.setattr(service.manager, "cluster_execution", cluster, raising=False)
    calls = []
    archive = tmp_path / "input.zip"
    def run(_runner, scope, attempt, handler, invocation, **kwargs):
        logical = invocation["request"]["import_id"]
        calls.append((scope, attempt, logical, kwargs["inputs"]["archive.zip"].read_bytes()))
        if len(calls) == 1:
            raise RuntimeError("worker temporarily unavailable")
        return SimpleNamespace(handle=SimpleNamespace(cleanup_inputs=lambda: None), close=lambda: None)
    monkeypatch.setattr(RemoteWorkerRunner, "run", run)
    monkeypatch.setattr(service, "publish_import", lambda *_: {"id":service._import_dataset_id(calls[-1][2])})
    archive.write_bytes(b"initial")
    with pytest.raises(RuntimeError, match="temporarily unavailable"):
        service.import_archive(archive, "retry")
    archive.write_bytes(b"corrected")
    assert service.import_archive(archive, "retry")["id"] == service._import_dataset_id(calls[0][2])
    assert calls[0][2] == calls[1][2] and calls[0][1] != calls[1][1]
    assert [c[3] for c in calls] == [b"initial", b"corrected"]
    from concurrent.futures import ThreadPoolExecutor
    def different_key():
        with service.records.import_key("ab" + "2" * 62):
            return True
    with ThreadPoolExecutor() as pool, service.records.import_key("ab" + "1" * 62):
        assert pool.submit(different_key).result(timeout=2)
    for number in range(512):
        with service.records.import_key(format(number, "064x")):
            pass
    assert len(list((service.root / "keys").glob("*.lock"))) <= 256
