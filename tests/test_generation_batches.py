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
from local_platform.dataset_assets import PublishedDatasetAssets
from local_platform.generation.dataset import atomic_json, digest, write_episode
from local_platform.generation_batches.api import mount_generation_batches_api
from local_platform.generation_batches.controls import BatchMutationGate, ControlledGenerationService
from local_platform.generation_batches.service import BatchService
from local_platform.resources.repository import ResourceRepository
from local_platform.server import Manager


class ModelLedger:
    """Synchronous ledger double; real model command transactions have own tests."""
    def __init__(self, manager, gate):
        self.store, self.gate, self.manager = manager.store, gate, manager
        self.lock = threading.RLock()
        self.plans, self.states, self.attempts, self.receipts = {}, {}, {}, {}
        self.lose_response = False
        with self.store.lock, self.store.db:
            self.store.db.execute("CREATE TABLE IF NOT EXISTS model_generation_plans(id TEXT PRIMARY KEY,created_at TEXT,frozen TEXT,state TEXT,idempotency_key TEXT,request_sha256 TEXT)")

    def make(self, identifier="model-plan"):
        request = {"name": "model", "target_episodes": 1, "max_candidates": 3, "max_total_seconds": 60,
            "max_storage_bytes": 4096, "max_attempt_bytes": 1024, "split": "TRAIN"}
        plan = {"id": identifier, "request": request, "model_id": "fixture-model", "status": "READY",
                "resource_binding": {"instances": []}}
        plan["plan_sha256"] = digest(plan)
        self.plans[identifier], self.states[identifier], self.attempts[identifier] = plan, {"status": "READY", "archived": False}, []
        with self.store.lock, self.store.db:
            self.store.db.execute("INSERT INTO model_generation_plans VALUES(?,?,?,?,?,?)", (identifier,"now",json.dumps(plan),json.dumps(self.states[identifier]),None,"x"))
        return plan

    def _load(self, identifier):
        return deepcopy(self.plans[identifier]), deepcopy(self.states[identifier])

    def _attempts(self, identifier):
        return deepcopy(self.attempts[identifier])

    def get_control_receipt(self, key):
        return self.receipts.get(key)

    def get_plan(self, identifier):
        attempts = self._attempts(identifier)
        return {**self.plans[identifier], **self.states[identifier], "attempts": attempts,
            "published_episodes": sum(bool(a.get("asset_version_id")) for a in attempts),
            "outcomes": {key: sum(a.get("outcome") == key for a in attempts) for key in ("SUCCESS", "TASK_FAILURE", "EXECUTION_ERROR")},
            "elapsed_seconds": 0, "reserved_storage_bytes": len(attempts)*2048}

    def command(self, identifier, key, operation):
        with self.gate.mutation("model", identifier):
            if key not in self.receipts:
                self.states[identifier]["status"] = "RUNNING"
                self.receipts[key] = {"plan_id": identifier, "operation": operation, "idempotency_key": key}
            if self.lose_response:
                self.lose_response = False
                raise OSError("response lost after durable model command")
            return self.get_plan(identifier)

    def execute_plan(self, identifier, key=None):
        return self.command(identifier, key, "execute")

    def resume(self, identifier, key=None):
        return self.command(identifier, key, "resume")

    def cancel(self, identifier):
        with self.gate.mutation("model", identifier):
            self.states[identifier]["status"] = "CANCELLED"


@pytest.fixture
def env(tmp_path):
    manager = Manager(tmp_path)
    manager.compute_lock.start()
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
    model = ModelLedger(manager, gate)
    service = BatchService(manager, generation, model, assets, published, resources, gate)
    service.start(background=False)
    app = FastAPI()
    mount_generation_batches_api(app, service)
    value = SimpleNamespace(manager=manager, gate=gate, gen=generation, resources=resources, assets=assets,
        published=published, model=model, service=service, recipes=recipes, client=TestClient(app))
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
    env.service = BatchService(env.manager, env.gen, env.model, env.assets, env.published, env.resources, env.gate)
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
    env.service = BatchService(env.manager, env.gen, env.model, env.assets, env.published, env.resources, env.gate)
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


