"""Real model-plan ledger integration with fabricated publication evidence."""
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from local_platform.generation_batches.controls import BatchMutationGate, ControlledModelGenerationService
from local_platform.generation_batches.service import BatchService
from test_model_generation_service import collection
from test_resource_evaluation_service import setup


@pytest.fixture
def integrated(collection, monkeypatch):
    existing, manager, _, assets, generation, request = collection
    gate = BatchMutationGate()
    model = ControlledModelGenerationService(manager, existing.evaluation, assets, existing.published, batch_gate=gate)
    monkeypatch.setattr(model.bindings, "runtime", existing.bindings.runtime)
    manager.model_generation = model
    batch = BatchService(manager, generation, model, assets, existing.published, model.bindings.repo, gate)
    batch.start(background=False)
    plan = model.create_plan(request)
    frozen = batch.create({"name": "Real model ledger integration", "max_dispatches": 2,
        "members": [{"kind": "model", "plan_id": plan["id"], "expected_sha256": plan["plan_sha256"]}]})
    yield SimpleNamespace(batch=batch, model=model, manager=manager, frozen=frozen, plan=plan)
    batch.close()
    model.close()


def test_controlled_model_claim_blocks_old_mutations_and_batch_commands_resume(integrated):
    env = integrated
    for operation in (env.model.execute_plan, env.model.resume, env.model.cancel, env.model.archive):
        with pytest.raises(HTTPException) as caught:
            operation(env.plan["id"])
        assert caught.value.status_code == 409
    env.batch.action(env.frozen["id"], "start")
    running = env.batch.tick(env.frozen["id"])
    assert running["members"][0]["status"] == "RUNNING"
    env.model._tick(env.plan["id"])
    attempt = env.model.get_plan(env.plan["id"])["attempts"][0]
    env.batch.action(env.frozen["id"], "cancel")
    assert env.batch.tick(env.frozen["id"])["status"] == "CANCELLING"
    env.model._tick(env.plan["id"])
    env.model._tick(env.plan["id"])
    assert env.batch.tick(env.frozen["id"])["status"] == "CANCELLED"
    env.batch.action(env.frozen["id"], "resume", "resume-one")
    env.batch.tick(env.frozen["id"])
    env.model._tick(env.plan["id"])
    attempts = env.model.get_plan(env.plan["id"])["attempts"]
    assert len(attempts) == 2 and attempts[0]["id"] == attempt["id"]
    current = env.batch.get(env.frozen["id"])
    assert current["usage"]["dispatches"] == 2
    assert current["usage"]["reserved_output_bytes"] == env.plan["request"]["max_storage_bytes"]


def test_real_model_receipt_recovers_response_loss_without_an_attempt(integrated, monkeypatch):
    env = integrated
    execute = env.model.execute_plan
    def lose(*args, **kwargs):
        execute(*args, **kwargs)
        raise OSError("committed response lost")
    monkeypatch.setattr(env.model, "execute_plan", lose)
    env.batch.action(env.frozen["id"], "start")
    first = env.batch.tick(env.frozen["id"])
    assert first["members"][0]["status"] == "ATTENTION"
    with env.model.lock:
        _, state = env.model._load(env.plan["id"])
        env.model._halt(env.plan["id"], state, "BUDGET_EXHAUSTED", "fixture zero-attempt terminal")
    final = env.batch.tick(env.frozen["id"])
    assert final["status"] == "PARTIAL"
    assert final["members"][0]["attempted_candidates"] == 0
    assert final["usage"]["dispatches"] == 1
    assert env.model.store.db.execute("SELECT COUNT(*) FROM model_generation_control_commands").fetchone()[0] == 1


def test_real_model_ledger_task_failure_counts_rollout_not_success(integrated, monkeypatch):
    env = integrated
    env.batch.action(env.frozen["id"], "start")
    env.batch.tick(env.frozen["id"])
    env.model._tick(env.plan["id"])
    attempt = env.model.get_plan(env.plan["id"])["attempts"][0]
    # The independent rollout writer/checker has its own tests. This fixture
    # supplies its committed association to exercise the real _finish ledger.
    monkeypatch.setattr(env.model.rollouts, "publish", lambda *args: {"asset_id": "fixture-asset", "version_id": "fixture-version"})
    env.manager.store.update(attempt["run_id"], status="succeeded", result={"model_rollout": {
        "status": "COMPLETE", "outcome": "TASK_FAILURE", "steps": 10, "manifest": {"sha256": "d"*64}}})
    env.model._tick(env.plan["id"])
    env.model._tick(env.plan["id"])
    done = env.batch.tick(env.frozen["id"])
    assert done["status"] == "COMPLETE"
    assert done["totals"]["by_unit"] == [{"unit": "complete_rollouts", "target": 1, "produced": 1, "shortfall": 0}]
    assert done["members"][0]["accepted_episodes"] == 0
    assert done["members"][0]["outcomes"]["TASK_FAILURE"] == 1
    assert done["totals"]["unique_source_families"] == 1
