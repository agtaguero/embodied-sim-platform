"""Task-stream RNG and model input boundary checks; no model/GPU score claims."""
import copy
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.integration.bindings import digest
from local_platform.integration.wire import observation_to_tensors
from local_platform.policy_runtime import PolicyCore, Rejected
from local_platform.rpc import policy_pb2 as p
from local_platform.vla.benchmark_policy import PROFILE, RUNTIME_RELEASE, configuration
from local_platform.vla.policy import VLAPolicy
from test_external_policy_runtime import configuration as physical_configuration, observation
from test_checkpoint_bridge import native_observation, plan as checkpoint_plan
from test_model_control import registered, run_for


def benchmark_configuration():
    config, adapter = physical_configuration()
    plan = config["integration_plan"]
    protocol = {"benchmark_id": "libero", "task_id": plan["task_id"], "seed": 10000,
        "integration_plan_sha256": plan["sha256"], "policy_lifecycle": "task_session",
        "native_camera_size": 128, "protocol_execution": {"profile_id": PROFILE,
            "seed_binding": {"rule": "task_session_seed_once", "policy_seed": 10000}}}
    config.update(evaluation_protocol=protocol, evaluation_protocol_sha256=digest(protocol))
    config["binding"]["policy_runtime_release_id"] = RUNTIME_RELEASE
    adapter.events, adapter.samples, adapter.history = [], [], []
    original_predict = adapter.predict_chunk

    def reset(seed):
        adapter.events.append(("seed", seed))
        adapter.seeds.append(seed)
        adapter.rng = np.random.default_rng(seed)
        adapter.history.clear()

    def validation():
        adapter.events.append(("validation", None))
        adapter.rng = np.random.default_rng(42)
        adapter.rng.random(9)  # This independent warmup must not alter task RNG.
        return {"test_only": True}

    def reset_episode():
        adapter.events.append(("history", len(adapter.history)))
        adapter.history.clear()

    def predict(obs, instruction):
        assert not adapter.history
        value = adapter.rng.random()
        adapter.samples.append(value)
        adapter.history.append(value)
        return original_predict(obs, instruction)

    adapter.reset, adapter.reset_episode = reset, reset_episode
    adapter.validation_report, adapter.predict_chunk = validation, predict
    return config, adapter


def rollout_one(core, episode, seed=10000):
    key = p.EpisodeKey(env_id="env-0", episode_id=episode)
    header = p.Header(scope=core.scope)
    context = core.open(p.OpenEpisodeRequest(header=header, episode=key, policy_seed=seed)).opened.context_id
    obs = observation()
    request = p.ActRequest(header=header, context_id=context, episode=key, inference_seq=1,
        observations=observation_to_tensors(obs), task_context=p.TaskContext(
            instruction_id=core.integration_plan["task_id"], instruction_text=obs["instruction"],
            locale="en", context_version="libero-bddl.v1"))
    result = core.act(request)
    assert result.WhichOneof("outcome") == "action", result
    assert result.action.chunk_offset == 0
    assert core.act(request) == result  # RPC replay must not consume RNG/history.
    core.close(p.CloseEpisodeRequest(header=header, context_id=context, episode=key))
    return result


def test_task_rng_is_seeded_after_validation_and_continues_across_episode_history_resets():
    config, adapter = benchmark_configuration()
    core = PolicyCore(config, adapter=adapter)
    first = rollout_one(core, "episode-0")
    second = rollout_one(core, "episode-1")
    np.testing.assert_array_equal(adapter.samples, np.random.default_rng(10000).random(2))
    assert adapter.events == [("validation", None), ("seed", 10000), ("history", 0), ("history", 1)]
    assert adapter.seeds == [10000] and adapter.calls == 2
    assert first.action.chunk_id != second.action.chunk_id
    assert core.validation["benchmark_policy"]["native_camera_size"] == 128


def test_legacy_episode_seed_and_chunk_behavior_is_unchanged():
    config, adapter = benchmark_configuration()
    config.pop("evaluation_protocol")
    config.pop("evaluation_protocol_sha256")
    core = PolicyCore(config, adapter=adapter)
    rollout_one(core, "old-0", 37)
    rollout_one(core, "old-1", 37)
    assert adapter.samples[0] == adapter.samples[1]
    assert adapter.seeds == [37, 37]
    assert not any(event[0] == "history" for event in adapter.events)
    assert "benchmark_policy" not in core.validation


def test_task_seed_conflict_is_rejected_before_rng_or_context_mutation():
    config, adapter = benchmark_configuration()
    core = PolicyCore(config, adapter=adapter)
    with pytest.raises(Rejected) as caught:
        rollout_one(core, "bad", 10001)
    assert caught.value.error.code == "TASK_SEED_CONFLICT"
    assert not core.contexts and adapter.seeds == [10000]