def test_model_receipt_after_lost_response_does_not_activate_twice_or_reserve_twice(env):
    p = env.model.make()
    b = batch(env, [ref(p, "model")], max_dispatches=2)
    env.model.lose_response = True
    env.service.action(b["id"], "start")
    first = env.service.tick(b["id"])
    assert first["members"][0]["status"] == "ATTENTION"
    # No attempt is necessary: an exhausted model command can finish before
    # its response. The command receipt alone proves the intent was consumed.
    env.model.states[p["id"]]["status"] = "BUDGET_EXHAUSTED"
    final = env.service.tick(b["id"])
    assert final["status"] == "PARTIAL" and len(env.model.receipts) == 1
    env.service.action(b["id"], "resume")
    resumed = env.service.tick(b["id"])
    assert resumed["usage"] == {"dispatches": 2, "reserved_output_bytes": 4096}
    assert len(env.model.receipts) == 2


def test_source_dataset_pin_blocks_deletion_until_batch_archive(env):
    source_plan = plan(env)
    source_job = env.gen.submit(source_plan["id"])
    source = complete(env, source_job["id"])
    p = plan(env, seed=11)
    p["recipe"]["method"] = "DEMO_AUGMENT"
    p["source"] = {"dataset_id": source["id"], "manifest": source}
    p["request"]["source_dataset_id"] = source["id"]
    p["sha256"] = digest({k: v for k, v in p.items() if k != "sha256"})
    atomic_json(env.gen._resource("plans", p["id"]), p)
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
    other = BatchService(env.manager, env.gen, env.model, env.assets, env.published, env.resources, other_gate)
    with pytest.raises(RuntimeError): other.start(background=False)
    other.close()
    env.service.action(b["id"], "archive", "archive")
    env.service.close()
    env.service = BatchService(env.manager, env.gen, env.model, env.assets, env.published, env.resources, env.gate)
    env.service.start(background=False)
    assert env.service.get(b["id"])["archived"] and not env.service.claimed_by("generation", p["id"])
    assert env.gen.submit(p["id"])["status"] == "queued"


def fixed_input(env, p, family="fixed-family"):
    record = {"kind": "instance", "resource_id": "resource-unit", "version_id": "version-unit", "content_sha256": "a"*64}
    with env.resources.transaction():
        env.resources.db.execute("INSERT OR IGNORE INTO resources VALUES(?,?,?)", (record["resource_id"], "instance", 2))
        env.resources.db.execute("INSERT OR IGNORE INTO versions VALUES(?,?,?,?)", (record["version_id"], record["resource_id"], 1, json.dumps(record)))
    p["resource_binding"] = {"instances": [{"instance": record, "source_family_id": family}]}
    if "sha256" in p:
        p["sha256"] = digest({k: v for k, v in p.items() if k != "sha256"})
        atomic_json(env.gen._resource("plans", p["id"]), p)
    else:
        p["plan_sha256"] = digest({k: v for k, v in p.items() if k != "plan_sha256"})
        env.model.plans[p["id"]] = deepcopy(p)
    return p


def test_fixed_resource_pin_and_archive_claim_race(env):
    p = fixed_input(env, plan(env))
    env.gen.resource_bindings = SimpleNamespace(release_plan=lambda _: None)
    barrier = threading.Barrier(2)
    def claim():
        barrier.wait()
        try: return ("batch", batch(env, [ref(p)]))
        except HTTPException: return ("blocked", None)
    def archive():
        barrier.wait()
        try: return ("archived", env.gen.archive_plan(p["id"]))
        except HTTPException: return ("blocked", None)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first, second = pool.submit(claim), pool.submit(archive)
        result = [first.result(), second.result()]
    assert sum(kind == "blocked" for kind, _ in result) == 1
    if result[0][0] == "batch":
        b = result[0][1]
        assert env.resources.external_incoming(["version-unit"]) == [{"owner_kind": "generation_batch", "owner_id": b["id"], "version_id": "version-unit"}]
        env.service.action(b["id"], "archive")
        assert not env.resources.external_incoming(["version-unit"])


