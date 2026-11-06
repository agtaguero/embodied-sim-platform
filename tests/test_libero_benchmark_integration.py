"""Exercise the real versioned profile through existing task APIs and Manager."""
from local_platform.evaluation_protocols import get_protocol
from local_platform.protocol_execution.contract import BENCHMARK_PROFILE
from test_protocol_execution_service import setup


def create_task(setup):
    service, manager, plans, client, request, *_ = setup
    protocol = get_protocol(BENCHMARK_PROFILE)
    record = plans.create({"name": "benchmark lifecycle fixture", "selection": {
        "protocol_id": BENCHMARK_PROFILE, "expected_sha256": protocol["sha256"],
        "configuration_ids": [protocol["configurations"][0]["id"]], "overrides": {"episodes": 2, "max_steps": 2}}})
    value = service.create({**request, "plan_id": record["id"]})
    assert value["status"] == "READY" and value["execution_mode"] == "persistent_task_session"
    service.execute(value["id"])
    controller = manager.store.get(manager.queue.get_nowait(), private=True)
    assert manager.queue.empty() and controller["protocol_task_controller"]
    return service, manager, value, controller


def test_queued_controller_cancel_finishes_children_and_allows_resume(setup):
    service, manager, execution, controller = create_task(setup)
    manager.cancel(controller["id"])
    cases = service.cases(execution["id"])["items"]
    assert len(cases) == 2 and all(case["status"] == "cancelled" for case in cases)
    assert service.get(execution["id"])["can_resume"]
    service.resume(execution["id"])
    replacement = manager.store.get(manager.queue.get_nowait(), private=True)
    assert replacement["id"] != controller["id"] and replacement["protocol_task_controller"]
    assert all(len(history) == 2 for history in service._attempts(execution["id"]).values())


def test_cancel_child_stops_queued_parent_and_siblings(setup):
    service, manager, execution, controller = create_task(setup)
    child = next(iter(controller["protocol_task_children"].values()))
    manager.cancel(child)
    assert manager.store.get(controller["id"])["status"] == "cancelled"
    assert all(case["status"] == "cancelled" for case in service.cases(execution["id"])["items"])


def test_deleting_terminal_controller_does_not_strand_child_cleanup(setup):
    service, manager, execution, controller = create_task(setup)
    manager.cancel(controller["id"])
    manager.delete(controller["id"])
    for child in controller["protocol_task_children"].values():
        assert manager.delete(child)["deleted"]
    assert all(case["run_deleted"] for case in service.cases(execution["id"])["items"])
