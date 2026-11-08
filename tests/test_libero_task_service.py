"""Synthetic task-driver lifecycle tests; no engine or policy process is loaded."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import sqlite3

from fastapi import HTTPException
import pytest

from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.model_control import atomic_json
from local_platform.protocol_execution import task_service as tasks
from local_platform.protocol_execution.contract import REFERENCE_PROFILE
from local_platform.protocol_plans.service import encoded
from test_protocol_execution_service import setup


@pytest.fixture
def task_setup(setup, monkeypatch):
    service, manager, plans, _, request, _, _ = setup
    reference = get_protocol(REFERENCE_PROFILE)
    record = plans.create({"name": "Synthetic task controller cases", "selection": {
        "protocol_id": reference["id"], "expected_sha256": reference["sha256"],
        "configuration_ids": [c["id"] for c in reference["configurations"][:2]],
        "overrides": {"initial_state_indices": [7, 19], "eval_seeds": [81, 82]}}})
    created = service.create({**request, "plan_id": record["id"]})
    value, _ = service._load(created["id"])
    # Keep this helper test independent of the new descriptor/worker implementation.
    # Real protocol admission and native evidence validation have separate tests.
    value["plan"]["protocol"]["id"] = tasks.BENCHMARK_PROFILE
    original_new_run, original_policy = service._new_run, service.bindings.policy

    def policy(model, fixed, config, case, profile, seed=None):
        result = original_policy(model, fixed, config, case, REFERENCE_PROFILE, seed)
        result["protocol"].update(native_camera_size=128, policy_lifecycle="task_session")
        result["protocol_sha256"] = digest(result["protocol"])
        return result

    monkeypatch.setattr(service.bindings, "policy", policy)
    monkeypatch.setattr(service, "_verify", lambda _: None)
    with service.store.lock, service.store.db:
        service.store.db.execute("UPDATE protocol_executions SET document=?,sha256=? WHERE id=?",
                                (encoded(value), digest(value), value["id"]))
    checked = []

    def validate(result, run, value, directory):
        assert result["case_id"] == run["protocol_case_id"]
        assert result["execution_status"] in {"completed", "failed"}
        trace = result["episodes"][0]["trace"]
        path = directory / trace["path"]
        if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != trace["sha256"]:
            raise RuntimeError("synthetic trace hash mismatch")
        checked.append(run["id"])

    monkeypatch.setattr(service, "validate_result", validate)
    return service, manager, value, checked


def dispatch(task_setup, *, only_group=False):
    service, manager, value, _ = task_setup
    cases = value["plan"]["cases"][:2] if only_group else value["plan"]["cases"]
    tasks.enqueue(service, value, cases, service._attempts(value["id"], results=False))
    controllers = []
    while not manager.queue.empty():
        controllers.append(manager.store.get(manager.queue.get_nowait(), private=True))
    return controllers


def result_file(manager, run_id, success=True):
    run = manager.store.get(run_id, private=True)
    directory = manager.directory / "runs" / run_id
    directory.mkdir(parents=True, exist_ok=True)
    data = b'{"action":[0,0,0,0,0,0,0]}\n'
    (directory / "policy-actions.jsonl").write_bytes(data)
    result = {"fixture_only": True, "case_id": run["protocol_case_id"], "execution_status": "completed",
              "success": success, "episodes": [{"case_id": run["protocol_case_id"], "success": success, "steps": 1,
                "trace": {"path": "policy-actions.jsonl", "sha256": hashlib.sha256(data).hexdigest()}}]}
    atomic_json(directory / "result.json", result)
    from local_platform.protocol_execution.rng_evidence import binding, SCHEMA
    policy = run["execution_binding"]["policy"]
    identity = binding({"model_identity": policy, "integration_plan": policy["integration_plan"]})
    rng = {"schema": SCHEMA, "episode_id": run["protocol_case_id"], "binding": identity, "state": {}}
    raw_rng = json.dumps(rng).encode()
    (directory / "policy-rng.json").write_bytes(raw_rng)
    (directory / "policy-rng.json").chmod(0o600)
    result["policy_rng_state"] = {"path": "policy-rng.json", "sha256": hashlib.sha256(raw_rng).hexdigest(),
        "size_bytes": len(raw_rng), "schema": SCHEMA, "binding": identity, "episode_id": run["protocol_case_id"]}
    atomic_json(directory / "result.json", result)
    return result


def complete_child(manager, run_id, success=True):
    result = result_file(manager, run_id, success)
    manager.store.update(run_id, status="succeeded", result=result)
    return result


def test_task_groups_only_queue_controllers_and_keep_one_attempt_per_case(task_setup):
    service, manager, value, _ = task_setup
    controllers = dispatch(task_setup)
    assert len(controllers) == 4
    assert len(service._attempts(value["id"])) == 8
    assert len(manager.store.list()) == 12
    for controller in controllers:
        group = tasks.validate_controller(service, controller, value)
        assert len(group) == controller["episodes"] == 2
        assert len({(c["configuration_id"], c["eval_seed"]) for c in group}) == 1
        assert controller["protocol_case_id"] == group[0]["case_id"]
        assert not controller["protocol_task_prefix"]
        for child_id in controller["protocol_task_children"].values():
            child = manager.store.get(child_id, private=True)
            assert child["protocol_task_controller_id"] == controller["id"]
            assert child["_policy_epoch"] == controller["_policy_epoch"]
            assert child["seed"] == controller["seed"]
            assert child["episodes"] == 1


def test_dispatch_rolls_back_without_partial_child_rows(task_setup, monkeypatch):
    service, manager, value, _ = task_setup
    original = service._new_run
    count = 0
    def broken(*args, **kwargs):
        nonlocal count
        count += 1
        if count == 3:
            raise RuntimeError("synthetic case build failure")
        return original(*args, **kwargs)
    monkeypatch.setattr(service, "_new_run", broken)
    with pytest.raises(RuntimeError, match="synthetic"):
        dispatch(task_setup)
    assert not manager.store.list() and manager.queue.empty()
    assert not service._attempts(value["id"])
    assert not service.get(value["id"])["started"]


def test_pending_hole_and_completed_nonprefix_are_rejected(task_setup):
    service, manager, value, _ = task_setup
    with pytest.raises(HTTPException, match="完整派发"):
        tasks.enqueue(service, value, value["plan"]["cases"][:1], {})
    controller = dispatch(task_setup, only_group=True)[0]
    child_ids = list(controller["protocol_task_children"].values())
    # Map serialization is canonical; obtain the second child by frozen order.
    second = controller["protocol_task_children"][value["plan"]["cases"][1]["case_id"]]
    complete_child(manager, second)
    tasks.finalize_controller_children(service, controller["id"])
    pending = [c for c in value["plan"]["cases"][:2] if controller["protocol_task_children"][c["case_id"]] != second]
    with pytest.raises(HTTPException, match="连续前缀"):
        tasks.enqueue(service, value, pending, service._attempts(value["id"], results=False))
    assert all(len(history) == 1 for history in service._attempts(value["id"]).values())


def resumed(task_setup):
    service, manager, value, _ = task_setup
    controller = dispatch(task_setup, only_group=True)[0]
    first = value["plan"]["cases"][0]
    prior_id = controller["protocol_task_children"][first["case_id"]]
    complete_child(manager, prior_id, success=False)
    tasks.finalize_controller_children(service, controller["id"])
    tasks.enqueue(service, value, value["plan"]["cases"][1:2], service._attempts(value["id"], results=False))
    new = manager.store.get(manager.queue.get_nowait(), private=True)
    return new, prior_id


@pytest.mark.parametrize("change", ["trace", "result", "deleted", "epoch", "ownership", "holes"])
def test_resume_revalidates_prefix_and_controller_ownership(task_setup, change):
    service, manager, value, _ = task_setup
    controller, prior_id = resumed(task_setup)
    assert len(tasks.validate_controller(service, controller, value)) == 2
    assert len(controller["protocol_task_children"]) == len(controller["protocol_task_prefix"]) == 1
    if change == "trace":
        (manager.directory / "runs" / prior_id / "policy-actions.jsonl").write_text("changed")
    elif change == "result":
        atomic_json(manager.directory / "runs" / prior_id / "result.json", {})
    elif change == "deleted":
        manager.store.delete(prior_id)
    elif change == "holes":
        controller["protocol_task_prefix"] = {}
    else:
        child_id = next(iter(controller["protocol_task_children"].values()))
        manager.store.update(child_id, **({"_policy_epoch": "f" * 32} if change == "epoch" else {"protocol_task_controller_id": "f" * 16}))
    with pytest.raises((HTTPException, RuntimeError)):
        tasks.validate_controller(service, controller, value)


def test_cancel_and_model_start_failure_finish_children_and_cleanup_blocks_resume(task_setup):
    service, manager, value, _ = task_setup
    controller = dispatch(task_setup, only_group=True)[0]
    manager.executing.add(controller["id"])
    tasks.cancel_controllers(service, value["id"])
    assert all(history[-1]["status"] == "cancelled" for history in service._attempts(value["id"]).values())
    with pytest.raises(HTTPException, match="清理"):
        tasks.enqueue(service, value, value["plan"]["cases"][:2], service._attempts(value["id"], results=False))
    manager.executing.clear()
    tasks.enqueue(service, value, value["plan"]["cases"][:2], service._attempts(value["id"], results=False))
    controller_id = manager.queue.get_nowait()
    tasks.finalize_controller_children(service, controller_id)
    assert manager.store.get(controller_id)["status"] == "failed"
    assert all(history[-1]["status"] == "failed" and len(history) == 2
               for history in service._attempts(value["id"]).values())


@pytest.mark.parametrize("mode", ["success", "worker_error", "case_error", "cleanup_error", "missing_progress", "out_of_order", "cancel", "spawn_error"])
def test_worker_progress_commits_only_valid_prefix_and_ends_all_pending_children(task_setup, monkeypatch, mode):
    service, manager, value, checked = task_setup
    controller = dispatch(task_setup, only_group=True)[0]
    ids = [case["case_id"] for case in value["plan"]["cases"][:2]]
    controller_dir = manager.directory / "runs" / controller["id"]
    config = manager.directory / "policy-config.json"
    atomic_json(config, {"scope": {"policy_epoch": controller["_policy_epoch"]}})
    terminated = []

    class Process:
        returncode = 1 if mode in {"worker_error", "case_error"} else 0
        def poll(self):
            return self.returncode

    def spawn(command, **kwargs):
        assert command[3] == "local_platform.protocol_execution.task_worker"
        assert kwargs["start_new_session"] is True
        request = json.loads((controller_dir / "request-private.json").read_text())
        assert [task["case_id"] for task in request["tasks"]] == ids
        assert all(task["run_id"] and task["replay_result"] is None for task in request["tasks"])
        if mode == "spawn_error":
            raise OSError("synthetic Popen failure")
        if mode == "cancel":
            manager.store.update(controller["id"], status="cancelled")
        if mode != "missing_progress":
            completed = ids[:1] if mode in {"worker_error", "case_error"} else ids[::-1] if mode == "out_of_order" else ids
            for case_id in completed:
                result_file(manager, controller["protocol_task_children"][case_id], success=case_id == ids[0])
            progress = {"completed_case_ids": completed,
                "status": "failed" if mode in {"worker_error", "case_error"} else "completed", "error": "synthetic worker failure"}
            if mode == "case_error":
                child_id = controller["protocol_task_children"][ids[1]]
                result = result_file(manager, child_id, success=False)
                result["execution_status"] = "failed"
                result["episodes"][0]["error"] = {"detail": "synthetic native step failed"}
                atomic_json(manager.directory / "runs" / child_id / "result.json", result)
                progress["failed_case_id"] = ids[1]
            atomic_json(controller_dir / "progress.json", progress)
        return Process()

    monkeypatch.setattr(tasks.subprocess, "Popen", spawn)
    def terminate(process):
        terminated.append(process)
        if mode == "cleanup_error":
            raise RuntimeError("synthetic process cleanup failed")
    monkeypatch.setattr(manager, "terminate", terminate)
    monkeypatch.setattr(manager, "execution_fds", lambda _: ())
    if mode in {"out_of_order", "spawn_error", "cleanup_error"}:
        with pytest.raises((HTTPException, OSError, RuntimeError)):
            tasks.execute_environment(service, controller["id"], config)
    else:
        tasks.execute_environment(service, controller["id"], config)
    assert bool(manager.processes) == (mode == "cleanup_error")
    assert len(terminated) == (0 if mode == "spawn_error" else 1)
    histories = service._attempts(value["id"])
    statuses = [histories[case_id][-1]["status"] for case_id in ids]
    expected = (["succeeded", "succeeded"] if mode in {"success", "cleanup_error"} else ["succeeded", "failed"] if mode in {"worker_error", "case_error"}
                else ["cancelled", "cancelled"] if mode == "cancel" else ["failed", "failed"])
    assert statuses == expected
    assert len(checked) == expected.count("succeeded") + (mode == "case_error")
    assert service.get(value["id"])["effective_case_denominator"] == 8
    if mode == "success":
        assert not tasks.controller_summary(service, value["id"])["complete"]
        tasks.record_controller_success(service, controller["id"])
    summary = tasks.controller_summary(service, value["id"])
    assert summary["complete"] == (mode == "success")
    if mode == "cleanup_error":
        assert summary["errors"][0]["status"] == "failed"
        assert "cleanup failed" in summary["errors"][0]["error"]
        assert summary["active"] and summary["cleanup_pending"] == [controller["id"]]
        manager.processes.clear()
    if mode == "case_error":
        assert histories[ids[1]][-1]["result"]["execution_status"] == "failed"
        assert "native step failed" in histories[ids[1]][-1]["error"]


def test_request_replay_prefix_is_not_a_new_child_or_score(task_setup):
    service, manager, value, _ = task_setup
    controller, prior_id = resumed(task_setup)
    group = tasks.validate_controller(service, controller, value)
    directory = tasks._directory(service, controller["id"])
    directory.mkdir(parents=True)
    config = manager.directory / "policy-config.json"
    atomic_json(config, {"scope": {"policy_epoch": controller["_policy_epoch"]}})
    request = tasks._request(service, controller, value, group, config, directory)
    prefix, child = request["tasks"]
    assert prefix["run_id"] is None and prefix["replay_result"]["success"] is False
    assert Path(prefix["replay_trace_path"]).parent.name == prior_id
    assert Path(prefix["output_dir"]).parent == directory
    assert child["run_id"] and child["replay_result"] is None and child["replay_trace_path"] is None
    assert request["reference_seed"] is None and request["schema_version"] == tasks.REQUEST_SCHEMA
    assert [task["policy_identity"]["protocol"]["seed"] for task in request["tasks"]] == [81, 81]
    assert len(service._attempts(value["id"])[prefix["case_id"]]) == 1


def test_deleted_controller_failure_survives_and_replay_only_retry_adds_no_case_attempts(task_setup, monkeypatch):
    service, manager, value, _ = task_setup
    controllers = dispatch(task_setup)
    failed = controllers[0]
    for controller in controllers:
        for child_id in controller["protocol_task_children"].values():
            complete_child(manager, child_id)
        manager.store.update(controller["id"], status="failed" if controller == failed else "succeeded",
                             error="synthetic close failure" if controller == failed else None)
        if controller != failed:
            tasks.record_controller_success(service, controller["id"])
    tasks.initialize(service)
    tasks.initialize(service)
    assert service.get(value["id"])["progress"]["completed_cases"] == 8
    before = service._attempts(value["id"])
    manager.store.delete(failed["id"])
    summary = tasks.controller_summary(service, value["id"])
    assert summary["counts"]["failed"] == 1 and not summary["complete"] and not summary["active"]
    assert summary["errors"][0]["run_deleted"] is True
    assert summary["errors"][0]["error"] == "synthetic close failure"
    tasks.enqueue(service, value, [], service._attempts(value["id"], results=False))
    controller_id = manager.queue.get_nowait()
    controller = manager.store.get(controller_id, private=True)
    assert not controller["protocol_task_children"] and len(controller["protocol_task_prefix"]) == 2
    assert service._attempts(value["id"]) == before
    assert len(tasks.validate_controller(service, controller, value)) == 2
    directory = manager.directory / "runs" / controller_id
    config = manager.directory / "policy-config.json"
    atomic_json(config, {"scope": {"policy_epoch": controller["_policy_epoch"]}})

    class Process:
        returncode = 0
        def poll(self):
            return 0

    def spawn(*args, **kwargs):
        request = json.loads((directory / "request-private.json").read_text())
        assert len(request["tasks"]) == 2 and all(task["run_id"] is None for task in request["tasks"])
        atomic_json(directory / "progress.json", {"completed_case_ids": [], "status": "completed"})
        return Process()

    monkeypatch.setattr(tasks.subprocess, "Popen", spawn)
    monkeypatch.setattr(manager, "terminate", lambda _: None)
    monkeypatch.setattr(manager, "execution_fds", lambda _: ())
    tasks.execute_environment(service, controller_id, config)
    assert not tasks.controller_summary(service, value["id"])["complete"]
    tasks.record_controller_success(service, controller_id)
    assert manager.store.get(controller_id)["status"] == "succeeded"
    assert manager.store.get(controller_id)["progress"] == 1
    assert service._attempts(value["id"]) == before
    summary = tasks.controller_summary(service, value["id"])
    assert summary["complete"] and not summary["active"] and not summary["errors"]
    group = next(row for row in summary["controllers"] if row["group_case_id"] == failed["protocol_case_id"])
    assert group["ordinal"] == 2 and group["run_id"] == controller_id
    old = service.store.db.execute("SELECT * FROM protocol_task_attempts WHERE run_id=?", (failed["id"],)).fetchone()
    assert old["status"] == "failed" and old["run_deleted"] == 1 and old["error"] == "synthetic close failure"


def test_outer_policy_cleanup_failure_overrides_task_success_without_rewriting_case_results(task_setup):
    service, manager, value, _ = task_setup
    controller = dispatch(task_setup, only_group=True)[0]
    for child_id in controller["protocol_task_children"].values():
        complete_child(manager, child_id)
    manager.store.update(controller["id"], status="succeeded")
    assert not tasks.controller_summary(service, value["id"])["complete"]
    assert tasks.controller_summary(service, value["id"])["active"]
    before = service._attempts(value["id"])
    tasks.record_controller_failure(service, controller["id"], RuntimeError("policy process cleanup failed"))
    # The existing Store terminal barrier and completed case evidence stay intact.
    assert manager.store.get(controller["id"])["status"] == "succeeded"
    assert service._attempts(value["id"]) == before
    manager.store.delete(controller["id"])
    summary = tasks.controller_summary(service, value["id"])
    assert not summary["complete"] and summary["errors"][0]["status"] == "failed"
    assert summary["errors"][0]["error"] == "policy process cleanup failed"
    assert summary["errors"][0]["run_deleted"] is True


def test_controller_rows_legacy_database_read_does_not_create_schema():
    with sqlite3.connect(":memory:") as db:
        before = list(db.iterdump())
        assert tasks.controller_rows(db, "missing") == []
        assert list(db.iterdump()) == before


def test_only_worker_active_case_becomes_running(task_setup, monkeypatch):
    service, manager, value, _ = task_setup
    controller = dispatch(task_setup, only_group=True)[0]
    ids = [case["case_id"] for case in value["plan"]["cases"][:2]]
    children = [controller["protocol_task_children"][case_id] for case_id in ids]
    directory = manager.directory / "runs" / controller["id"]
    config = manager.directory / "policy-config.json"
    atomic_json(config, {"scope": {"policy_epoch": controller["_policy_epoch"]}})

    class Process:
        returncode = 0
        calls = 0
        def poll(self):
            statuses = [manager.store.get(run_id)["status"] for run_id in children]
            assert statuses == (["queued", "queued"] if self.calls == 0 else
                                ["running", "queued"] if self.calls == 1 else ["succeeded", "running"])
            if self.calls:
                result_file(manager, children[self.calls - 1])
            state = {"completed_case_ids": ids[:self.calls],
                     "status": "completed" if self.calls == 2 else "running",
                     "active_case_id": ids[self.calls] if self.calls < 2 else None}
            atomic_json(directory / "progress.json", state)
            self.calls += 1
            return 0 if self.calls == 3 else None

    monkeypatch.setattr(tasks.subprocess, "Popen", lambda *a, **k: Process())
    monkeypatch.setattr(tasks.time, "sleep", lambda _: None)
    monkeypatch.setattr(manager, "terminate", lambda _: None)
    monkeypatch.setattr(manager, "execution_fds", lambda _: ())
    tasks.execute_environment(service, controller["id"], config)
    assert [manager.store.get(run_id)["status"] for run_id in children] == ["succeeded", "succeeded"]


def test_restart_before_success_ack_retains_scores_and_unblocks_prefix_retry(task_setup):
    service, manager, value, _ = task_setup
    controller = dispatch(task_setup, only_group=True)[0]
    for child_id in controller['protocol_task_children'].values():
        complete_child(manager, child_id)
    manager.store.update(controller['id'], status='succeeded')
    before = service._attempts(value['id'])
    assert tasks.controller_summary(service, value['id'])['active']
    manager.store.recover()
    tasks.recover_controllers(service)
    summary = tasks.controller_summary(service, value['id'])
    assert not summary['active'] and not summary['complete']
    assert summary['errors'][0]['status'] == 'failed'
    assert service._attempts(value['id']) == before
    tasks.enqueue(service, value, [], service._attempts(value['id'], results=False))
    retry = manager.store.get(manager.queue.get_nowait(), private=True)
    assert retry['protocol_task_children'] == {}
    assert len(retry['protocol_task_prefix']) == 2


def test_cancelled_task_keeps_prefix_evidence_until_explicit_retirement(task_setup):
    from local_platform.evaluation_lifecycle import bind_evaluation_lifecycle

    service, manager, value, checked = task_setup
    lifecycle, _, facade, _, _ = bind_evaluation_lifecycle(manager, service.plans, service, None, None)
    manager.protocol_execution = facade
    controller = dispatch(task_setup, only_group=True)[0]
    child = controller['protocol_task_children'][value['plan']['cases'][0]['case_id']]
    complete_child(manager, child, success=False)
    manager.cancel(controller['id'])
    evidence = manager.directory / 'runs' / child / 'policy-rng.json'
    before = evidence.read_bytes()
    for identifier in (child, controller['id']):
        with pytest.raises(HTTPException, match='恢复仍需') as error:
            manager.delete(identifier)
        assert error.value.status_code == 409
    assert evidence.read_bytes() == before
    # A real resume still reads and verifies the retained failed-task prefix.
    facade.resume(value['id'])
    retry = manager.store.get(manager.queue.get_nowait(), private=True)
    assert child in retry['protocol_task_prefix'].values() and child in checked
    with pytest.raises(HTTPException, match='恢复仍需'):
        manager.delete(child)
    facade.cancel(value['id'])
    lifecycle.delete('protocol_execution', value['id'])
    manager.delete(child)
    assert not evidence.exists()
    assert service._attempts(value['id'])[value['plan']['cases'][0]['case_id']][0]['run_deleted']


def test_completed_task_allows_evidence_cleanup_after_controller_ack(task_setup):
    service, manager, value, _ = task_setup
    controllers = dispatch(task_setup)
    for controller in controllers:
        manager.store.update(controller['id'], status='running')
        for child in controller['protocol_task_children'].values():
            complete_child(manager, child)
        manager.store.update(controller['id'], status='succeeded')
        tasks.record_controller_success(service, controller['id'])
    assert service.get(value['id'])['results_complete']
    first = controllers[0]
    manager.delete(first['id'])
    child = next(iter(first['protocol_task_children'].values()))
    manager.delete(child)
    assert service.get(value['id'])['results_complete']


@pytest.mark.parametrize('cleanup', [False, True])
def test_task_retirement_waits_for_controller_not_only_completed_children(task_setup, cleanup):
    from local_platform.evaluation_lifecycle import bind_evaluation_lifecycle

    service, manager, value, _ = task_setup
    lifecycle, _, _, _, _ = bind_evaluation_lifecycle(manager, service.plans, service, None, None)
    controller = dispatch(task_setup, only_group=True)[0]
    for child in controller['protocol_task_children'].values():
        complete_child(manager, child)
    if cleanup:
        manager.cancel(controller['id'])
        manager._pending_execution_cleanup[controller['id']] = 'synthetic cleanup'
    try:
        with pytest.raises(HTTPException, match='控制器仍在'):
            lifecycle.delete('protocol_execution', value['id'])
    finally:
        manager._pending_execution_cleanup.pop(controller['id'], None)
    assert lifecycle.deleted_at('protocol_execution', value['id']) is None
