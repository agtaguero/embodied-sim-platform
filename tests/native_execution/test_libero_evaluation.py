"""Runner accounting and isolation tests; native/model integration is separate."""
import copy
import hashlib
import json
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pytest

from local_platform.runners import libero_evaluation as runner
from local_platform.integration import native_profile as profile
from local_platform.models import policy_client as policy_client


def inputs(episodes=1, index=7):
    protocol = profile.protocol(runner.native.TASK_IDS[0], index, episodes)
    spec = {key: protocol[key + "_id"] for key in ("benchmark", "task", "backend")}
    spec.update({key: protocol[key] for key in ("episodes", "max_steps", "seed", "init_state_index")})
    spec.update(policy="registered_model", model_id="test-model")
    config = {"endpoint": "127.0.0.1:12345", "token": "test", "scope": {"policy_epoch": "epoch"},
              "binding": {"model_id": "test-model"}, "model_identity": {
                  "model_manifest_sha256": "a" * 64, "weights_sha256": "b" * 64,
                  "protocol": protocol,
                  "protocol_sha256": hashlib.sha256(runner._canonical(protocol).encode()).hexdigest()}}
    return spec, config


@pytest.fixture
def harness(monkeypatch, tmp_path):
    # This harness replaces the native engine; hardware lease binding has its
    # own device tests and must not initialize a real driver in accounting tests.
    monkeypatch.setattr('local_platform.native.allocated_resources.configure_worker', lambda *args: None)
    state = SimpleNamespace(success_step=2, error=None, describe_error=None, envs=[], clients=[],
                            frames=[], raw=[], opened=[], closed=[], media_episodes=[], events=[])
    image = np.zeros((256, 256, 3), dtype=np.uint8)
    image[:128, :, 0] = 7
    image[128:, :, 1] = 11
    state.image = image
    source = tmp_path / "source"
    package = source / "libero/libero"
    config_file = tmp_path / "config.yaml"
    package.mkdir(parents=True)
    bddl_file = tmp_path / "case.bddl"
    bddl_file.write_text("test fixture, not native benchmark evidence")
    init_file = package / "init_files/test/states.pt"
    init_file.parent.mkdir(parents=True)
    init_file.write_text("mock states loader, never deserialized")
    native_package = ModuleType("libero.libero")
    native_package.__file__ = str(package / "__init__.py")
    native_package.config_file = str(config_file)
    task = SimpleNamespace(name=runner.native.TASK_IDS[0], language="native instruction", problem_folder="libero_10",
        bddl_file=runner.native.TASK_IDS[0] + ".bddl", init_states_file=runner.native.TASK_IDS[0] + ".pruned_init")
    suite = SimpleNamespace(get_task_names=lambda: runner.native.TASK_IDS,
        get_task=lambda index: task, get_task_bddl_file_path=lambda index: str(bddl_file),
        get_task_init_states=lambda index: [np.array([i, .5]) for i in range(50)])
    benchmark = ModuleType("libero.libero.benchmark")
    benchmark.get_benchmark_dict = lambda: {"libero_10": lambda **kwargs: suite}
    native_package.benchmark = benchmark
    outer = ModuleType("libero")
    outer.libero = native_package
    wrappers = ModuleType("libero.libero.envs.env_wrapper")

    class Env:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.env = SimpleNamespace(action_spec=(-np.ones(7), np.ones(7)), model_timestep=.002)
            self.sim = SimpleNamespace(data=SimpleNamespace(time=0.))
            self.all_actions, self.indices, self.seeds = [], [], []
            self.closed = False
            state.envs.append(self)

        def observation(self):
            return {"agentview_image": image.copy(), "robot0_eye_in_hand_image": image.copy() + 1,
                    "robot0_eef_pos": np.array([1., 2., 3.]), "robot0_eef_quat": np.array([0., 0., 0., 1.]),
                    "robot0_gripper_qpos": np.array([.01, -.01])}

        def seed(self, seed): self.seeds.append(seed)
        def reset(self): self.steps = 0; self.sim.data.time = 0.
        def set_init_state(self, initial): self.indices.append(int(initial[0])); return self.observation()
        def get_sim_state(self): return np.array([self.steps, self.sim.data.time])
        def check_success(self): return state.success_step is not None and self.steps >= 10 + state.success_step
        def step(self, action):
            self.all_actions.append(np.array(action, copy=True))
            self.steps += 1
            self.sim.data.time += .05
            return self.observation(), 9. if self.steps <= 10 else .25, self.check_success(), {}
        def close(self): self.closed = True

    wrappers.OffScreenRenderEnv = Env
    for name, value in {"libero": outer, "libero.libero": native_package,
        "libero.libero.benchmark": benchmark, "libero.libero.envs": ModuleType("libero.libero.envs"),
        "libero.libero.envs.env_wrapper": wrappers, "torch": SimpleNamespace(manual_seed=lambda seed: None)}.items():
        monkeypatch.setitem(sys.modules, name, value)
    for name in ("local_platform.policy_adapter", "local_platform.vla.pi05", "local_platform.vla.groot17", "local_platform.vla.oft", "safetensors"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.setattr(runner.native, "source_identity", lambda source_path: {"source_path": str(source), "revision": runner.native.SOURCE_REVISION})
    monkeypatch.setattr(runner.native, "_configure_source", lambda output, source: config_file)
    monkeypatch.setattr(runner.native, "task_files", lambda *args: (bddl_file, init_file))
    monkeypatch.setattr(runner.importlib.metadata, "version", lambda name: "test-version")

    class Client:
        def __init__(self, *args): self.closed = False; state.clients.append(self)
        def describe(self):
            if state.describe_error: raise state.describe_error
        def open_episode(self, env_id, episode_id, policy_seed):
            state.opened.append((env_id, episode_id, policy_seed)); return f"context-{len(state.opened)}"
        def act_observation(self, context, env_id, episode_id, seq, raw, **kwargs):
            state.raw.append((context, episode_id, seq, copy.deepcopy(raw), kwargs))
            if state.error: raise state.error
            return policy_client.PolicyStep(np.full(7, .25, dtype=np.float32), 5, "c" * 64,
                seq, f"test-chunk-{(seq - 1) // 8}", (seq - 1) % 8, 8, 8)
        def close_episode(self, *args): state.closed.append(args)
        def close(self): self.closed = True

    monkeypatch.setattr(policy_client, "PolicyClient", Client)
    class Media:
        enabled = True
        def should_capture(self, time): return True
        def start_episode(self, episode): state.media_episodes.append(episode)
        def capture(self, frame, **kwargs): state.frames.append((np.array(frame, copy=True), kwargs))
        def end_episode(self): state.media_episodes.append("end")

    state.media = Media()
    state.output = tmp_path / "output"
    state.run = lambda spec, config: runner.run(spec, lambda kind, **value: state.events.append((kind, value)),
        lambda trajectory, episode, step, obs: trajectory.append({"episode": episode, "step": step}),
        config, state.media, output_dir=tmp_path / "output")
    return state


def test_native_success_uses_reference_case_and_reward_not_steps(harness):
    spec, config = inputs(episodes=2)
    episodes, trajectory, versions, provenance = harness.run(spec, config)
    assert [e["init_state_index"] for e in episodes] == [7, 8]
    assert [e["seed"] for e in episodes] == [42, 43]
    assert [e["case_id"] for e in episodes] == [f"case-{spec['task']}-init-{i}-seed-{s}" for i, s in [(7, 42), (8, 43)]]
    assert all(e["success"] and e["native_success"] and e["outcome"] == "SUCCESS" for e in episodes)
    assert all(e["steps"] == 2 and e["reward"] == .5 and not e["truncated"] for e in episodes)
    env = harness.envs[0]
    assert env.indices == [7, 8] and env.seeds == [42, 43]
    assert env.kwargs["camera_names"] == ["agentview", "robot0_eye_in_hand"]
    assert env.kwargs["camera_widths"] == env.kwargs["camera_heights"] == 256
    for action in env.all_actions[:10]: np.testing.assert_array_equal(action, profile.WARMUP_ACTION)
    assert [value[2] for value in harness.raw] == [1, 2, 1, 2]
    for _, _, _, raw, kwargs in harness.raw:
        np.testing.assert_array_equal(raw["agentview_image"], harness.image)
        assert raw["robot0_eef_pos"].dtype == np.float32
        assert kwargs["instruction"] == "native instruction"
    np.testing.assert_array_equal(harness.frames[0][0], harness.image[::-1])
    assert harness.frames[0][1] == {"step": 0, "simulation_time": 0.}
    assert harness.media_episodes == [1, "end", 2, "end"]
    assert provenance["prediction_compute_ns_total"] == 20
    assert provenance["case_coverage"] == 1. and provenance["policy_error_cases"] == 0
    assert len(harness.closed) == 2 and env.closed and harness.clients[0].closed
    trace = provenance["action_trace"]
    content = (harness.output / trace["file"]).read_bytes()
    entries = [json.loads(line) for line in content.splitlines()]
    assert trace["rows"] == 4 and trace["size_bytes"] == len(content)
    assert hashlib.sha256(content).hexdigest() == trace["sha256"]
    assert [(e["episode"], e["step"]) for e in entries] == [(1, 1), (1, 2), (2, 1), (2, 2)]
    for entry in entries:
        assert entry["action"] == [.25] * 7
        assert entry["reward"] == .25  # Warmup reward of 9 must never leak into the trace.
        assert entry["inference_seq"] == entry["step"]
        assert entry["chunk_offset"] == entry["step"] - 1
        assert len(entry["state_after"]) == 9
        assert entry["observation_payload_sha256"] == "c" * 64
    assert not (harness.output / ".policy-actions.partial").exists()


def test_native_horizon_failure_does_not_become_success(harness):
    harness.success_step = None
    episodes, _, _, provenance = harness.run(*inputs())
    item = episodes[0]
    assert item["steps"] == 520 and item["reward"] == 130.
    assert item["outcome"] == "TASK_FAILURE" and not item["success"] and not item["native_success"]
    assert item["truncated"] and not item["terminated"]
    assert len(harness.envs[0].all_actions) == 530
    assert item["simulation_duration_seconds"] == pytest.approx(26.)


def test_already_satisfied_native_condition_scores_zero_policy_steps(harness):
    harness.success_step = 0
    episodes, _, _, _ = harness.run(*inputs())
    item = episodes[0]
    assert item["success_after_warmup"] and item["native_success"] and item["success"]
    assert item["outcome"] == "SUCCESS" and item["steps"] == item["reward"] == 0
    assert item["terminated"] and not item["truncated"]
    assert not harness.raw and len(harness.envs[0].all_actions) == 10
    assert len(harness.closed) == 1


def test_accepted_policy_error_scores_failed_case_without_advancing_physics(harness):
    harness.error = policy_client.PolicyError(policy_client.p.Error(code="POLICY_ERROR", detail="model failure", command_accepted=True))
    episodes, _, _, provenance = harness.run(*inputs(episodes=2))
    assert all(e["outcome"] == "POLICY_ERROR" and e["steps"] == 0 and e["reward"] == 0. for e in episodes)
    assert all(not e["success"] and not e["terminated"] and not e["truncated"] for e in episodes)
    assert len(harness.envs[0].all_actions) == 20
    assert len(harness.closed) == 2 and provenance["policy_error_cases"] == 2
    assert provenance["action_trace"]["rows"] == 0
    assert (harness.output / "policy-actions.jsonl").read_bytes() == b""


def test_unknown_transport_outcome_aborts_and_closes_without_physics(harness):
    harness.error = TimeoutError("unknown inference result")
    with pytest.raises(TimeoutError): harness.run(*inputs())
    assert len(harness.envs[0].all_actions) == 10
    assert len(harness.closed) == 1 and harness.envs[0].closed and harness.clients[0].closed
    assert not (harness.output / "policy-actions.jsonl").exists()


def test_describe_failure_closes_client_before_creating_environment(harness):
    harness.describe_error = RuntimeError("binding mismatch")
    with pytest.raises(RuntimeError, match="binding mismatch"): harness.run(*inputs())
    assert not harness.envs and harness.clients[0].closed


@pytest.mark.parametrize("mutation", [
    lambda s, c: s.update(seed=43),
    lambda s, c: s.update(max_steps=100),
    lambda s, c: s.update(init_state_index=True),
    lambda s, c: c["model_identity"]["protocol"].update(warmup_steps=5),
    lambda s, c: c["model_identity"].update(protocol_sha256="0" * 64),
    lambda s, c: c["binding"].update(model_id="another-model"),
])
def test_protocol_tampering_is_rejected_before_simulator_load(harness, mutation):
    spec, config = inputs()
    mutation(spec, config)
    with pytest.raises(ValueError): harness.run(spec, config)
    assert not harness.envs and not harness.clients
