"""Execution/trace contracts with real bridges and deterministic fake simulators."""
import copy
import hashlib
import json
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.models import policy_client as policy_client
from local_platform.benchmarks.base import NativeAdapter, NativeStep
from local_platform.integration.bindings import digest, resolve_binding, make_evaluation_protocol
from local_platform.runners import model_evaluation as runner


def inputs(benchmark="libero", episodes=2, task_id="test-task"):
    model = dict(id="test-model", algorithm="pi05-libero", status="READY", model_kind="vision_language_action")
    task = dict(id=task_id, benchmark_id=benchmark, suite="libero_spatial" if benchmark == "libero" else "test",
                max_episode_steps=3, supported_robots=["panda"], default_robot="panda")
    options = dict(episodes=episodes, max_steps=3, seed=42, init_state_index=7)
    plan = resolve_binding(model, task, options)
    protocol = make_evaluation_protocol(model, task, options, plan)
    spec = dict(benchmark=benchmark, task=task["id"], backend=protocol["backend_id"], policy="registered_model",
                model_id=model["id"], **options)
    config = dict(endpoint="127.0.0.1:12345", scope={"policy_epoch": "test-epoch"}, binding={"model_id": model["id"]},
        token="test", integration_plan=plan, model_identity=dict(model_manifest_sha256="a" * 64, weights_sha256="b" * 64,
            protocol=protocol, protocol_sha256=digest(protocol), integration_plan=copy.deepcopy(plan)))
    return spec, config


