"""Shared-ledger integration with synthetic results, not native admission."""
from copy import deepcopy
import hashlib
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
import pytest

from local_platform.evaluation.lifecycle import bind_evaluation_lifecycle, mount_evaluation_lifecycle_api
from local_platform.evaluation_protocols import digest, get_protocol
from local_platform.protocol_plans.service import ProtocolPlanService
from local_platform.runs.manager import Manager
from local_platform.robotwin_serial import service as module
from local_platform.robotwin_serial.api import mount_robotwin_serial_api


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    manager = Manager(tmp_path / "data")
    plans = ProtocolPlanService(manager.directory)
    protocol = get_protocol(module.PROTOCOL_ID)
    plan = plans.create({"name": "Synthetic native RoboTwin", "selection": {
        "protocol_id": module.PROTOCOL_ID, "expected_sha256": protocol["sha256"],
        "configuration_ids": ["stack_blocks_two:easy"], "overrides": {"episodes": 2}}})
    binding = {"binding_path": "/fixture/binding.json", "identity_sha256": "a" * 64,
               "native_python": "/fixture/python", "native_source": "/fixture/source"}
    frozen = {"model_id": "current", "binding": binding, "native": {"stack_blocks_two:easy": {}},
              "ffmpeg": {}, "sha256": digest({"fixture": True})}

    def freeze(self, plan, streams, inputs):
        if inputs["model_id"] != "current":
            raise HTTPException(409, "Unqualified model")
        return deepcopy(frozen)

    monkeypatch.setattr(module.RoboTwinSerialService, "freeze", freeze)
    monkeypatch.setattr(module.RoboTwinSerialService, "prepare_inputs", freeze)
    registry = SimpleNamespace(catalog=lambda: {"id": "current", "name": "Fixture", "status": "READY"})
    raw = module.RoboTwinSerialService(manager, plans, registry, project=tmp_path)
    lifecycle, _, wrapped = bind_evaluation_lifecycle(manager, plans, robotwin_serial_execution=raw)
    service = wrapped['robotwin_serial_execution']
    manager.register_run_handler("robotwin_serial_native", service)
    app = FastAPI()
    mount_robotwin_serial_api(app, service)
    mount_evaluation_lifecycle_api(app, lifecycle)
    manager.compute_lock.start()
    yield manager, service, plan, TestClient(app)
    manager.compute_lock.close()
    manager.store.db.close()


def fake_native(manager, monkeypatch, *, cancel=False):
    def execute(spec, **kwargs):
        run_id = kwargs["ownership"]["run_id"]
        assert kwargs["lease_fds"] and run_id in manager.execution_leases
        assert spec["configuration"] == {"task": "stack_blocks_two", "difficulty": "easy", "episodes": 2, "eval_seed": 0}
        output = Path(spec["cwd"])
        output.mkdir(parents=True)
        if cancel:
            manager.cancel(run_id)
            return {"status": "cancelled", "cases": [], "completed_cases": 0, "metrics": {},
                    "execution_errors": 0, "stop_reason": "cancelled"}
        cases = []
        for index in range(2):
            path = output / f"episode{index}.mp4"
            body = f"synthetic-{index}".encode()
            path.write_bytes(body)
            cases.append({"episode_index": index, "seed": 100000 + index, "success": index == 0,
                          "video": {"path": str(path), "size_bytes": len(body), "sha256": hashlib.sha256(body).hexdigest()}})
        return {"benchmark_id": "robotwin", "status": "completed", "cases": cases, "completed_cases": 2,
                "metrics": {"success": .5}, "execution_errors": 0, "stop_reason": None,
                "video_decode_verified": False, "official_score_comparable": False}
    monkeypatch.setattr(module, "execute", execute)


def create(fixture):
    return fixture[1].create({"plan_id": fixture[2]["id"], "model_id": "current"})


