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
from local_platform.integration.bindings import digest
from local_platform.protocol_execution import worker
from local_platform.protocol_execution.bindings import ProtocolExecutionBindings
from local_platform.protocol_execution.contract import select_case, PROFILE, REFERENCE_PROFILE
from local_platform.protocol_execution.native import check_task_files, ReferenceLiberoAdapter, full_state_snapshot
from local_platform.runners.libero import TASK_ENTRIES

TASK = TASK_ENTRIES[0]
REFERENCE_POINT = "gripper0_grip_site_position_robot0_right_hand_orientation"


def request_for(output, *, index=1, capture=True, overrides=None, profile=PROFILE, reference_seed=None):
    changes = {"initial_state_indices": [3, 17], "max_steps": 3, **(overrides or {})}
    frozen = expand_plan(profile, task_ids=[TASK["id"]], overrides=changes)
    case = frozen["cases"][index]
    model = {"id": "model-test", "algorithm": "pi05-libero", "model_kind": "vision_language_action", "status": "READY"}
    fixed = ProtocolExecutionBindings.policy(model,
        {"model_id": model["id"], "model_manifest_sha256": "a" * 64, "weights_sha256": "b" * 64},
        frozen["configurations"][0], case, profile, reference_seed)
    integration = fixed["integration_plan"]
    policy = {"endpoint": "test-only", "scope": {"policy_epoch": "test-epoch"}, "token": "test-only",
        "binding": {"model_id": model["id"], "model_manifest_sha256": "a" * 64,
            "policy_adapter_release_id": "pi05-libero", "io_profile_id": "robot-observation-v1"},
        "integration_plan": integration, "model_identity": fixed}
    return {"schema_version": "libero-protocol-execution-request.v1", "frozen_plan": frozen,
        "case_id": case["case_id"], "runtime_identity": {"sha256": "fake"}, "policy_config": policy,
        "output_dir": str(output), "max_wall_seconds": 60, "capture": capture, "reference_seed": reference_seed}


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
    def __init__(self, case, configuration, integration, protocol, *args):
        self.case = case
        self.configuration, self.protocol = configuration, protocol
        self.steps = 0
        self.closed = False
        self.versions = {"fake": True}
        self.details = {"fake": True}
        self.frozen_reference_state_sha256 = full_state_snapshot(self.state())["sha256"]
        self.last_native_transition = {"done": False}
        self.success_at = None
        self.done_at = None
        self.fail_at = None

    def reset(self, seed, episode):
        assert seed == self.protocol["seed"] and episode == 0
        warmup = self.configuration["warmup_steps"]
        self.episode_metadata = {"init_state_index": self.case["scenario"]["init_state_index"],
            "reference_state_sha256": self.frozen_reference_state_sha256, "warmup_control_steps": warmup,
            "warmup_simulation_time_seconds": warmup / 20, "success_after_warmup": False,
            "restored_full_state": full_state_snapshot(self.state()), "initial_full_state": full_state_snapshot(self.state()),
            "warmup_transitions": [{"step": i, "action": self.configuration["warmup_action"],
                "simulation_time_seconds": i / 20, "native_done": False} for i in range(1, warmup + 1)]}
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
        adapter = FakeAdapter(case, *args)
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
    media = json.loads((tmp_path / "media.json").read_text())
    assert result["capture_mode"] == media["mode"] == "preview"
    assert media["status"] == "complete" and media["frame_count"] == 4 and not media["clips"]


