"""Real loopback v2 transport using an explicitly synthetic CPU-only adapter."""
from concurrent.futures import ThreadPoolExecutor

import grpc
import numpy as np
import pytest

from local_platform.integration import INPUT_PROFILE, OUTPUT_PROFILE, resolve_binding
from local_platform.policy_client import PolicyClient, PolicyClientV2, PolicyError
from local_platform.policy_runtime import PolicyCore, PolicyServiceV2, Rejected
from local_platform.rpc import policy_pb2 as p
from local_platform.rpc import policy_v2_pb2 as v2
from local_platform.rpc import policy_v2_pb2_grpc as v2service
from local_platform.vla.profile import OBSERVATIONS


class ExplicitSyntheticAdapter:
    action_dim = 7
    io_profile = INPUT_PROFILE
    observation_specs = OBSERVATIONS

    def __init__(self, config):
        self.manifest = {"id": config["binding"]["model_id"]}
        self.manifest_sha256 = config["binding"]["model_manifest_sha256"]
        self.prediction_horizon = config["integration_plan"]["prediction_horizon"]
        self.execution_horizon = config["integration_plan"]["execution_horizon"]
        self.calls, self.seeds = 0, []

    def validation_report(self):
        return {"test_only": True}

    def reset(self, seed):
        self.seeds.append(seed)

    def predict_chunk(self, observation, instruction):
        self.calls += 1
        return np.full((self.prediction_horizon, 7), self.calls / 100., dtype=np.float32)


@pytest.fixture
def bound_client(monkeypatch):
    monkeypatch.setattr("local_platform.vla.policy.VLAPolicy", ExplicitSyntheticAdapter)
    model = {"id": "test-v2", "algorithm": "pi05-libero", "status": "READY", "model_kind": "vision_language_action"}
    plan = resolve_binding(model, {"benchmark_id": "robotwin", "id": "test-task", "suite": "bimanual"})
    config = {"vla_key": "pi05-libero", "max_contexts": 1, "token": "test-only-private-token-v2",
        "integration_plan": plan,
        "scope": {"project_id": "local", "run_id": "test-run", "attempt_id": "attempt", "shard_id": "shard", "policy_epoch": "epoch"},
        "binding": {"model_id": "test-v2", "model_manifest_sha256": "a"*64, "policy_runtime_release_id": "test-v2",
                    "policy_adapter_release_id": "test-only", "io_profile_id": INPUT_PROFILE, "execution_profile_id": "test-profile"}}
    core = PolicyCore(config)
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    handler = PolicyServiceV2(core, plan)
    v2service.add_PolicyInferenceV2Servicer_to_server(handler, server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    client = PolicyClientV2(f"127.0.0.1:{port}", config["scope"], config["binding"], config["token"], plan)
    try:
        yield client, core, handler
    finally:
        client.close()
        server.stop(0).wait()


def observation():
    values = {name: np.zeros(shape, dtype=dtype) for name, (dtype, shape) in OBSERVATIONS.items()}
    values["robot0_eef_quat"][-1] = 1.
    return values


def test_v2_real_rpc_replays_without_consuming_and_replans_each_trajectory(bound_client):
    client, core, _ = bound_client
    desc = client.describe()
    assert desc.protocol_version == "2.0.0" and desc.output_profile_id == OUTPUT_PROFILE
    context = client.open_episode("env", "case", 42)
    previous = None
    for seq in range(1, 4):
        result = client.act_observation(context, "env", "case", seq, observation(), instruction="move a block", task_id="test-task")
        replay = client.act_observation(context, "env", "case", seq, observation(), instruction="move a block", task_id="test-task")
        assert core.adapter.calls == seq and result.chunk_offset == 0 and result.execution_horizon == 1
        assert result.action_profile == OUTPUT_PROFILE and result.chunk_id != previous
        np.testing.assert_array_equal(result.action, replay.action)
        previous = result.chunk_id
    assert core.adapter.seeds == [42]
    client.close_episode(context, "env", "case")
    context = client.open_episode("env", "next-case", 43)
    client.act_observation(context, "env", "next-case", 1, observation(), instruction="move a block", task_id="test-task")
    assert core.adapter.seeds == [42, 43]


def test_wrong_plan_rejected_before_inference(bound_client):
    client, core, handler = bound_client
    context = client.open_episode("env", "case", 42)
    raw = p.ActRequest(header=p.Header(scope=core.scope), context_id=context,
        episode=p.EpisodeKey(env_id="env", episode_id="case"), inference_seq=1, control_step=0,
        observations=PolicyClient._observation_tensors(observation()),
        task_context=p.TaskContext(instruction_id="task", instruction_text="move", locale="en", context_version="v1"))
    with pytest.raises(Rejected) as error:
        handler._act(v2.ActRequest(input=raw, binding_plan_sha256="bad"))
    assert error.value.error.code == "BINDING_PLAN_MISMATCH" and core.adapter.calls == 0
    result = handler._act(v2.ActRequest(input=raw, binding_plan_sha256=client.integration_plan["sha256"]))
    query = p.GetActionResultRequest(header=raw.header, context_id=context, episode=raw.episode, inference_seq=1)
    assert handler._query(query).cache.action == result.action
    raw.observations[0].data = b"\1" * len(raw.observations[0].data)
    with pytest.raises(Rejected) as error:
        handler._act(v2.ActRequest(input=raw, binding_plan_sha256=client.integration_plan["sha256"]))
    assert error.value.error.code == "INFERENCE_SEQUENCE_CONFLICT" and core.adapter.calls == 1


def test_v1_client_cannot_misinterpret_v2_source_commands(bound_client):
    client, _, _ = bound_client
    with pytest.raises(grpc.RpcError) as error:
        from local_platform.rpc import policy_pb2_grpc
        policy_pb2_grpc.PolicyInferenceStub(client.channel).Describe(p.DescribeRequest(header=client._header()), metadata=client.metadata)
    assert error.value.code() == grpc.StatusCode.UNIMPLEMENTED
