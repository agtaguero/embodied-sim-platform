"""Frozen case preservation, fail-closed control, and opt-in real LIBERO physics."""
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace as NS

import numpy as np
import pytest

from local_platform.benchmarks.base import NativeStep, observation_envelope
from local_platform.evaluation_protocols import expand_plan
from local_platform.integration.bindings import resolve_binding, make_evaluation_protocol, digest
from local_platform.protocol_execution import worker
from local_platform.protocol_execution.contract import select_case
from local_platform.protocol_execution.native import check_task_files
from local_platform.runners.libero import TASK_ENTRIES

TASK = TASK_ENTRIES[0]
REFERENCE_POINT = "gripper0_grip_site_position_robot0_right_hand_orientation"


def request_for(output, *, index=1, capture=True, overrides=None):
    changes = {"initial_state_indices": [3, 17], "max_steps": 3, **(overrides or {})}
    frozen = expand_plan("libero-full130-platform-adapter.v1", task_ids=[TASK["id"]], overrides=changes)
    case = frozen["cases"][index]
    model = {"id": "model-test", "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY"}
    task = {"id": TASK["id"], "benchmark_id": "libero", "suite": TASK["suite"]}
    integration = resolve_binding(model, task)
    protocol = make_evaluation_protocol(model, task, {"episodes": 1, "seed": case["policy_seed"],
        "max_steps": changes["max_steps"], "init_state_index": case["scenario"]["init_state_index"]}, integration)
    policy = {"endpoint": "test-only", "scope": {"policy_epoch": "test-epoch"}, "token": "test-only",
        "binding": {"model_id": model["id"], "model_manifest_sha256": "a" * 64,
            "policy_adapter_release_id": "pi05-libero", "io_profile_id": "robot-observation-v1"},
        "integration_plan": integration, "model_identity": {"model_id": model["id"], "model_manifest_sha256": "a" * 64,
            "weights_sha256": "b" * 64, "integration_plan": integration, "protocol": protocol, "protocol_sha256": digest(protocol)}}
    return {"schema_version": "libero-protocol-execution-request.v1", "frozen_plan": frozen,
        "case_id": case["case_id"], "runtime_identity": {"sha256": "fake"}, "policy_config": policy,
        "output_dir": str(output), "max_wall_seconds": 60, "capture": capture}


def action():
    return {"schema_version": "robot-action.v1", "sample_period_s": .05, "groups": [
        {"name": "arm", "kind": "ee_delta_pose", "values": [0.] * 6, "frame": "world",
         "reference_point": REFERENCE_POINT, "reference": "measured", "units": "m,rad"},
        {"name": "gripper", "kind": "gripper_direction", "values": [-1.], "positive": "close", "units": "direction"}]}


class TestClient:
    __test__ = False
    last = None
    fail_at = None

    def __init__(self, *args):
        type(self).last = self
        self.opened = self.closed_episode = None
        self.closed = False

    def describe(self, **kwargs):
        return NS(prediction_horizon=10, execution_horizon=5)

    def open_episode(self, env, episode_id, *, policy_seed, **kwargs):
        self.opened = (env, episode_id, policy_seed)
        return "context"

    def act_observation(self, context, env, episode_id, sequence, obs, **kwargs):
        assert self.opened[1] == episode_id
        if sequence == self.fail_at:
            raise RuntimeError("synthetic policy failure")
        return NS(action=action(), action_profile="robot-action-v1", prediction_compute_ns=100 if sequence % 5 == 1 else 0,
            chunk_offset=(sequence - 1) % 5, chunk_id=f"chunk-{(sequence - 1) // 5}", prediction_horizon=10,
            execution_horizon=5, inference_seq=sequence, payload_sha256="c" * 64)

    def close_episode(self, context, env, episode_id, **kwargs):
        self.closed_episode = episode_id

    def close(self):
        self.closed = True


