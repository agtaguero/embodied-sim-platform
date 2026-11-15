"""Injected adapter protocol tests using an explicitly synthetic CPU policy.

These exercise replay, chunk and identity contracts, not native model quality.
"""
import copy
from concurrent.futures import ThreadPoolExecutor

import grpc
import numpy as np
import pytest

from local_platform.integration import resolve_binding
from local_platform.integration.external_bindings import descriptor_digest, LIBERO_REFERENCE_POINT
from local_platform.models.policy_client import PolicyClientV2, PolicyError
from local_platform.models.policy_runtime import PolicyCore, PolicyServiceV2
from local_platform.rpc import policy_v2_pb2_grpc as service


class ExplicitSyntheticPhysicalAdapter:
    """Only a protocol fixture; no trained model or simulator is loaded."""
    model_kind = "external_policy_v2"
    io_profile = "robot-observation-v1"
    output_profile = "robot-action-v1"

    def __init__(self, model):
        descriptor = copy.deepcopy(model["descriptor"])
        self.manifest = {"id": model["id"], "descriptor": descriptor, "release_id": descriptor["release_id"]}
        self.manifest_sha256 = descriptor_digest(descriptor)
        self.weights_sha256 = descriptor["weights_sha256"]
        self.prediction_horizon = descriptor["prediction_horizon"]
        self.execution_horizon = descriptor["execution_horizon"]
        self.seeds, self.calls = [], 0

    def validation_report(self):
        return {"test_only": True, "scope": "synthetic physical IO protocol fixture; no native claims"}

    def reset(self, seed):
        self.seeds.append(seed)

    def predict_chunk(self, observation, instruction):
        self.calls += 1
        assert instruction == observation["instruction"]
        assert observation["images"]["front"]["data"].shape == (12, 16, 3)
        return [{"schema_version": "robot-action.v1", "sample_period_s": .05,
                 "groups": [{"name": "arm", "kind": "ee_delta_pose", "values": [offset / 100, 0, 0, 0, 0, 0],
                             "units": "m,rad", "frame": "world", "reference": "measured",
                             "reference_point": LIBERO_REFERENCE_POINT},
                            {"name": "gripper", "kind": "gripper_direction", "values": [0],
                             "units": "direction", "positive": "close"}]} for offset in range(self.prediction_horizon)]


def configuration():
    descriptor = {"schema_version": "external-policy-model.v1", "algorithm": "explicit-synthetic-protocol-policy",
        "release_id": "synthetic-protocol-fixture-v1", "weights_sha256": "a" * 64,
        "input_profile": "robot-observation-v1", "output_profile": "robot-action-v1",
        "prediction_horizon": 4, "execution_horizon": 2, "targets": ["libero-panda-osc-v1"],
        "weights_attestation": "provider_declared"}
    model = {"id": "mv_synthetic_fixture", "model_kind": "external_policy_v2", "algorithm": descriptor["algorithm"],
             "status": "READY", "descriptor": descriptor, "content_sha256": descriptor_digest(descriptor)}
    plan = resolve_binding(model, {"id": "test-task", "benchmark_id": "libero", "suite": "libero_10"})
    config = {"max_contexts": 1, "token": "private-synthetic-adapter-token", "integration_plan": plan,
        "scope": {"project_id": "local", "run_id": "synthetic-run", "attempt_id": "attempt",
                  "shard_id": "shard", "policy_epoch": "epoch"},
        "binding": {"model_id": model["id"], "model_manifest_sha256": model["content_sha256"],
                    "policy_runtime_release_id": "synthetic-protocol-runtime", "policy_adapter_release_id": descriptor["release_id"],
                    "io_profile_id": descriptor["input_profile"], "execution_profile_id": "synthetic-execution"}}
    return config, ExplicitSyntheticPhysicalAdapter(model)


def observation():
    return {"schema_version": "robot-observation.v1",
        "images": {"front": {"data": np.zeros((12, 16, 3), np.uint8), "role": "front", "orientation": "upright"}},
        "state": {"arm": {"kind": "ee_pose", "values": [0, 0, .5, 0, 0, 0, 1], "frame": "world",
                          "reference_point": LIBERO_REFERENCE_POINT, "units": "m,xyzw"},
                  "gripper": {"kind": "gripper_opening", "values": [.5], "units": "fraction"}},
        "frames": {"world_from_robot_base": np.eye(4).tolist()}, "instruction": "move a block",
        "provenance": {"benchmark": "libero", "robot": "Panda", "controlled_arm": "right"}}