def test_current_protocol_model_and_instruction_count_are_frozen(fixture):
    _, service, plan, client = fixture
    options = client.get('/api/robotwin-serial-executions/options').json()
    assert options['protocol_ids'] == ['robotwin-serial-native.v4']
    assert options['models']['items'][0]['id'] == 'current'
    response = client.post('/api/robotwin-serial-executions', json={'plan_id': plan['id'], 'model_id': 'current'})
    assert response.status_code == 201
    value = response.json()
    assert value['classification'] == 'custom' and value['requested_cases'] == 2
    assert value['streams'][0]['instruction_generator_test_num'] == 2
    assert value['retry_rule'] == module.RETRY and not value['official_score_available']
    assert client.post('/api/robotwin-serial-executions/preview', json={'plan_id': plan['id'], 'model_id': 'old'}).status_code == 409


def test_manager_dispatch_media_ownership_and_deletion_guard(fixture, monkeypatch):
    manager, service, _, client = fixture
    fake_native(manager, monkeypatch)
    value = create(fixture)
    stream = value['streams'][0]
    run_id = service.enqueue(value['id'], stream['stream_id'], {})['streams'][0]['run_id']
    manager.execute(run_id)
    assert service.get(value['id'])['results_complete'] and not manager.execution_leases
    result = service.attempt(value['id'], stream['stream_id'], run_id)['result']
    assert [row['case_id'] for row in result['cases']] == stream['case_ids']
    assert result['metrics'] == {'success': .5}
    path = f"/api/robotwin-serial-executions/{value['id']}/streams/{stream['stream_id']}/attempts/{run_id}/cases/{stream['case_ids'][1]}/videos/"
    assert client.get(path + 'head_camera').content == b'synthetic-1'
    assert client.get(path + 'left_camera').status_code == 404
    assert manager.delete(run_id)['deleted']


def test_cancelled_invocation_keeps_old_attempt_and_restarts_whole_configuration(fixture, monkeypatch):
    manager, service, _, client = fixture
    fake_native(manager, monkeypatch, cancel=True)
    value = create(fixture)
    stream = value['streams'][0]['stream_id']
    first = service.enqueue(value['id'], stream, {})['streams'][0]['run_id']
    manager.execute(first)
    assert service.get(value['id'])['streams'][0]['can_resume']
    second = service.enqueue(value['id'], stream, {}, resume=True)['streams'][0]['run_id']
    assert first != second
    assert client.delete(f"/api/robotwin-serial-executions/{value['id']}").status_code == 409
    fake_native(manager, monkeypatch)
    manager.execute(second)
    assert service.get(value['id'])['results_complete']
    assert service.attempt(value['id'], stream, first)['result']['status'] == 'cancelled'
    assert client.delete(f"/api/robotwin-serial-executions/{value['id']}").status_code == 200


def test_scores_require_complete_default_difficulty(monkeypatch):
    from local_platform.native.execution_service import NativeExecutionService
    streams = [{"task_id": str(i), "difficulty": difficulty, "results_complete": True,
                "metrics": {"success": rate}}
               for i in range(50) for difficulty, rate in (("easy", .75), ("hard", .25))]
    execution = {"protocol_id": module.PROTOCOL_ID, "classification": "complete", "streams": streams}
    monkeypatch.setattr(NativeExecutionService, "_detail", lambda *args: deepcopy(execution))
    service = module.RoboTwinSerialService.__new__(module.RoboTwinSerialService)
    assert service.get("fixture")["metrics"] == {"easy": .75, "hard": .25, "success": .5}
    streams[-1]["results_complete"] = False
    assert service.get("fixture")["metrics"] == {"easy": .75}
    streams.pop()
    execution["classification"] = "official_subset"
    assert service.get("fixture")["metrics"] == {"easy": .75}
    execution["classification"] = "custom"
    assert service.get("fixture")["metrics"] == {}
    execution["protocol_id"] = "robotwin-serial-native.v3"
    assert "default_score_complete" not in service.get("fixture")