def test_model_task_failure_is_a_complete_rollout_and_families_are_unique(env):
    first = fixed_input(env, env.model.make("model-first"))
    second = fixed_input(env, env.model.make("model-second"))
    b = batch(env, [ref(first, "model"), ref(second, "model")], max_inflight=2)
    env.service.action(b["id"], "start")
    env.service.tick(b["id"])
    for index, p in enumerate((first, second)):
        env.model.attempts[p["id"]].append({"id": "attempt-"+str(index), "run_id": "run-"+str(index),
            "ordinal": 0, "instance_version_id": "version-unit", "status": "PUBLISHED", "outcome": "TASK_FAILURE",
            "asset_version_id": "version-"+str(index), "asset_id": "asset-"+str(index), "manifest_sha256": "d"*64})
        env.model.states[p["id"]]["status"] = "COMPLETE"
    done = env.service.tick(b["id"])
    assert done["status"] == "COMPLETE"
    assert done["totals"]["by_unit"] == [{"unit": "complete_rollouts", "target": 2, "produced": 2, "shortfall": 0}]
    assert done["totals"]["outcomes"]["TASK_FAILURE"] == 2
    assert done["totals"]["unique_source_families"] == 1
    assert all(member["accepted_episodes"] == 0 for member in done["members"])


def test_mixed_routes_keep_independent_target_units(env):
    expert = plan(env)
    replay = plan(env, seed=9)
    replay["recipe"]["method"] = "SOURCE_REPLAY"
    replay["sha256"] = digest({k: v for k, v in replay.items() if k != "sha256"})
    atomic_json(env.gen._resource("plans", replay["id"]), replay)
    model = env.model.make()
    result = batch(env, [ref(expert), ref(replay), ref(model, "model")])
    assert {item["unit"] for item in result["totals"]["by_unit"]} == {"successful_demonstrations", "replayed_episodes", "complete_rollouts"}


def test_duplicate_member_cross_split_and_deferred_scope_are_rejected(env):
    p = fixed_input(env, plan(env))
    other = fixed_input(env, plan(env, split="DEV"))
    request = {"name": "cross split", "members": [ref(p), ref(other)]}
    assert env.service.preview(request)["status"] == "BLOCKED"
    assert env.client.post("/api/generation-batches", json={"name": "duplicate", "members": [ref(p), ref(p)]}).status_code == 422
    p["recipe"]["benchmark_id"] = "robodojo"
    p["sha256"] = digest({k: v for k, v in p.items() if k != "sha256"})
    atomic_json(env.gen._resource("plans", p["id"]), p)
    report = env.service.preview({"name": "deferred", "members": [ref(p)]})
    assert report["status"] == "BLOCKED" and "暂缓" in str(report["reasons"])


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
    p = fixed_input(env, plan(env))
    request = {"name": "restart freeze", "members": [ref(p)]}
    b = env.service.create(request, "frozen-create")
    with env.gate.lock:
        frozen, state = env.service._load(b["id"])
        state.update(initializing=True, status="BLOCKED", reason="simulated crash after claim commit")
        env.service.adapters.unpin(b["id"])
        with env.service.db:
            env.service._save(b["id"], state)
    env.service.close()
    env.service = BatchService(env.manager, env.gen, env.model, env.assets, env.published, env.resources, env.gate)
    env.service.start(background=False)
    recovered = env.service.create(request, "frozen-create")
    assert recovered["id"] == b["id"] and recovered["status"] == "READY"
    assert env.resources.external_incoming(["version-unit"])[0]["owner_id"] == b["id"]


def test_archive_retry_finishes_pin_cleanup_after_lost_cleanup_response(env, monkeypatch):
    b = batch(env, [ref(fixed_input(env, plan(env)))])
    original = env.service.adapters.unpin
    failed = [False]
    def once(identifier):
        if not failed[0]:
            failed[0] = True
            raise OSError("cleanup unavailable")
        original(identifier)
    monkeypatch.setattr(env.service.adapters, "unpin", once)
    with pytest.raises(OSError): env.service.action(b["id"], "archive", "archive-key")
    assert env.resources.external_incoming(["version-unit"])
    assert env.service.action(b["id"], "archive", "archive-key")["archived"]
    assert not env.resources.external_incoming(["version-unit"])


def test_source_pin_missing_and_plan_corruption_block_before_any_submit(env):
    p = fixed_input(env, plan(env))
    b = batch(env, [ref(p)])
    env.service.adapters.unpin(b["id"])
    with pytest.raises(HTTPException): env.service.action(b["id"], "start")
    env.service.adapters.pin(b["id"], env.service._load(b["id"])[0]["members"][0])
    p["request"]["seed"] += 1
    atomic_json(env.gen._resource("plans", p["id"]), p)
    with pytest.raises(HTTPException): env.service.action(b["id"], "start")
    assert not env.gen.list_jobs()["items"]
