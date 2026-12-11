"""Local orchestration fixtures, not evidence of native expert/model quality."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import sys
import threading
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import numpy as np
import pytest

from local_platform.data_assets.service import DataAssetService
from local_platform.data_assets.published import PublishedDatasetAssets
from local_platform.data_assets.dataset import atomic_json, write_episode
from local_platform.native.content import digest
from local_platform.generation_batches.api import mount_generation_batches_api
from local_platform.generation_batches.controls import BatchMutationGate, ControlledGenerationService
from local_platform.generation_batches.service import BatchService
from local_platform.resources.repository import ResourceRepository
from local_platform.runs.manager import Manager


@pytest.fixture
def env(tmp_path):
    manager = Manager(tmp_path)
    manager.compute_lock.start()
    manager.compute_lock.configure(1, [])
    gate = BatchMutationGate()
    recipe = {"id": "unit-script", "benchmark_id": "unit", "task_id": "unit-task", "backend_id": "unit-backend",
        "method": "SCRIPT_PLANNER", "provider": "test_provider", "release": "test.v1", "available": True,
        "robot_id": "unit-robot", "control_mode": "joint_position", "identity_sha256": "identity-one",
        "execution": {"python": sys.executable, "python_version": sys.version.split()[0], "versions": {}}}
    recipes = [recipe]
    generation = ControlledGenerationService(manager, lambda: {"items": deepcopy(recipes)}, batch_gate=gate)
    resources = ResourceRepository(tmp_path)
    assets = DataAssetService(tmp_path)
    published = PublishedDatasetAssets(assets, generation)
    published.start()
    service = BatchService(manager, generation, assets, published, resources, gate)
    service.start(background=False)
    app = FastAPI()
    mount_generation_batches_api(app, service)
    value = SimpleNamespace(manager=manager, gate=gate, gen=generation, resources=resources, assets=assets,
        published=published, service=service, recipes=recipes, client=TestClient(app))
    yield value
    value.service.close()
    generation.close()
    resources.close()
    assets.close()
    manager.compute_lock.close()
    manager.store.db.close()


def plan(env, **changes):
    return env.gen.create_plan({"recipe_id": "unit-script", "max_bytes": 1024*1024, "max_candidates": 3, **changes})


def ref(plan, kind="generation"):
    return {"kind": kind, "plan_id": plan["id"], "expected_sha256": plan["sha256" if kind == "generation" else "plan_sha256"]}


def batch(env, plans, **changes):
    return env.service.create({"name": "unit batch", "members": plans, **changes})


def test_default_batch_parallelism_tracks_current_pool_without_fixed_single_job_cap(env):
    env.manager.compute_lock.configure(2, [])
    members = [ref(plan(env, seed=seed)) for seed in (1, 2, 3)]
    value = batch(env, members)
    assert value["budgets"]["max_inflight"] is None
    env.service.action(value["id"], "start")
    env.service.tick(value["id"])
    assert len(env.gen.list_jobs()["items"]) == 2


def test_explicit_batch_parallelism_remains_an_upper_bound(env):
    env.manager.compute_lock.configure(4, [])
    value = batch(env, [ref(plan(env, seed=seed)) for seed in (1, 2)], max_inflight=1)
    env.service.action(value["id"], "start")
    env.service.tick(value["id"])
    assert len(env.gen.list_jobs()["items"]) == 1


def complete(env, job_id, *, status="succeeded", count=1, family="shared-family"):
    p = env.gen.plan(env.gen.job(job_id)["plan_id"])
    for index in range(count):
        if any(candidate["index"] == index for candidate in env.gen._candidates(job_id)):
            continue
        arrays = {"obs__qpos": np.zeros((3, 2)), "command__joint_position": np.ones((2, 2)),
            "rewards": np.array([0., 1.]), "terminated": np.array([False, True]), "truncated": np.array([False, False]),
            "sim_time_ns": np.array([0, 10, 20], dtype=np.int64)}
        metadata = {"task_id": "unit-task", "profile": {"command_fields": {"command__joint_position": {"units": "rad"}}},
            "provenance": {"backend_id": "unit-backend", "robot_id": "unit-robot", "control_mode": "joint_position"},
            "quality": {"accepted": True, "native_success": True}, "source_family_id": family}
        path = write_episode(env.gen._job_dir(job_id), f"candidate-{index:06d}", arrays, metadata)
        env.gen._candidate(job_id, {"candidate_id": f"candidate-{index:06d}", "index": index,
            "seed": p["request"]["seed"]+index, "status": "accepted", "episode_path": path})
    manifest = env.gen._publish_job(job_id, p)
    env.gen._update(job_id, status=status, dataset_id=manifest["id"], stopped_reason="fixture")
    return manifest


def test_metadata_options_preview_and_sha_gate_do_not_load_catalog(env, monkeypatch):
    p = plan(env)
    monkeypatch.setattr(env.gen, "catalog", lambda: pytest.fail("metadata must not refresh a catalog"))
    monkeypatch.setattr(env.manager.models, "evaluation_binding", lambda *_: pytest.fail("metadata must not load model weights"))
    rows = env.client.get("/api/generation-batches/options").json()
    assert rows["total"] == 1 and rows["items"][0]["expected_sha256"] == p["sha256"]
    request = {"name": "preview", "members": [ref(p)]}
    assert env.client.post("/api/generation-batches/preview", json=request).json()["status"] == "READY"
    assert env.service.list()["total"] == 0
    request["members"][0]["expected_sha256"] = "f"*64
    assert env.client.post("/api/generation-batches/preview", json=request).json()["status"] == "BLOCKED"
    assert env.client.post("/api/generation-batches", json=request).status_code == 409


def test_option_listing_reads_job_ledger_once_and_rechecks_next_request(env, monkeypatch):
    plans = [plan(env, seed=index) for index in range(12)]
    env.gen.submit(plans[0]["id"])
    original = env.gen.list_jobs
    reads = []

    def counted():
        reads.append(True)
        return original()

    monkeypatch.setattr(env.gen, "list_jobs", counted)
    response = env.client.get("/api/generation-batches/options?page_size=100")
    assert response.status_code == 200
    rows = {row["plan_id"]: row for row in response.json()["items"]}
    assert len(reads) == 1
    assert not rows[plans[0]["id"]]["available"]
    assert all(rows[p["id"]]["available"] for p in plans[1:])

    env.gen.submit(plans[1]["id"])
    reads.clear()
    response = env.client.get("/api/generation-batches/options?page_size=100")
    assert response.status_code == 200 and len(reads) == 1
    rows = {row["plan_id"]: row for row in response.json()["items"]}
    assert not rows[plans[1]["id"]]["available"]

    # A formerly available row is not authorization after a new submission.
    env.gen.submit(plans[2]["id"])
    request = {"name": "stale selection", "members": [ref(plans[2])]}
    assert env.client.post("/api/generation-batches/preview", json=request).json()["status"] == "BLOCKED"
    assert env.client.post("/api/generation-batches", json=request).status_code == 409


def test_option_listing_preserves_unavailable_rows_when_job_ledger_is_corrupt(env):
    p = plan(env)
    broken = env.gen.root / "jobs" / "broken.json"
    broken.write_text("{")
    try:
        response = env.client.get("/api/generation-batches/options")
        assert response.status_code == 200
        row = response.json()["items"][0]
        assert row["plan_id"] == p["id"] and not row["available"]
        assert row["reasons"]
    finally:
        broken.unlink()


def test_option_search_and_paging_only_inspect_visible_plans(env, monkeypatch):
    plans = sorted((plan(env, seed=index)["id"] for index in range(9)))
    inspected = []
    inspect = env.service.adapters.inspect

    def track(kind, identifier, **kwargs):
        inspected.append(identifier)
        return inspect(kind, identifier, **kwargs)

    monkeypatch.setattr(env.service.adapters, "inspect", track)
    for query in ("", "UNIT-TASK", "expert"):
        inspected.clear()
        result = env.client.get("/api/generation-batches/options", params={
            "page": 2, "page_size": 3, "q": query}).json()
        assert result["total"] == 9 and inspected == plans[3:6]
        assert [row["plan_id"] for row in result["items"]] == inspected
    env.gen.archive_plan(plans[3])
    assert not env.service.options(page=2, page_size=3, q="unit-task")["items"][0]["available"]
    assert env.service.options(q="missing")["total"] == 0


def test_create_claim_and_duplicate_start_are_idempotent_under_concurrency(env):
    p = plan(env)
    request = {"name": "one", "members": [ref(p)]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        values = list(pool.map(lambda _: env.service.create(request, "same-create"), range(2)))
    identifier = values[0]["id"]
    assert values[1]["id"] == identifier
    with pytest.raises(HTTPException): env.gen.submit(p["id"])
    with pytest.raises(HTTPException): env.gen.archive_plan(p["id"])
    with pytest.raises(HTTPException): batch(env, [ref(p)])
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: env.service.action(identifier, "start", "same-start"), range(2)))
    env.service.tick(identifier); env.service.tick(identifier)
    assert len(env.gen.list_jobs()["items"]) == 1
    assert env.service.get(identifier)["usage"]["dispatches"] == 1
    assert env.service.get(identifier)["epoch"] == 1


def test_claim_submit_race_has_one_owner_and_never_two_jobs(env):
    p = plan(env)
    barrier = threading.Barrier(2)
    def claim():
        barrier.wait()
        try: return ("batch", batch(env, [ref(p)]))
        except HTTPException as exc: return ("blocked", exc.status_code)
    def submit():
        barrier.wait()
        try: return ("job", env.gen.submit(p["id"]))
        except HTTPException as exc: return ("blocked", exc.status_code)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(claim), pool.submit(submit)
        values = [first.result(), second.result()]
    assert sum(kind == "blocked" for kind, _ in values) == 1
    assert len(env.gen.list_jobs()["items"]) <= 1


def test_lost_submit_response_and_restart_keep_intent_budget_and_job(env, monkeypatch):
    b = batch(env, [ref(plan(env))])
    env.service.action(b["id"], "start")
    original = env.gen.submit
    def lose(*args, **kwargs):
        original(*args, **kwargs)
        raise OSError("lost response")
    monkeypatch.setattr(env.gen, "submit", lose)
    first = env.service.tick(b["id"])
    assert first["members"][0]["status"] == "ATTENTION"
    env.service.close()
    env.service = BatchService(env.manager, env.gen, env.assets, env.published, env.resources, env.gate)
    env.service.start(background=False)
    second = env.service.tick(b["id"])
    assert second["members"][0]["current_job_id"] == env.gen.list_jobs()["items"][0]["id"]
    assert second["usage"] == first["usage"] and len(env.gen.list_jobs()["items"]) == 1


def test_cancel_waits_for_process_and_capacity_then_reads_late_publication(env):
    b = batch(env, [ref(plan(env)), ref(plan(env, seed=88))])
    env.service.action(b["id"], "start")
    running = env.service.tick(b["id"])
    job_id = running["members"][0]["current_job_id"]
    env.gen.executing.add(job_id)
    lease = env.manager.compute_lock.claim("generation", job_id, "exclusive")
    env.service.action(b["id"], "cancel")
    first = env.service.tick(b["id"])
    assert first["status"] == "CANCELLING" and not first["members"][0]["settled"]
    assert len(env.gen.list_jobs()["items"]) == 1
    with pytest.raises(HTTPException): env.service.action(b["id"], "archive")
    complete(env, job_id, status="cancelled")
    env.gen.executing.remove(job_id)
    assert env.service.tick(b["id"])["status"] == "CANCELLING"
    lease.release("cancelled")
    final = env.service.tick(b["id"])
    assert final["status"] == "CANCELLED" and final["members"][0]["accepted_episodes"] == 1
    assert final["totals"]["by_unit"][0]["produced"] == 1
    assert final["members"][1]["current_job_id"] is None


def test_retry_counts_latest_lineage_once_and_never_refunds_reservations(env):
    p = plan(env, target_episodes=2)
    b = batch(env, [ref(p)], max_dispatches=2, max_reserved_output_bytes=2*p["request"]["max_bytes"])
    env.service.action(b["id"], "start")
    first = env.service.tick(b["id"])["members"][0]["current_job_id"]
    complete(env, first, status="partial")
    assert env.service.tick(b["id"])["status"] == "PARTIAL"
    env.service.action(b["id"], "resume", "resume-one")
    second = env.service.tick(b["id"])["members"][0]["current_job_id"]
    assert second != first and len(env.gen._candidates(second)) == 1
    complete(env, second, count=2)
    done = env.service.tick(b["id"])
    assert done["status"] == "COMPLETE" and done["totals"]["by_unit"][0]["produced"] == 2
    assert len(done["members"][0]["child_jobs"]) == 2
    assert done["usage"] == {"dispatches": 2, "reserved_output_bytes": 2*p["request"]["max_bytes"]}
    assert env.service.action(b["id"], "resume", "resume-one")["epoch"] == 2


def test_time_deadline_survives_restart_and_waits_for_cancel_drain(env):
    b = batch(env, [ref(plan(env))], max_elapsed_seconds=10)
    env.service.clock = lambda: 100.
    env.service.action(b["id"], "start")
    first = env.service.tick(b["id"])["members"][0]["current_job_id"]
    env.gen.executing.add(first)
    env.service.close()
    env.service = BatchService(env.manager, env.gen, env.assets, env.published, env.resources, env.gate)
    env.service.clock = lambda: 111.
    env.service.start(background=False)
    assert env.service.tick(b["id"])["status"] == "CANCELLING"
    env.gen.executing.remove(first)
    stopped = env.service.tick(b["id"])
    assert stopped["status"] == "BUDGET_EXHAUSTED" and stopped["elapsed_seconds"] == 11
    with pytest.raises(HTTPException): env.service.action(b["id"], "resume")


def test_cancel_before_dispatch_never_submits_and_resume_uses_frozen_extra_budget(env):
    b = batch(env, [ref(plan(env))], max_dispatches=2)
    env.service.action(b["id"], "start")
    env.service.action(b["id"], "cancel")
    stopped = env.service.tick(b["id"])
    assert stopped["status"] == "CANCELLED" and not env.gen.list_jobs()["items"]
    env.service.action(b["id"], "resume")
    assert env.service.tick(b["id"])["usage"]["dispatches"] == 1


def source_input(env):
    source_plan = plan(env)
    source_job = env.gen.submit(source_plan["id"])
    source = complete(env, source_job["id"])
    p = plan(env, seed=11)
    p["recipe"]["method"] = "DEMO_AUGMENT"
    p["source"] = {"dataset_id": source["id"], "manifest": source}
    p["request"]["source_dataset_id"] = source["id"]
    p["sha256"] = digest({k: v for k, v in p.items() if k != "sha256"})
    atomic_json(env.gen._resource("plans", p["id"]), p)
    return p, source


def test_source_dataset_pin_blocks_deletion_until_batch_archive(env):
    p, source = source_input(env)
    b = batch(env, [ref(p)])
    refs = env.gen.dataset_deletion_preview(source["id"])["references"]
    assert {"kind": "data_asset_generation_batch", "id": b["id"]} in refs
    env.service.action(b["id"], "archive")
    assert not env.service.claimed_by("generation", p["id"])
    assert not env.gen.dataset_deletion_preview(source["id"])["references"]


def test_budget_exhaustion_after_partial_never_starts_unfunded_retry(env):
    p = plan(env, target_episodes=2)
    b = batch(env, [ref(p)], max_dispatches=2)
    env.service.action(b["id"], "start")
    first = env.service.tick(b["id"])["members"][0]["current_job_id"]
    complete(env, first, status="partial")
    env.service.tick(b["id"])
    env.service.action(b["id"], "resume")
    final = env.service.tick(b["id"])
    assert final["status"] == "BUDGET_EXHAUSTED"
    assert final["usage"]["dispatches"] == 1 and len(env.gen.list_jobs()["items"]) == 1


def test_ownership_and_archived_state_survive_reopen(env):
    p = plan(env)
    b = batch(env, [ref(p)])
    other_gate = BatchMutationGate()
    other = BatchService(env.manager, env.gen, env.assets, env.published, env.resources, other_gate)
    with pytest.raises(RuntimeError): other.start(background=False)
    other.close()
    env.service.action(b["id"], "archive", "archive")
    env.service.close()
    env.service = BatchService(env.manager, env.gen, env.assets, env.published, env.resources, env.gate)
    env.service.start(background=False)
    assert env.service.get(b["id"])["archived"] and not env.service.claimed_by("generation", p["id"])
    assert env.gen.submit(p["id"])["status"] == "queued"


def fixed_input(env, p, family="fixed-family"):
    record = {"kind": "instance", "resource_id": "resource-unit", "version_id": "version-unit", "content_sha256": "a"*64}
    with env.resources.transaction():
        env.resources.db.execute("INSERT OR IGNORE INTO resources VALUES(?,?,?)", (record["resource_id"], "instance", 2))
        env.resources.db.execute("INSERT OR IGNORE INTO versions VALUES(?,?,?,?)", (record["version_id"], record["resource_id"], 1, json.dumps(record)))
    p["resource_binding"] = {"instances": [{"instance": record, "source_family_id": family}]}
    p["sha256"] = digest({k: v for k, v in p.items() if k != "sha256"})
    atomic_json(env.gen._resource("plans", p["id"]), p)
    return p


def test_mixed_routes_keep_independent_target_units(env):
    expert = plan(env)
    replay = plan(env, seed=9)
    replay["recipe"]["method"] = "SOURCE_REPLAY"
    replay["sha256"] = digest({k: v for k, v in replay.items() if k != "sha256"})
    atomic_json(env.gen._resource("plans", replay["id"]), replay)
    result = batch(env, [ref(expert), ref(replay)])
    assert {item["unit"] for item in result["totals"]["by_unit"]} == {"successful_demonstrations", "replayed_episodes"}


def test_duplicate_member_and_retired_resource_bindings_are_rejected(env):
    p = fixed_input(env, plan(env))
    other = fixed_input(env, plan(env, split="DEV"))
    request = {"name": "cross split", "members": [ref(p), ref(other)]}
    assert env.service.preview(request)["status"] == "BLOCKED"
    assert env.client.post("/api/generation-batches", json={"name": "duplicate", "members": [ref(p), ref(p)]}).status_code == 422
    assert "自定义资源合成已退役" in str(env.service.preview(request)["reasons"])


def test_parent_deadline_checked_between_child_dispatches(env, monkeypatch):
    b = batch(env, [ref(plan(env)), ref(plan(env, seed=5))], max_inflight=2, max_elapsed_seconds=10)
    clock = [100.]
    env.service.clock = lambda: clock[0]
    original = env.gen.submit
    def delayed(*args, **kwargs):
        result = original(*args, **kwargs)
        clock[0] = 111.
        return result
    monkeypatch.setattr(env.gen, "submit", delayed)
    env.service.action(b["id"], "start")
    result = env.service.tick(b["id"])
    assert result["status"] == "CANCELLING" and result["usage"]["dispatches"] == 1
    assert len(env.gen.list_jobs()["items"]) == 1


def test_freeze_crash_recovery_finishes_owned_pins_and_reuses_create_key(env):
    p, source = source_input(env)
    request = {"name": "restart freeze", "members": [ref(p)]}
    b = env.service.create(request, "frozen-create")
    with env.gate.lock:
        frozen, state = env.service._load(b["id"])
        state.update(initializing=True, status="BLOCKED", reason="simulated crash after claim commit")
        env.service.adapters.unpin(b["id"])
        with env.service.db:
            env.service._save(b["id"], state)
    env.service.close()
    env.service = BatchService(env.manager, env.gen, env.assets, env.published, env.resources, env.gate)
    env.service.start(background=False)
    recovered = env.service.create(request, "frozen-create")
    assert recovered["id"] == b["id"] and recovered["status"] == "READY"
    assert {"kind": "data_asset_generation_batch", "id": b["id"]} in env.gen.dataset_deletion_preview(source["id"])["references"]


def test_archive_retry_finishes_pin_cleanup_after_lost_cleanup_response(env, monkeypatch):
    p, source = source_input(env)
    b = batch(env, [ref(p)])
    original = env.service.adapters.unpin
    failed = [False]
    def once(identifier):
        if not failed[0]:
            failed[0] = True
            raise OSError("cleanup unavailable")
        original(identifier)
    monkeypatch.setattr(env.service.adapters, "unpin", once)
    with pytest.raises(OSError): env.service.action(b["id"], "archive", "archive-key")
    assert env.gen.dataset_deletion_preview(source["id"])["references"]
    assert env.service.action(b["id"], "archive", "archive-key")["archived"]
    assert not env.gen.dataset_deletion_preview(source["id"])["references"]


def test_source_pin_missing_and_plan_corruption_block_before_any_submit(env):
    p, source = source_input(env)
    b = batch(env, [ref(p)])
    env.service.adapters.unpin(b["id"])
    with pytest.raises(HTTPException): env.service.action(b["id"], "start")
    env.service.adapters.pin(b["id"], env.service._load(b["id"])[0]["members"][0])
    p["request"]["seed"] += 1
    atomic_json(env.gen._resource("plans", p["id"]), p)
    with pytest.raises(HTTPException): env.service.action(b["id"], "start")
    assert len(env.gen.list_jobs()["items"]) == 1  # Only the already completed source job.


def test_native_rejections_keep_execution_errors_out_of_task_failure_counts(env):
    p = plan(env, max_candidates=4)
    b = batch(env, [ref(p)])
    env.service.action(b["id"], "start")
    running = env.service.tick(b["id"])
    job_id = running["members"][0]["current_job_id"]
    for index, reason in enumerate(("native_execution_error", "native_task_failure", "step_budget", "unstable_initial_scene")):
        env.gen._candidate(job_id, {"candidate_id": f"candidate-{index:06d}", "index": index,
            "seed": p["request"]["seed"] + index, "status": "rejected", "reason": reason})
    published = complete(env, job_id, status="failed", count=0)
    expected = {"SUCCESS": 0, "TASK_FAILURE": 1, "EXECUTION_ERROR": 1, "NOT_EVALUATED": 2}
    assert env.gen.job(job_id)["outcomes"] == expected
    assert published["outcomes"] == expected
    settled = env.service.tick(b["id"])
    assert settled["totals"]["outcomes"] == expected
    assert settled["members"][0]["outcomes"] == expected
    assert settled["totals"]["attempted_candidates"] == sum(expected.values())


@pytest.mark.parametrize("status", ["READY", "RUNNING", "CANCELLING"])
def test_model_collection_is_rejected_but_legacy_batch_stays_read_only(env, status):
    p = plan(env)
    request = {'name': 'retired', 'members': [dict(ref(p), kind='model')]}
    assert env.client.post('/api/generation-batches', json=request).status_code == 422
    assert env.client.get('/api/generation-batches/options?kind=model').status_code == 422
    b = batch(env, [ref(p)])
    frozen, state = env.service._load(b['id'])
    frozen['members'][0]['kind'] = 'model'
    state['status'] = status
    state['members'][0]['observation'].update(published_episodes=1, outputs=[{'asset_version_id':'historical-version'}])
    frozen['plan_sha256'] = digest({k:v for k,v in frozen.items() if k != 'plan_sha256'})
    with env.service.db:
        env.service.db.execute('UPDATE batches SET frozen=?,state=? WHERE id=?',(json.dumps(frozen),json.dumps(state),b['id']))
    env.service.close()
    env.service = BatchService(env.manager, env.gen, env.assets, env.published, env.resources, env.gate)
    env.service.start(background=False)
    before = env.service.get(b['id'])
    assert before['retired'] and before['available_actions'] == []
    for action in ('start', 'cancel', 'resume', 'archive'):
        with pytest.raises(HTTPException) as error:
            env.service.action(b['id'], action)
        assert error.value.status_code == 409
    after = env.service.tick(b['id'])
    assert after['status'] == ('READY' if status == 'READY' else 'BLOCKED')
    assert after['members'][0]['outputs'] == before['members'][0]['outputs'] == [{'asset_version_id':'historical-version'}]
    assert after['members'][0]['published_episodes'] == 1
    assert after['available_actions'] == []
    assert not env.gen.list_jobs()['items']
    assert env.service.db.execute('SELECT COUNT(*) FROM claims').fetchone()[0] == 1


def test_native_validation_batch_preserves_purpose_and_create_retry_after_claim(env):
    # No benchmark execution: exercise the same HTTP freeze/create/start chain as
    # the browser, then inspect the normally queued child's frozen identity.
    from local_platform.generation_control.api import mount_generation_api
    mount_generation_api(env.client.app, env.gen)
    env.recipes[0].update(available=False, dependencies_ready=True, reason='awaiting current native evidence')
    request = {'recipe_id':'unit-script', 'purpose':'NATIVE_VALIDATION', 'target_episodes':1,
               'max_candidates':3, 'max_wall_seconds':600, 'max_bytes':1024*1024}
    response = env.client.post('/api/generation-plans', json=request)
    assert response.status_code == 201, response.text
    p = response.json()
    assert p['status'] == 'READY' and p['request']['purpose'] == 'NATIVE_VALIDATION'
    body = {'name':'native batch', 'members':[ref(p)], 'max_inflight':1,
            'max_elapsed_seconds':690, 'max_dispatches':1, 'max_reserved_output_bytes':1024*1024}
    assert env.client.post('/api/generation-batches/preview', json=body).json()['status'] == 'READY'
    headers = {'Idempotency-Key':'browser-native-batch'}
    saved = env.client.post('/api/generation-batches', json=body, headers=headers)
    assert saved.status_code == 201, saved.text
    repeated = env.client.post('/api/generation-batches', json=body, headers=headers)
    assert repeated.status_code == 201 and repeated.json()['id'] == saved.json()['id']
    conflict = env.client.post('/api/generation-batches', json={**body, 'name': 'another batch'}, headers=headers)
    assert conflict.status_code == 409 and '幂等键' in conflict.json()['detail']
    assert env.gen.list_jobs()['items'] == []
    batch_id = saved.json()['id']
    start_url = '/api/generation-batches/' + batch_id + '/start'
    assert env.client.post(start_url, headers=headers).status_code == 409
    action_key = {'Idempotency-Key': 'start-native-batch'}
    assert env.client.post(start_url, headers=action_key).status_code == 202
    detail = env.service.tick(batch_id)
    job = env.gen.job(detail['members'][0]['current_job_id'])
    assert job['purpose'] == 'NATIVE_VALIDATION' and job['plan_id'] == p['id']
    assert env.gen.plan(job['plan_id'])['sha256'] == p['sha256']
    assert len(env.gen.list_jobs()['items']) == 1
    with TestClient(env.client.app) as reloaded:
        assert reloaded.post(start_url, headers=action_key).json()['id'] == batch_id
        member = reloaded.get('/api/generation-batches/' + batch_id).json()['members'][0]
        assert member['current_job_id'] == job['id']
        url = '/api/generations/' + member['current_job_id']
        assert reloaded.get(url).json()['plan_id'] == p['id']
        logs = reloaded.get(url + '/logs').json()
        assert logs['lines'] and reloaded.get(url + '/logs', params={'cursor': logs['cursor']}).json()['lines'] == []


def test_native_validation_batch_rechecks_dependencies_at_actual_dispatch(env):
    env.recipes[0].update(available=False, dependencies_ready=True)
    p = plan(env, purpose='NATIVE_VALIDATION')
    b = batch(env, [ref(p)])
    env.recipes[0].update(dependencies_ready=False, dependency_reason='asset removed')
    env.service.action(b['id'], 'start')
    detail = env.service.tick(b['id'])
    assert not env.gen.list_jobs()['items']
    assert detail['members'][0]['reason'] == '生成配方当前不可执行'


def test_completed_output_is_protected_until_batch_archive(env):
    first, second = plan(env, seed=10), plan(env, seed=20)
    b = batch(env, [ref(first), ref(second)])
    env.service.action(b['id'], 'start')
    active = env.service.tick(b['id'])
    output = complete(env, active['members'][0]['current_job_id'])
    active = env.service.tick(b['id'])
    assert active['status'] == 'RUNNING'
    preview = env.gen.dataset_deletion_preview(output['id'])
    assert not preview['can_delete']
    assert {'kind': 'generation_batch', 'id': b['id']} in preview['references']
    with pytest.raises(HTTPException) as error:
        env.gen.delete_dataset(output['id'], {'preview_sha256': preview['preview_sha256'], 'confirm_dataset_id': output['id']})
    assert error.value.status_code == 409
    env.service.action(b['id'], 'cancel')
    settled = env.service.tick(b['id'])
    assert settled['status'] == 'CANCELLED'
    assert not env.gen.dataset_deletion_preview(output['id'])['can_delete']
    env.service.action(b['id'], 'archive')
    assert env.gen.dataset_deletion_preview(output['id'])['can_delete']


def test_unchanged_ticks_do_not_write_or_rescan_finished_member(env, monkeypatch):
    first, second = plan(env), plan(env, seed=17)
    created = batch(env, [ref(first), ref(second)], max_inflight=2)
    env.service.action(created['id'], 'start')
    running = env.service.tick(created['id'])
    job_id = running['members'][0]['current_job_id']
    complete(env, job_id)
    env.service.tick(created['id'])
    env.service.tick(created['id'])  # establish output manifest revision
    observed = []
    original = env.service.adapters.observe
    def observe(member, entry):
        observed.append(entry['current_job_id'])
        return original(member, entry)
    monkeypatch.setattr(env.service.adapters, 'observe', observe)
    changes = env.service.db.total_changes
    revision = env.service.get(created['id'])['revision']
    for _ in range(3): env.service.tick(created['id'])
    assert job_id not in observed
    assert env.service.db.total_changes == changes
    assert env.service.get(created['id'])['revision'] == revision
    env.gen._update(job_id, error='changed diagnostic')
    env.service.tick(created['id'])
    assert job_id in observed


def test_cluster_batch_uses_remote_dispatch_budget_independently_of_local_cpu(env, monkeypatch):
    value = batch(env, [ref(plan(env, seed=seed)) for seed in (1, 2, 3)])
    env.service.action(value["id"], "start")
    cluster = SimpleNamespace(executor=SimpleNamespace(configuration=SimpleNamespace(dispatch_workers=2)))
    monkeypatch.setattr(env.manager, "cluster_execution", cluster)
    monkeypatch.setattr(env.manager.compute_lock, "snapshot", lambda: {"cpu_slots": 1, "task_cpu_slots": 1})
    calls = []

    def dispatch(member, intent):
        calls.append(member["plan_id"])
        return f"job-{len(calls)}"

    monkeypatch.setattr(env.service.adapters, 'dispatch', dispatch)
    monkeypatch.setattr(env.service.adapters, 'observe', lambda _, entry: {**entry['observation'], 'settled': False})
    env.service.tick(value["id"])
    assert len(calls) == 2


def test_unified_history_applies_search_and_paging_before_hydration(env, monkeypatch):
    first = batch(env, [ref(plan(env, seed=55))], name='MiXeD case')
    job = env.gen.submit(plan(env, seed=56)['id'])
    expected = {('batch', first['id']), ('generation', job['id'])}
    hydrate = []
    original = env.service.get
    def read(identifier, **options):
        hydrate.append(identifier)
        return original(identifier, **options)
    monkeypatch.setattr(env.service, 'get', read)
    path = '/api/generation-tasks?page_size=1'
    pages = [env.client.get(path + '&page=' + str(page)).json() for page in (1, 2)]
    assert all(result['total'] == 2 and len(result['items']) == 1 for result in pages)
    assert {(row['kind'], row['id']) for result in pages for row in result['items']} == expected
    assert hydrate == [first['id']]
    filtered = env.client.get(path + '&kind=batch&q=mixed&page=900').json()
    assert (filtered['page'], filtered['total']) == (1, 1)
    assert filtered['items'][0]['units'][0]['target'] == first['totals']['by_unit'][0]['target']


def test_unified_history_filters_status_before_paging_across_kinds(env):
    frozen = batch(env, [ref(plan(env))])
    job = env.gen.submit(plan(env, seed=501)["id"])
    env.gen._update(job["id"], status="running")
    endpoint = "/api/generation-tasks"
    def rows(**params):
        return env.client.get(endpoint, params=params).json()
    assert [item["id"] for item in rows(status="running")["items"]] == [job["id"]]
    assert rows(kind="batch", status="running")["total"] == 0
    assert rows(status="ready")["items"][0]["id"] == frozen["id"]
    env.service.action(frozen["id"], "start")
    assert rows(status="running", page=2, page_size=1)["total"] == 2
    assert rows(status="running", q=job["id"])["total"] == 1
    env.gen._update(job["id"], status="failed")
    assert rows(status="failed")["items"][0]["id"] == job["id"]
    assert env.client.get(endpoint, params={"status": "unknown"}).status_code == 422


def test_archive_filter_precedes_task_paging_and_keeps_job_history(env):
    archived = batch(env, [ref(plan(env, seed=101))], name='Run old')
    env.service.action(archived['id'], 'archive')
    current = batch(env, [ref(plan(env, seed=102))], name='Run new')
    job = env.gen.submit(plan(env, seed=103)['id'])
    endpoint = '/api/generation-tasks'

    def ids(**query):
        response = env.client.get(endpoint, params=query)
        assert response.status_code == 200, response.text
        return {row['id'] for row in response.json()['items']}

    assert ids() == {current['id'], archived['id'], job['id']}
    assert ids(archived=False) == {current['id'], job['id']}
    assert ids(archived=True) == {archived['id']}
    assert ids(kind='generation', archived=True) == set()
    assert ids(kind='batch', archived=False) == {current['id']}
    assert ids(archived=True, status='cancelled') == set()
    result = env.client.get(endpoint, params=dict(kind='batch', q='RUN', archived=True,
                                                   status='ready', page_size=1, page=5)).json()
    assert (result['total'], result['page'], result['pages']) == (1, 1, 1)
    assert result['items'][0]['id'] == archived['id'] and result['items'][0]['archived']
    assert env.client.get(endpoint, params={'archived': 'maybe'}).status_code == 422
    full = env.client.get('/api/generation-batches?archived=true').json()['items']
    assert [row['id'] for row in full] == [archived['id']]
    assert full[0]['members'] and 'capacity' in full[0]