@pytest.mark.parametrize("change", ["hash", "profile", "task", "seed", "rule", "camera", "lifecycle", "release"])
def test_benchmark_marker_requires_frozen_protocol_and_new_runtime_identity(change):
    config, _ = benchmark_configuration()
    protocol = config["evaluation_protocol"]
    if change == "hash":
        config["evaluation_protocol_sha256"] = "0" * 64
    else:
        if change == "profile": protocol["protocol_execution"]["profile_id"] = "libero-full130-reference.v1"
        elif change == "task": protocol["task_id"] = "another-task"
        elif change == "seed": protocol["seed"] += 1
        elif change == "rule": protocol["protocol_execution"]["seed_binding"]["rule"] = "per_episode"
        elif change == "camera": protocol["native_camera_size"] = 256
        elif change == "lifecycle": protocol["policy_lifecycle"] = "per_case"
        elif change == "release": config["binding"]["policy_runtime_release_id"] = "local-vla-policy.v3"
        config["evaluation_protocol_sha256"] = digest(protocol)
    with pytest.raises(ValueError, match="benchmark|Benchmark"):
        configuration(config)


def test_missing_history_only_reset_cannot_silently_reseed_an_external_adapter():
    config, adapter = benchmark_configuration()
    adapter.reset_episode = None
    with pytest.raises(ValueError, match="history-only"):
        PolicyCore(config, adapter=adapter)
    assert adapter.seeds == []


def test_registry_carries_frozen_benchmark_marker_without_reusing_old_runtime_release(registered):
    from local_platform.integration import resolve_binding
    models, model, _, _, _ = registered
    run = run_for(models, model)
    fixed = run["execution_binding"]["policy"]
    plan = resolve_binding(model, {"id": fixed["protocol"]["task_id"],
                                  "benchmark_id": "libero", "suite": "libero_10"})
    fixed["integration_plan"] = plan
    fixed["protocol"].update(integration_plan_sha256=plan["sha256"], seed=10000,
        io_profile_id=plan["input_profile"], policy_lifecycle="task_session", native_camera_size=128,
        protocol_execution={"profile_id": PROFILE,
            "seed_binding": {"rule": "task_session_seed_once", "policy_seed": 10000}})
    fixed["protocol_sha256"] = digest(fixed["protocol"])
    config = models.policy_config(run)
    assert config["evaluation_protocol"] == fixed["protocol"]
    assert config["evaluation_protocol_sha256"] == fixed["protocol_sha256"]
    assert config["binding"]["policy_runtime_release_id"] == RUNTIME_RELEASE
    assert configuration(config)["seed"] == 10000
    assert config["benchmark_rng_directory"] == str(models.directory / "runs/run/policy-rng")
    restore = {"path": str(models.directory / "prior-case/policy-rng.json"), "sha256": "d" * 64}
    run["benchmark_rng_restore"] = restore
    assert models.policy_config(run)["benchmark_rng_restore"] == restore


def test_checkpoint_resizing_is_opt_in_model_only_and_preserves_native_pixels_and_raw_action():
    _, native = native_observation()
    for camera in native["images"].values():
        camera["data"] = np.zeros((128, 128, 3), np.uint8)
        camera["data"][:64, :64] = [255, 10, 20]
    original = copy.deepcopy(native)
    observed = []
    def predict(obs, instruction):
        observed.append(obs)
        return np.asarray([[.1, .2, .3, 0., 0., 0., .2]], np.float32)
    policy = VLAPolicy.__new__(VLAPolicy)
    policy.native = SimpleNamespace(predict_chunk=predict)
    policy.integration_plan, policy.prediction_horizon = checkpoint_plan(), 1
    policy.benchmark_policy = {"profile_id": PROFILE}
    action = policy.predict_chunk(native, native["instruction"])[0]
    for name in ("agentview_image", "robot0_eye_in_hand_image"):
        assert observed[0][name].shape == (256, 256, 3)
        np.testing.assert_array_equal(observed[0][name][0, 0], [255, 10, 20])
        np.testing.assert_array_equal(observed[0][name][-1, -1], [0, 0, 0])
    for name, camera in native["images"].items():
        np.testing.assert_array_equal(camera["data"], original["images"][name]["data"])
    assert action["source"]["values"][-1] == pytest.approx(.2)
    policy.benchmark_policy = None
    with pytest.raises(ValueError, match="exact raw 256"):
        policy.predict_chunk(native, native["instruction"])
    assert len(observed) == 1


def test_model_history_resets_do_not_reseed_rngs():
    from local_platform.vla.pi05 import Adapter as Pi05
    from local_platform.vla.groot17 import Adapter as Groot
    from local_platform.vla.oft import Adapter as Oft
    key = object()
    pi = Pi05.__new__(Pi05)
    pi._policy = SimpleNamespace(_rng=key)
    calls = []
    groot = Groot.__new__(Groot)
    groot._policy = SimpleNamespace(reset=lambda: calls.append("history"))
    oft = Oft.__new__(Oft)
    before = np.random.get_state()
    pi.reset_episode()
    groot.reset_episode()
    oft.reset_episode()
    after = np.random.get_state()
    assert pi._policy._rng is key and calls == ["history"]
    assert before[0] == after[0] and before[2:] == after[2:]
    np.testing.assert_array_equal(before[1], after[1])