@pytest.fixture
def injected_client():
    config, adapter = configuration()
    core = PolicyCore(config, adapter=adapter)
    assert core.adapter is adapter and core.generic_io
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    service.add_PolicyInferenceV2Servicer_to_server(PolicyServiceV2(core, config["integration_plan"]), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    client = PolicyClientV2(f"127.0.0.1:{port}", config["scope"], config["binding"], config["token"], config["integration_plan"])
    try:
        yield client, core, adapter
    finally:
        client.close()
        server.stop(0).wait()


def test_injected_adapter_owns_physical_chunks_replay_and_reset_without_vla_alias(injected_client):
    client, core, adapter = injected_client
    descriptor = client.describe()
    assert (descriptor.prediction_horizon, descriptor.execution_horizon) == (4, 2)
    assert descriptor.binding.policy_adapter_release_id == "synthetic-protocol-fixture-v1"
    assert core.integration_plan["algorithm"] == "explicit-synthetic-protocol-policy"
    context = client.open_episode("env", "case", 21)
    for seq in range(1, 6):
        result = client.act_observation(context, "env", "case", seq, observation(), instruction="move a block", task_id="test-task")
        replay = client.act_observation(context, "env", "case", seq, observation(), instruction="move a block", task_id="test-task")
        assert result.action == replay.action and result.chunk_id == replay.chunk_id
        assert result.chunk_offset == (seq - 1) % 2
        assert result.action["source_observation_seq"] == seq - result.chunk_offset
        assert result.action["groups"][0]["values"][0] == result.chunk_offset / 100
        assert adapter.calls == (seq - 1) // 2 + 1
    assert adapter.seeds == [21]
    client.close_episode(context, "env", "case")
    context = client.open_episode("env", "next", 22)
    client.act_observation(context, "env", "next", 1, observation(), instruction="move a block", task_id="test-task")
    assert adapter.seeds == [21, 22]


def test_injected_adapter_is_used_even_with_vla_key_and_never_loads_default_weights(monkeypatch):
    config, adapter = configuration()
    config["vla_key"] = "not-an-importable-local-model"
    def unexpected(*args, **kwargs):
        raise AssertionError("Default local policy loader must not be called")
    monkeypatch.setattr("local_platform.vla.policy.VLAPolicy", unexpected)
    assert PolicyCore(config, adapter=adapter).adapter is adapter


@pytest.mark.parametrize("field,value", [
    ("manifest_sha256", "b" * 64), ("weights_sha256", "b" * 64),
    ("model_kind", "vision_language_action"), ("io_profile", "checkpoint-input"),
    ("output_profile", "checkpoint-output"), ("prediction_horizon", 5),
    ("execution_horizon", 1), ("execution_horizon", True), ("reset", None),
])
def test_injected_adapter_identity_io_and_horizons_must_match(field, value):
    config, adapter = configuration()
    setattr(adapter, field, value)
    with pytest.raises(ValueError):
        PolicyCore(config, adapter=adapter)


@pytest.mark.parametrize("change", ["manifest_release", "descriptor_release", "manifest_id", "binding_release", "context_limit", "no_plan"])
def test_injected_adapter_requires_frozen_release_binding_and_single_context(change):
    config, adapter = configuration()
    if change == "manifest_release": adapter.manifest["release_id"] = "other"
    elif change == "descriptor_release": adapter.manifest["descriptor"]["release_id"] = "other"
    elif change == "manifest_id": adapter.manifest["id"] = "mv_other"
    elif change == "binding_release": config["binding"]["policy_adapter_release_id"] = "other"
    elif change == "context_limit": config["max_contexts"] = 2
    else: config.pop("integration_plan")
    with pytest.raises(ValueError):
        PolicyCore(config, adapter=adapter)


def test_language_change_rejected_before_consuming_injected_adapter_chunk(injected_client):
    client, core, adapter = injected_client
    context = client.open_episode("env", "case", 21)
    client.act_observation(context, "env", "case", 1, observation(), instruction="move a block", task_id="test-task")
    changed = observation()
    changed["instruction"] = "another instruction"
    with pytest.raises(PolicyError, match="LANGUAGE_VERSION_CONFLICT"):
        client.act_observation(context, "env", "case", 2, changed, instruction="another instruction", task_id="test-task")
    assert core.contexts[context].next_seq == 2 and adapter.calls == 1


def test_malformed_injected_chunk_fails_accepted_command_and_is_replayed(injected_client):
    client, core, adapter = injected_client
    adapter.predict_chunk = lambda *_: []
    context = client.open_episode("env", "case", 21)
    for _ in range(2):
        with pytest.raises(PolicyError, match="declared horizon"):
            client.act_observation(context, "env", "case", 1, observation(), instruction="move a block", task_id="test-task")
    assert core.contexts[context].failed and core.prediction_calls == 1


@pytest.mark.parametrize('marker', ['evaluation_protocol', 'evaluation_protocol_sha256',
                                    'benchmark_rng_directory', 'benchmark_rng_restore', 'v4_release'])
def test_retired_task_session_configuration_is_not_silently_reinterpreted(marker):
    config, adapter = configuration()
    if marker == 'v4_release':
        config['binding']['policy_runtime_release_id'] = 'local-vla-policy.v4'
    else:
        config[marker] = None
    adapter.validation_report = lambda: pytest.fail('Retired configuration loaded a policy')
    with pytest.raises(ValueError, match='Retired LIBERO'):
        PolicyCore(config, adapter=adapter)