class FakeAdapter:
    def __init__(self, case, *args):
        self.case = case
        self.steps = 0
        self.closed = False
        self.versions = {"fake": True}
        self.details = {"fake": True}
        self.frozen_reference_state_sha256 = "e" * 64
        self.last_native_transition = {"done": False}
        self.success_at = None
        self.done_at = None
        self.fail_at = None

    def reset(self, seed, episode):
        assert seed == self.case["policy_seed"] and episode == 0
        self.episode_metadata = {"init_state_index": self.case["scenario"]["init_state_index"],
            "reference_state_sha256": "e" * 64, "warmup_control_steps": 10,
            "warmup_simulation_time_seconds": .5, "success_after_warmup": False}
        return self.observation()

    def observation(self):
        image = np.full((256, 256, 3), self.steps, np.uint8)
        return observation_envelope(images={
            "agentview": {"data": image, "role": "front", "orientation": "libero_raw"},
            "robot0_eye_in_hand": {"data": image + 1, "role": "wrist", "orientation": "libero_raw"}},
            position=[.1, .2, .3], quaternion=[0, 0, 0, 1], frame="world", reference_point=REFERENCE_POINT,
            gripper_open=1., world_from_robot_base=np.eye(4), instruction="Put objects in the basket",
            provenance={"benchmark": "libero", "robot": "Panda", "controlled_arm": "right"})

    def step(self, command):
        if self.steps + 1 == self.fail_at:
            raise RuntimeError("synthetic environment failure")
        self.steps += 1
        success = self.steps == self.success_at
        self.last_native_transition = {"done": self.steps == self.done_at}
        return NativeStep(1. if success else 0., success, success or self.last_native_transition["done"], False,
            np.array([0., 0., 0., 0., 0., 0., -1.]), self.steps * .05, self.steps * 25, {})

    def state(self):
        return np.array([.1, .2, .3, 0, 0, 0, 1, 1])

    def close(self):
        self.closed = True