@pytest.fixture
def harness(monkeypatch, tmp_path):
    state = SimpleNamespace(resets=[], clients=[], opened=[], closed=[], calls=[], commands=[], emitted=[],
                            success_step=None, stop_on_success=True, policy_error=None, error_after=0,
                            physical_time=True, sample_period_s=.05)
    class Adapter(NativeAdapter):
        def reset(self, seed, episode):
            state.resets.append((seed, episode))
            self.steps = 0
            self.stop_on_success = state.stop_on_success
            self.episode_metadata = {}
            return self.observation()
        def observation(self):
            return dict(schema_version="robot-observation.v1",
                images={"front": {"data": np.full((256, 256, 3), self.steps, np.uint8), "role": "front", "orientation": "upright"}},
                state={"arm": {"kind": "ee_pose", "values": [self.steps * .001, 0., .3, 0., 0., 0., 1.],
                               "frame": self.plan["target"]["frame"], "reference_point": self.plan["target"]["reference_point"], "units": "m,xyzw"},
                       "gripper": {"kind": "gripper_opening", "values": [.5], "units": "fraction"}},
                frames={"world_from_robot_base": np.eye(4)}, instruction="native task",
                provenance={"benchmark": self.plan["benchmark_id"], "robot": self.plan["robot_id"], "controlled_arm": self.plan["controlled_arm"]})
        def state(self):
            return np.array([self.steps * .001, 0., .3, 0., 0., 0., 1., .5], np.float32)
        def step(self, command):
            self.steps += 1
            state.commands.append(command)
            success = self.steps == state.success_step
            groups = {group["name"]: group for group in command["groups"]}
            return NativeStep(.25, success, success and state.stop_on_success, False,
                np.array([*groups["arm"]["values"], (1. - groups["gripper"]["values"][0]) / 2.]),
                self.steps * .137 if state.physical_time else 0., self.steps * 137,
                {"action_accepted": True, "action_rejected": False, "clipped": False, "conversion": {}})
        def close(self): state.adapter_closed = True
    class Client:
        def __init__(self, *args):
            self.plan = args[-1]
            state.clients.append(self)
        def describe(self): return {}
        def open_episode(self, env, episode, policy_seed):
            assert 1 <= len(episode) <= 128
            state.opened.append((env, episode, policy_seed)); return "context-" + episode
        def close_episode(self, *args): state.closed.append(args)
        def close(self): state.client_closed = True
        def act_observation(self, context, env, episode, sequence, obs, **kwargs):
            state.calls.append((episode, sequence, copy.deepcopy(obs)))
            if state.policy_error and sequence > state.error_after:
                raise state.policy_error
            action = {"schema_version": "robot-action.v1", "sample_period_s": state.sample_period_s,
                "groups": [{"name": "arm", "kind": "ee_delta_pose", "values": [.05, 0., 0., 0., 0., 0.],
                            "frame": self.plan["target"]["frame"], "reference_point": self.plan["target"]["reference_point"],
                            "reference": "measured", "units": "m,rad"},
                           {"name": "gripper", "kind": "gripper_direction", "values": [-1.], "units": "direction", "positive": "close"}],
                "source": {"profile": "libero-panda-osc-command-v1", "values": [1., 0, 0, 0, 0, 0, -1.]}}
            horizon = self.plan["execution_horizon"]
            action["source_observation_seq"] = sequence - (sequence - 1) % horizon
            return policy_client.PolicyStep(action, 7, "c" * 64,
                sequence, "chunk-" + str((sequence - 1) // horizon), (sequence - 1) % horizon,
                self.plan["prediction_horizon"], horizon, "robot-action-v1")
    monkeypatch.setattr(policy_client, "PolicyClientV2", Client)
    monkeypatch.setattr(runner, "create_adapter", lambda *args: Adapter(*args))
    # Other suites legitimately import these while testing model services; this
    # isolated runner test models a fresh worker process.
    import sys
    for name in ("local_platform.policy_adapter", "local_platform.vla.pi05", "local_platform.vla.groot17", "local_platform.vla.oft", "safetensors"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    state.run = lambda spec, config: runner.run(spec, lambda kind, **values: state.emitted.append((kind, values)),
        lambda trajectory, episode, step, observation: trajectory.append((episode, step)), config, output_dir=tmp_path)
    state.trace = tmp_path / "policy-actions.jsonl"
    return state


def test_failed_tasks_still_complete_native_evaluation_and_trace(harness):
    spec, config = inputs()
    episodes, trajectory, versions, provenance = harness.run(spec, config)
    assert harness.resets == [(42, 0), (43, 1)]
    assert len(harness.opened) == len(harness.closed) == 2
    assert harness.adapter_closed and harness.client_closed
    assert all(row["outcome"] == "TASK_FAILURE" and not row["success"] and row["truncated"] for row in episodes)
    assert all(row["steps"] == 3 and row["physics_steps"] == 411 for row in episodes)
    assert episodes[0]["simulation_duration_seconds"] == pytest.approx(.411)
    assert len({row["case_id"] for row in episodes}) == 2
    rows = [json.loads(line) for line in harness.trace.read_text().splitlines()]
    assert len(rows) == sum(row["steps"] for row in episodes) == 6
    assert rows[0]["source_action"] == [1, 0, 0, 0, 0, 0, -1]
    assert rows[0]["action"] == pytest.approx([.05, 0, 0, 0, 0, 0, 1])
    assert rows[0]["simulation_time_seconds"] == .137  # never training-rate .05
    assert rows[0]["physics_steps"] == 137
    assert provenance["action_trace"]["sha256"] == hashlib.sha256(harness.trace.read_bytes()).hexdigest()
    assert provenance["action_trace"]["row_count"] == 6
    assert provenance["action_trace"]["schema"] == "model-executed-actions.v3"
    assert rows[0]["semantic_action"]["groups"][0]["kind"] == "ee_delta_pose"
    assert rows[0]["conversion_diagnostics"]["action_accepted"] is True
    assert provenance["case_coverage"] == 1 and provenance["comparison_scope"] == "experimental_transfer"
    assert [call[1] for call in harness.calls] == [1, 2, 3, 1, 2, 3]
    assert [call[2]["images"]["front"]["data"][0, 0, 0] for call in harness.calls] == [0, 1, 2, 0, 1, 2]
    assert all("agentview_image" not in call[2] for call in harness.calls)


def test_native_success_stops_and_does_not_invent_extra_actions(harness):
    harness.success_step = 2
    episodes, _, _, provenance = harness.run(*inputs(episodes=1))
    assert episodes[0]["success"] and episodes[0]["native_success"] and episodes[0]["outcome"] == "SUCCESS"
    assert episodes[0]["steps"] == provenance["action_trace"]["row_count"] == 2


def test_transient_success_keeps_final_success_separate(harness):
    harness.success_step, harness.stop_on_success = 1, False
    episodes, _, _, _ = harness.run(*inputs("libero", episodes=1))
    assert episodes[0]["success"] and not episodes[0]["success_at_end"]
    assert episodes[0]["steps"] == 3


def test_accepted_policy_error_counts_case_without_fabricated_step(harness):
    from local_platform.rpc import policy_pb2 as p
    harness.policy_error = policy_client.PolicyError(p.Error(code="POLICY_ERROR", detail="native model failure", command_accepted=True))
    episodes, _, _, provenance = harness.run(*inputs(episodes=1))
    assert episodes[0]["outcome"] == "POLICY_ERROR" and episodes[0]["steps"] == 0
    assert harness.trace.read_text() == "" and provenance["case_coverage"] == 1
    assert harness.closed and harness.adapter_closed and harness.client_closed


def test_policy_error_after_transient_native_success_preserves_evidence(harness):
    from local_platform.rpc import policy_pb2 as p
    harness.success_step, harness.stop_on_success, harness.error_after = 1, False, 1
    harness.policy_error = policy_client.PolicyError(p.Error(code="POLICY_ERROR", detail="second inference fails", command_accepted=True))
    episodes, _, _, _ = harness.run(*inputs("libero", episodes=1))
    assert episodes[0]["outcome"] == "POLICY_ERROR" and not episodes[0]["success"]
    assert episodes[0]["native_success"] and episodes[0]["success_at_end"]
    assert episodes[0]["steps"] == 1


def test_transport_failure_remains_failed_run_and_closes_context(harness):
    harness.policy_error = RuntimeError("transport is gone")
    with pytest.raises(RuntimeError, match="transport"):
        harness.run(*inputs(episodes=1))
    assert not harness.trace.exists() and harness.closed and harness.adapter_closed and harness.client_closed


def test_zero_simulation_progress_is_rejected(harness):
    harness.physical_time = False
    with pytest.raises(RuntimeError, match="advance finite simulation time"):
        harness.run(*inputs(episodes=1))
    assert not harness.trace.exists() and harness.closed


def test_wrong_action_sample_period_is_rejected_before_native_step(harness):
    spec, config = inputs("libero", episodes=1)
    assert config["integration_plan"]["source_control_frequency_hz"] == 20
    harness.sample_period_s = .1  # Valid physical action JSON, wrong frozen 20 Hz contract.
    with pytest.raises(RuntimeError, match="sample period differs from the frozen physical IO contract"):
        harness.run(spec, config)
    assert len(harness.calls) == 1 and harness.commands == []
    assert not harness.trace.exists()
    assert harness.closed and harness.adapter_closed and harness.client_closed


@pytest.mark.parametrize("change", ["spec", "protocol", "plan", "fixed_plan", "protocol_profile"])
def test_frozen_protocol_and_binding_cannot_drift(change):
    spec, config = inputs()
    if change == "spec": spec["max_steps"] += 1
    elif change == "protocol": config["model_identity"]["protocol"]["seed"] += 1
    elif change == "plan": config["integration_plan"]["controlled_arm"] = "left"
    elif change == "protocol_profile":
        config["model_identity"]["protocol"]["io_profile_id"] = "libero-model-input-v1"
        config["model_identity"]["protocol_sha256"] = digest(config["model_identity"]["protocol"])
    else: config["model_identity"]["integration_plan"]["controlled_arm"] = "left"
    with pytest.raises(ValueError): runner._validate_protocol(spec, config)


def test_all_registered_libero_cases_have_bounded_unique_rpc_ids():
    from pathlib import Path
    catalog = json.loads((Path(__file__).resolve().parents[2] / "config/runtime-specs/libero/tasks.json").read_text())
    names = [f'libero:{task["id"]}:episode-50:seed-2147483647:init-49' for task in catalog["tasks"]]
    assert any(len(name) > 128 for name in names)
    identifiers = [runner.rpc_episode_id(name) for name in names]
    assert len(set(identifiers)) == len(names)
    assert all(len(identifier) == 69 for identifier in identifiers)
    assert identifiers == [runner.rpc_episode_id(name) for name in names]


def test_long_real_libero_task_name_uses_same_short_rpc_identity_everywhere(harness):
    name = "LIVING_ROOM_SCENE5_put_the_white_mug_on_the_left_plate_and_put_the_yellow_and_white_mug_on_the_right_plate"
    episodes, _, _, _ = harness.run(*inputs("libero", episodes=1, task_id=name))
    episode = episodes[0]
    assert len(episode["case_id"]) > 128 and name in episode["case_id"]
    assert harness.opened[0][1] == episode["rpc_episode_id"]
    assert harness.closed[0][2] == episode["rpc_episode_id"]
    assert all(call[0] == episode["rpc_episode_id"] for call in harness.calls)
    rows = [json.loads(line) for line in harness.trace.read_text().splitlines()]
    assert all(row["rpc_episode_id"] == episode["rpc_episode_id"] for row in rows)
    assert [row["chunk_offset"] for row in rows] == [0, 1, 2]


def test_runner_emits_evidence_that_passes_control_plane_verification(harness):
    from local_platform.evaluation.results import verify_integrated_trace
    episodes, _, _, provenance = harness.run(*inputs(episodes=1))
    verify_integrated_trace(harness.trace, {"episodes": episodes, "provenance": provenance})