def test_video_encodes_native_observation_copies_without_changing_policy_pixels(tmp_path, fakes, monkeypatch):
    import imageio_ffmpeg
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    monkeypatch.setenv("SIM_PLATFORM_FFMPEG", ffmpeg)
    observation = FakeAdapter.observation
    def colored(self):
        obs = observation(self)
        obs["images"]["agentview"]["data"][:128] = [220, 30, 20]
        obs["images"]["agentview"]["data"][128:] = [20, 30, 220]
        return obs
    monkeypatch.setattr(FakeAdapter, "observation", colored)
    request = {**request_for(tmp_path), "capture_mode": "video"}
    result = worker.execute(request, client_factory=TestClient)
    assert result["execution_status"] == "completed", result["episodes"][0]["error"]
    manifest = json.loads((tmp_path / "media.json").read_text())
    clip = manifest["clips"][0]
    assert manifest["status"] == "complete" and clip["frames"] == 4
    assert clip["simulation_duration_seconds"] == pytest.approx(.15)
    decoded = subprocess.run([ffmpeg, "-v", "error", "-i", str(tmp_path / clip["file"]),
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1"], capture_output=True, timeout=15, check=True)
    frames = np.frombuffer(decoded.stdout, np.uint8).reshape((4, 256, 256, 3))
    assert frames[0, 30, 30, 2] > 200 and frames[0, 230, 30, 0] > 200
    raw = colored(fakes[0])["images"]["agentview"]["data"]
    assert result["episodes"][0]["final_observation"]["images"]["agentview"]["raw_pixels_sha256"] == hashlib.sha256(raw.tobytes()).hexdigest()
    assert len(result["episodes"][0]["images"]) == 4
    assert not list(tmp_path.glob("*.tmp"))


def test_encoder_failure_fails_case_without_publishing_video(tmp_path, fakes, monkeypatch):
    monkeypatch.setenv("SIM_PLATFORM_FFMPEG", "/bin/false")
    result = worker.execute({**request_for(tmp_path), "capture_mode": "video"}, client_factory=TestClient)
    assert result["execution_status"] == "failed" and not result["success"]
    assert result["episodes"][0]["termination"] == "media_error"
    manifest = json.loads((tmp_path / "media.json").read_text())
    assert manifest["status"] == "error" and not manifest["clips"]
    assert not list(tmp_path.glob("*.mp4")) and not list(tmp_path.glob("*.tmp"))


@pytest.mark.parametrize("cancelled", [False, True])
def test_incomplete_recording_keeps_real_preview_but_no_complete_clip(tmp_path, fakes, monkeypatch, cancelled):
    import imageio_ffmpeg
    monkeypatch.setenv("SIM_PLATFORM_FFMPEG", imageio_ffmpeg.get_ffmpeg_exe())
    def stop(*args, **kwargs):
        raise InterruptedError("cancelled during native case") if cancelled else RuntimeError("policy failed")
    monkeypatch.setattr(TestClient, "act_observation", stop)
    result = worker.execute({**request_for(tmp_path), "capture_mode": "video"}, client_factory=TestClient)
    assert result["execution_status"] == "failed" and result["episodes"][0]["steps"] == 0
    manifest = json.loads((tmp_path / "media.json").read_text())
    assert manifest["status"] == ("interrupted" if cancelled else "error")
    assert manifest["frame_count"] == 1 and (tmp_path / "preview.jpg").is_file()
    assert not manifest["clips"] and not list(tmp_path.glob("*.mp4*"))


@pytest.mark.parametrize("field,value", [("warmup_steps", 5), ("controller", "other"), ("robot_id", "other"), ("max_time_seconds", 3)])
def test_unimplemented_custom_rules_remain_blocked(tmp_path, field, value):
    plan = expand_plan(PROFILE, task_ids=[TASK["id"]], overrides={field: value})
    with pytest.raises(ValueError, match="requires native"):
        select_case(plan, plan["cases"][0]["case_id"])


def test_reference_protocol_requires_explicit_model_seed(tmp_path):
    plan = expand_plan("libero-full130-reference.v1", task_ids=[TASK["id"]], overrides={"episodes": 1})
    with pytest.raises(ValueError, match="explicit frozen"):
        select_case(plan, plan["cases"][0]["case_id"])
    before = deepcopy(plan)
    case, config, descriptor = select_case(plan, plan["cases"][0]["case_id"], 81)
    assert descriptor["id"] == REFERENCE_PROFILE and case["policy_seed"] is None
    assert config["warmup_steps"] == 5 and config["max_steps"] == 600 and plan == before


def test_reference_missing_dependency_remains_blocked_with_bound_seed():
    plan = expand_plan(REFERENCE_PROFILE, task_ids=[TASK["id"]], dependency_blockers={"*": ["missing native data"]})
    with pytest.raises(ValueError, match="dependency"):
        select_case(plan, plan["cases"][0]["case_id"], 81)


def test_reference_uses_bound_seed_and_five_unscored_zero_waits(tmp_path, fakes, monkeypatch):
    original = FakeAdapter.reset
    def already_successful(self, *args):
        observation = original(self, *args)
        self.episode_metadata["success_after_warmup"] = True
        self.success_at = 1
        return observation
    monkeypatch.setattr(FakeAdapter, "reset", already_successful)
    request = request_for(tmp_path, profile=REFERENCE_PROFILE, reference_seed=81, capture=False)
    before = deepcopy(request["frozen_plan"])
    result = worker.execute(request, client_factory=TestClient)
    episode = result["episodes"][0]
    assert result["execution_status"] == "completed", episode["error"]
    assert episode["steps"] == 1 and episode["success"] and episode["termination"] == "success"
    assert episode["success_after_warmup"] and episode["warmup_control_steps"] == 5
    assert episode["warmup_simulation_time_seconds"] == .25
    assert all(row["action"] == [0.] * 7 for row in episode["warmup_transitions"])
    assert episode["execution_seed_binding"] == {"policy_seed": 81, "reference_seed": 81,
        "frozen_policy_seed": None, "frozen_eval_seed": None, "rule": "explicit_reference_seed_per_serial_case"}
    assert TestClient.last.opened[2] == 81 and episode["policy_seed"] == 81
    assert result["frozen_case"]["policy_seed"] is None and request["frozen_plan"] == before
    assert result["reference_pipeline_conformance"] == "NOT_VERIFIED"
    assert set(result["reference_adaptations"]) == {"per_case_policy_and_environment_seed",
        "post_warmup_observation", "serial_per_case_policy_reset", "native_camera_256_vs_reference_default_128"}


@pytest.mark.parametrize("tamper", ["warmup_steps", "warmup_action", "max_steps", "seed_binding", "reference_seed"])
def test_reference_policy_conditions_cannot_be_rehashed_to_different_rules(tmp_path, fakes, tamper):
    request = request_for(tmp_path, profile=REFERENCE_PROFILE, reference_seed=81)
    fixed = request["policy_config"]["model_identity"]
    if tamper == "reference_seed":
        request["reference_seed"] = 82
    elif tamper == "seed_binding":
        fixed["protocol"]["protocol_execution"]["seed_binding"]["policy_seed"] = 82
    else:
        fixed["protocol"][tamper] = {"warmup_steps": 10, "warmup_action": [0.] * 6 + [-1.], "max_steps": 2}[tamper]
    fixed["protocol_sha256"] = digest(fixed["protocol"])
    with pytest.raises(ValueError):
        worker.execute(request, client_factory=TestClient)
    assert not fakes


@pytest.mark.parametrize("field", ["action", "simulation_time_seconds", "warmup_control_steps"])
def test_worker_rejects_wrong_actual_wait_evidence(tmp_path, fakes, monkeypatch, field):
    original = FakeAdapter.reset
    def changed(self, *args):
        observation = original(self, *args)
        if field == "warmup_control_steps":
            self.episode_metadata[field] = 10
        else:
            self.episode_metadata["warmup_transitions"][0][field] = [0.] * 6 + [-1.] if field == "action" else 0.
        return observation
    monkeypatch.setattr(FakeAdapter, "reset", changed)
    result = worker.execute(request_for(tmp_path, profile=REFERENCE_PROFILE, reference_seed=81), client_factory=TestClient)
    assert result["execution_status"] == "failed" and result["episodes"][0]["steps"] == 0
    assert "warmup" in result["episodes"][0]["error"]["detail"]


@pytest.mark.parametrize("reference", [True, False])
def test_actual_native_reset_preserves_profile_actions_and_arguments(monkeypatch, reference):
    """Call the real reset implementation against a recording native boundary."""
    from local_platform.benchmarks.libero import LiberoAdapter
    adapter = object.__new__(ReferenceLiberoAdapter if reference else LiberoAdapter)
    count = 5 if reference else 10
    adapter.protocol = {"initial_state_indices": [17], "warmup_steps": count,
                        "warmup_action": [0.] * 6 + [0. if reference else -1.]}
    adapter.initial_states = np.arange(50 * 8).reshape(50, 8)
    events = []
    simulation = NS(data=NS(time=0.), get_state=lambda: adapter.initial_states[17])
    def step(command):
        events.append(("step", command.copy()))
        simulation.data.time += .05
        return {"step": len(events)}, 0., True, {}
    adapter.env = NS(seed=lambda seed: events.append(("seed", seed)),
        reset=lambda: events.append(("reset",)), set_init_state=lambda state: events.append(("state", state.copy())),
        step=step, check_success=lambda: True, sim=simulation,
        env=NS(robots=[NS(controller=NS(use_delta=True, use_ori=True, control_dim=6))]))
    adapter.observation = lambda: adapter.obs
    monkeypatch.setitem(sys.modules, "torch", NS(manual_seed=lambda seed: events.append(("torch_seed", seed))))
    obs = adapter.reset(81, 0)
    assert [item for item in events if item[0] in {"seed", "torch_seed"}] == [("torch_seed", 81), ("seed", 81)]
    restored = next(item[1] for item in events if item[0] == "state")
    np.testing.assert_array_equal(restored, adapter.initial_states[17])
    commands = [item[1] for item in events if item[0] == "step"]
    assert len(commands) == count and all(command.dtype == np.float64 for command in commands)
    assert all(command.tolist() == adapter.protocol["warmup_action"] for command in commands)
    assert adapter.time_origin == pytest.approx(count / 20) and adapter.steps == 0
    assert obs == {"step": len(events)}
    assert adapter.episode_metadata["reference_state_sha256"] == hashlib.sha256(np.asarray(restored, dtype="<f8").tobytes()).hexdigest()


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


def test_wrong_action_sample_period_fails_policy_before_native_step(tmp_path, fakes, monkeypatch):
    request = request_for(tmp_path, capture=False)
    original = TestClient.act_observation
    def wrong_period(self, *args, **kwargs):
        prediction = original(self, *args, **kwargs)
        prediction.action["sample_period_s"] = .1
        return prediction
    steps = []
    def forbidden_step(self, command):
        steps.append(command)
        raise AssertionError("A policy with the wrong sample period must not reach native control")
    monkeypatch.setattr(TestClient, "act_observation", wrong_period)
    monkeypatch.setattr(FakeAdapter, "step", forbidden_step)
    result = worker.execute(request, client_factory=TestClient)
    episode = result["episodes"][0]
    assert result["execution_status"] == "failed" and episode["termination"] == "policy_error"
    assert "sample period differs from the frozen physical IO contract" in episode["error"]["detail"]
    assert episode["control_steps"] == 0 and steps == [] and fakes[0].steps == 0
    assert episode["trace"]["rows"] == 0 and (tmp_path / episode["trace"]["path"]).read_bytes() == b""
    assert fakes[0].closed and TestClient.last.closed and TestClient.last.closed_episode == request["case_id"]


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