@pytest.fixture
def fakes(monkeypatch):
    # These unit tests run in pytest's shared interpreter; production workers
    # start fresh. Restore imported model modules after each isolated fake run.
    for name in ("local_platform.policy_adapter", "local_platform.vla.pi05",
                 "local_platform.vla.groot17", "local_platform.vla.oft"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    adapters = []
    def create(case, *args):
        adapter = FakeAdapter(case)
        adapters.append(adapter)
        return adapter
    monkeypatch.setattr(worker, "runtime_identity", lambda *args: {"sha256": "fake"})
    monkeypatch.setattr(worker, "create_adapter", create)
    monkeypatch.setattr(TestClient, "fail_at", None)
    return adapters


def test_worker_rejects_model_import_in_environment_process(tmp_path, fakes, monkeypatch):
    monkeypatch.setitem(sys.modules, "local_platform.vla.pi05", NS())
    result = worker.execute(request_for(tmp_path, capture=False), client_factory=TestClient)
    assert result["execution_status"] == "failed" and not result["success"]
    assert "imported model loading code" in result["episodes"][0]["error"]["detail"]


def test_frozen_nonconsecutive_case_and_seed_survive_worker(tmp_path, fakes):
    request = request_for(tmp_path)
    result = worker.execute(request, client_factory=TestClient)
    case = request["frozen_plan"]["cases"][1]
    episode = result["episodes"][0]
    assert result["execution_status"] == "completed" and not result["success"]
    assert result["classification"] == "custom" and result["official_score_available"] is False
    assert episode["outcome"] == "TASK_FAILURE" and episode["truncated"]
    assert episode["case_id"] == case["case_id"] == TestClient.last.opened[1]
    assert episode["configuration_id"] == case["configuration_id"]
    assert episode["init_state_index"] == 17 and episode["policy_seed"] == 43
    assert TestClient.last.opened[2] == 43
    assert episode["control_steps"] == 3 and episode["warmup_control_steps"] == 10
    assert episode["actual_forward_chunks"] == 1 and episode["prediction_compute_ns"] == 100
    assert episode["simulation_time_seconds"] == pytest.approx(.15)
    assert episode["warmup_simulation_time_seconds"] == .5
    assert len(episode["images"]) == 4 and TestClient.last.closed and fakes[0].closed
    trace = (tmp_path / episode["trace"]["path"]).read_bytes()
    assert hashlib.sha256(trace).hexdigest() == episode["trace"]["sha256"]
    assert len(trace.splitlines()) == 3
    assert all(json.loads(row)["case_id"] == case["case_id"] for row in trace.splitlines())
    assert episode["initial_observation"]["images"]["agentview"]["raw_pixels_sha256"] != episode["final_observation"]["images"]["agentview"]["raw_pixels_sha256"]


@pytest.mark.parametrize("field,value", [("warmup_steps", 5), ("controller", "other"), ("robot_id", "other"), ("max_time_seconds", 3)])
def test_unimplemented_custom_rules_remain_blocked(tmp_path, field, value):
    request = request_for(tmp_path, overrides={field: value})
    with pytest.raises(ValueError, match="requires native"):
        select_case(request["frozen_plan"], request["case_id"])


def test_reference_protocol_stays_blocked(tmp_path):
    plan = expand_plan("libero-full130-reference.v1", task_ids=[TASK["id"]], overrides={"episodes": 1})
    with pytest.raises(ValueError, match="reference protocols remain BLOCKED"):
        select_case(plan, plan["cases"][0]["case_id"])


@pytest.mark.parametrize("tamper", ["case", "seed", "index", "runtime", "integration", "request_binding"])
def test_worker_rejects_changed_case_policy_or_runtime(tmp_path, fakes, tamper):
    request = request_for(tmp_path)
    if tamper == "case":
        request["case_id"] = "case-" + "0" * 64
    elif tamper == "runtime":
        request["runtime_identity"] = {"changed": True}
    elif tamper == "integration":
        request["policy_config"]["binding"]["model_id"] = "other-model"
    elif tamper == "request_binding":
        request["integration_plan"] = {"changed": True}
    else:
        fixed = request["policy_config"]["model_identity"]
        fixed["protocol"]["seed" if tamper == "seed" else "init_state_index"] = 0
        fixed["protocol_sha256"] = digest(fixed["protocol"])
    with pytest.raises(ValueError):
        worker.execute(request, client_factory=TestClient)
    assert not fakes


def test_full_snapshot_path_bytes_are_verified(tmp_path, fakes):
    request = request_for(tmp_path / "out", capture=False)
    plan = request.pop("frozen_plan")
    content = worker.encode(plan)
    path = tmp_path / "plan.json"
    path.write_bytes(content)
    request.update(frozen_plan_path=str(path), frozen_plan_sha256=hashlib.sha256(content).hexdigest())
    result = worker.execute(request, client_factory=TestClient)
    assert result["plan_sha256"] == plan["sha256"] and result["episodes"][0]["images"] == {}
    path.write_bytes(content + b" ")
    with pytest.raises(ValueError, match="file bytes differ"):
        worker.inputs(request)


@pytest.mark.parametrize("failure", ["policy", "environment", "cancelled"])
def test_partial_failure_and_cancellation_never_become_success(tmp_path, fakes, monkeypatch, failure):
    request = request_for(tmp_path, capture=False)
    if failure == "policy":
        monkeypatch.setattr(TestClient, "fail_at", 2)
    else:
        original = FakeAdapter.step
        def step(self, command):
            if self.steps == 1:
                raise InterruptedError("cancelled") if failure == "cancelled" else RuntimeError("bad native step")
            return original(self, command)
        monkeypatch.setattr(FakeAdapter, "step", step)
    result = worker.execute(request, client_factory=TestClient)
    episode = result["episodes"][0]
    assert result["execution_status"] == "failed" and not result["success"]
    assert episode["outcome"] == "EXECUTION_ERROR" and episode["control_steps"] == 1
    assert episode["termination"] == (failure if failure == "cancelled" else failure + "_error")
    assert fakes[0].closed and TestClient.last.closed


@pytest.mark.parametrize("success", [True, False])
def test_native_done_is_preserved_separately_from_success(tmp_path, fakes, monkeypatch, success):
    original = FakeAdapter.__init__
    def init(self, *args):
        original(self, *args)
        self.success_at = 2 if success else None
        self.done_at = None if success else 2
    monkeypatch.setattr(FakeAdapter, "__init__", init)
    result = worker.execute(request_for(tmp_path, capture=False), client_factory=TestClient)
    episode = result["episodes"][0]
    assert episode["success"] is success and episode["steps"] == 2 and episode["terminated"]
    rows = [json.loads(row) for row in (tmp_path / "policy-actions.jsonl").read_text().splitlines()]
    assert rows[-1]["native_done"] is not success
    assert episode["termination"] == ("success" if success else "native_done")


def test_task_byte_check_precedes_untrusted_saved_state_loading(tmp_path):
    request = request_for(tmp_path)
    config = request["frozen_plan"]["configurations"][0]
    for field in ("task_definition", "initial_states"):
        path = tmp_path / config[field]["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"changed bytes, never load pickle")
    with pytest.raises(ValueError, match="task_definition bytes"):
        check_task_files(config, tmp_path)


def test_runtime_drift_after_native_steps_fails_case(tmp_path, fakes, monkeypatch):
    calls = []
    def identity(*args):
        calls.append(1)
        return {"sha256": "fake" if len(calls) == 1 else "changed"}
    monkeypatch.setattr(worker, "runtime_identity", identity)
    result = worker.execute(request_for(tmp_path, capture=False), client_factory=TestClient)
    assert result["execution_status"] == "failed" and result["episodes"][0]["steps"] == 3
    assert result["episodes"][0]["termination"] == "environment_error"


@pytest.mark.skipif(os.environ.get("SIM_PLATFORM_TEST_LIBERO_NATIVE") != "1", reason="explicit native LIBERO environment required")
def test_real_libero_saved_state_warmup_cameras_and_control(tmp_path):
    """No model: deterministic test client drives the real unchanged Panda adapter."""
    root = Path(__file__).resolve().parents[1]
    python = os.environ["SIM_PLATFORM_LIBERO_PYTHON"]
    source = os.environ["SIM_PLATFORM_LIBERO_SOURCE"]
    request = request_for(tmp_path, overrides={"max_steps": 2})
    request.update(source_path=source, max_wall_seconds=180)
    path = tmp_path / "test-request.json"
    path.write_bytes(worker.encode(request))
    script = '''import json, sys
from pathlib import Path
from test_protocol_execution_native import TestClient
from local_platform.protocol_execution import worker
request = json.loads(Path(sys.argv[1]).read_text())
request['runtime_identity'] = worker.runtime_identity(request['source_path'])
result = worker.execute(request, client_factory=TestClient)
Path(request['output_dir'], 'native-result.json').write_bytes(worker.encode(result))
assert result['execution_status'] == 'completed', result['episodes'][0]['error']
'''
    env = dict(os.environ, PYTHONPATH=str(root / "tests") + os.pathsep + str(root), MUJOCO_GL="egl",
        PYOPENGL_PLATFORM="egl", OMP_NUM_THREADS="2", MKL_NUM_THREADS="2",
        NUMBA_CACHE_DIR=str(tmp_path / "numba-cache"), MPLCONFIGDIR=str(tmp_path / "matplotlib-config"))
    completed = subprocess.run([python, "-c", script, str(path)], cwd=root, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=240)
    assert completed.returncode == 0, completed.stdout[-8000:]
    result = json.loads((tmp_path / "native-result.json").read_text())
    episode = result["episodes"][0]
    assert episode["init_state_index"] == 17 and episode["policy_seed"] == 43
    assert episode["steps"] == 2 and episode["warmup_control_steps"] == 10
    assert episode["warmup_simulation_time_seconds"] == pytest.approx(.5)
    assert episode["simulation_time_seconds"] == pytest.approx(.1)
    assert episode["actual_forward_chunks"] == 1 and episode["physics_steps"] == 50
    assert len(episode["images"]) == 4 and episode["reference_state_sha256"]
    assert episode["initial_state_file_sha256"] == TASK["init_state_sha256"]
    assert set(episode["initial_observation"]["images"]) == {"agentview", "robot0_eye_in_hand"}
