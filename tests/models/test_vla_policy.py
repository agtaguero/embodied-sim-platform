"""Wire/chunk contract tests with an explicitly synthetic test-only VLA adapter.

These tests do not claim real-model accuracy; production adapters remain mandatory.
"""
from concurrent.futures import ThreadPoolExecutor
import threading

import grpc
import numpy as np
import pytest

from local_platform.models.policy_client import PolicyClient
from local_platform.models.policy_runtime import PolicyCore, PolicyService, Rejected
from local_platform.rpc import policy_pb2 as p
from local_platform.rpc import policy_pb2_grpc as service
from local_platform.integration.native_profile import IO_PROFILE, OBSERVATIONS


class ExplicitTestVLA:
    action_dim = 7
    io_profile = IO_PROFILE
    prediction_horizon = 16
    execution_horizon = 8
    observation_specs = OBSERVATIONS

    def __init__(self, config):
        self.manifest = {"id": config["binding"]["model_id"]}
        self.manifest_sha256 = config["binding"]["model_manifest_sha256"]
        self.resets, self.forwards = [], []

    def validation_report(self):
        return {"test_only": True}

    def reset(self, seed):
        self.resets.append(seed)

    def predict_chunk(self, observation, instruction):
        self.forwards.append(({key: value.copy() for key, value in observation.items()}, instruction))
        # Identifiable bounded commands expose skipped, duplicated or stale offsets.
        return np.tile(np.arange(16, dtype=np.float32)[:, None] / 32., (1, 7))


@pytest.fixture
def visual_core(monkeypatch):
    monkeypatch.setattr("local_platform.vla.policy.VLAPolicy", ExplicitTestVLA)
    config = {"vla_key": "explicit-test-only", "max_contexts": 1, "token": "private-vla-test-token-12345",
        "scope": {"project_id": "local", "run_id": "visual-run", "attempt_id": "attempt1",
            "shard_id": "shard1", "policy_epoch": "epoch1"},
        "binding": {"model_id": "test-vla", "model_manifest_sha256": "a" * 64,
            "policy_runtime_release_id": "test-runtime", "policy_adapter_release_id": "explicit-test-only",
            "io_profile_id": IO_PROFILE, "execution_profile_id": "libero-common-v1"}}
    return PolicyCore(config), config


@pytest.fixture
def observation():
    result = {name: np.zeros(shape, dtype=dtype) for name, (dtype, shape) in OBSERVATIONS.items()}
    result["agentview_image"][0, 0] = [12, 23, 34]
    result["robot0_eef_quat"][-1] = 1.
    return result


def open_context(core, episode="episode1", seed=42):
    request = p.OpenEpisodeRequest(header=p.Header(scope=core.scope),
        episode=p.EpisodeKey(env_id="env1", episode_id=episode), policy_seed=seed)
    return core.open(request).opened.context_id


def act_request(core, context, observation, seq=1, episode="episode1"):
    return p.ActRequest(header=p.Header(scope=core.scope, request_id="test-trace"),
        context_id=context, episode=p.EpisodeKey(env_id="env1", episode_id=episode),
        inference_seq=seq, control_step=seq - 1,
        observations=PolicyClient._observation_tensors(observation),
        task_context=p.TaskContext(instruction_id="task0", instruction_text="put the book in the caddy",
            locale="en", context_version="libero-bddl.v1"))


@pytest.fixture
def visual_client(visual_core):
    core, config = visual_core
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    service.add_PolicyInferenceServicer_to_server(PolicyService(core), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    client = PolicyClient(f"127.0.0.1:{port}", config["scope"], config["binding"], config["token"])
    try:
        yield client, core
    finally:
        client.close()
        server.stop(0).wait()


def test_real_grpc_chunk_execution_replay_and_episode_reset(visual_client, observation):
    client, core = visual_client
    descriptor = client.describe()
    assert (descriptor.prediction_horizon, descriptor.execution_horizon) == (16, 8)
    context = client.open_episode("env1", "episode1", 17)
    ids = []
    for seq in range(1, 18):
        observation["robot0_eef_pos"][0] = seq
        step = client.act_observation(context, "env1", "episode1", seq, observation,
            instruction="put the book in the caddy", task_id="task0")
        np.testing.assert_array_equal(step.action, np.full(7, (seq - 1) % 8 / 32., dtype=np.float32))
        assert step.chunk_offset == (seq - 1) % 8
        assert (step.prediction_horizon, step.execution_horizon) == (16, 8)
        replay = client.act_observation(context, "env1", "episode1", seq, observation,
            instruction="put the book in the caddy", task_id="task0")
        np.testing.assert_array_equal(replay.action, step.action)
        assert replay.chunk_id == step.chunk_id
        assert len(core.adapter.forwards) == (seq - 1) // 8 + 1
        ids.append(step.chunk_id)
    assert len(set(ids[:8])) == len(set(ids[8:16])) == 1
    assert len({ids[0], ids[8], ids[16]}) == 3
    assert core.adapter.resets == [17]
    assert [entry[0]["robot0_eef_pos"][0] for entry in core.adapter.forwards] == [1, 9, 17]
    assert {entry[1] for entry in core.adapter.forwards} == {"put the book in the caddy"}
    # Raw pixels stay unrotated/unscaled in the environment-side client.
    np.testing.assert_array_equal(core.adapter.forwards[0][0]["agentview_image"], observation["agentview_image"])
    client.close_episode(context, "env1", "episode1")
    assert context not in client._chunks
    next_context = client.open_episode("env1", "episode2", 23)
    step = client.act_observation(next_context, "env1", "episode2", 1, observation,
        instruction="open the drawer", task_id="task1")
    assert step.chunk_offset == 0 and step.chunk_id not in ids
    assert core.adapter.resets == [17, 23] and len(core.adapter.forwards) == 4


@pytest.mark.parametrize("kind", ["missing", "extra", "dtype", "shape", "nan", "duplicate", "bytes", "wire_dtype", "empty_language"])
def test_strict_wire_input_rejection_does_not_consume_sequence(visual_core, observation, kind):
    core, _ = visual_core
    context = open_context(core)
    request = act_request(core, context, observation)
    if kind == "missing": del request.observations[-1]
    elif kind == "extra": request.observations.add(name="unknown", dtype=p.FLOAT32, shape=[1], data=b"\0" * 4)
    elif kind == "duplicate": request.observations.add().CopyFrom(request.observations[0])
    elif kind == "shape": request.observations[0].shape[:] = [3, 256, 256]
    elif kind == "bytes": request.observations[0].data = b"\0"
    elif kind in ("dtype", "wire_dtype"): request.observations[0].dtype = p.FLOAT32
    elif kind == "nan": request.observations[2].data = np.full(3, np.nan, dtype="<f4").tobytes()
    elif kind == "empty_language": request.task_context.instruction_text = " "
    with pytest.raises(Rejected): core.act(request)
    assert not core.adapter.resets and not core.adapter.forwards
    assert core.act(act_request(core, context, observation)).action.inference_seq == 1


@pytest.mark.parametrize("kind", ["extra", "missing", "dtype", "shape", "nan", "not_array"])
def test_client_refuses_silent_image_or_state_coercion(observation, kind):
    if kind == "extra": observation["unregistered"] = np.zeros(1)
    elif kind == "missing": del observation["robot0_eef_pos"]
    elif kind == "dtype": observation["agentview_image"] = observation["agentview_image"].astype(np.float32)
    elif kind == "shape": observation["agentview_image"] = observation["agentview_image"].transpose(2, 0, 1)
    elif kind == "nan": observation["robot0_eef_pos"][0] = np.nan
    elif kind == "not_array": observation["robot0_eef_pos"] = [0., 0., 0.]
    with pytest.raises(ValueError): PolicyClient._observation_tensors(observation)


@pytest.mark.parametrize("version", ["libero-bddl.v1", "new-version"])
def test_language_cannot_change_inside_a_fixed_case(visual_core, observation, version):
    core, _ = visual_core
    context = open_context(core)
    core.act(act_request(core, context, observation))
    changed = act_request(core, context, observation, 2)
    changed.task_context.instruction_text = "different instruction"
    changed.task_context.context_version = version
    with pytest.raises(Rejected) as exc: core.act(changed)
    assert exc.value.error.code == "LANGUAGE_VERSION_CONFLICT"
    assert core.act(act_request(core, context, observation, 2)).action.chunk_offset == 1
    assert len(core.adapter.forwards) == 1


def test_pending_duplicate_and_result_query_never_consume_chunk_twice(visual_core, observation):
    core, _ = visual_core
    context = open_context(core)
    request = act_request(core, context, observation)
    entered, release = threading.Event(), threading.Event()
    original = core.adapter.predict_chunk
    def slow(value, instruction):
        entered.set()
        assert release.wait(5)
        return original(value, instruction)
    core.adapter.predict_chunk = slow
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(core.act, request)
        assert entered.wait(5)
        assert core.act(request).WhichOneof("outcome") == "pending"
        release.set()
        result = future.result(timeout=5)
    query = p.GetActionResultRequest(header=request.header, context_id=context,
        episode=request.episode, inference_seq=1)
    assert core.query(query).cache.action == result.action
    assert core.act(request).action == result.action
    assert len(core.adapter.forwards) == 1 and core.contexts[context].chunk_offset == 1
    changed = p.ActRequest.FromString(request.SerializeToString())
    changed.observations[0].data = b"\1" * len(changed.observations[0].data)
    with pytest.raises(Rejected) as exc: core.act(changed)
    assert exc.value.error.code == "INFERENCE_SEQUENCE_CONFLICT"


@pytest.mark.parametrize("kind", ["shape", "dtype", "nan", "range", "chunk_id", "offset", "offset_sequence"])
def test_client_rejects_invalid_actions_and_unbounded_chunk_metadata(visual_client, observation, kind):
    client, core = visual_client
    client.describe()
    context = client.open_episode("env1", "episode1")
    request = act_request(core, context, observation)
    action = core.act(request).action
    if kind == "shape": action.environment_action.shape[:] = [1, 7]
    elif kind == "dtype": action.environment_action.dtype = p.UINT8
    elif kind == "nan": action.environment_action.data = np.full(7, np.nan, dtype="<f4").tobytes()
    elif kind == "range": action.environment_action.data = np.full(7, 1.01, dtype="<f4").tobytes()
    elif kind == "chunk_id": action.chunk_id = "x" * 129
    elif kind == "offset": action.chunk_offset = 8
    elif kind == "offset_sequence": action.chunk_offset = 1
    with pytest.raises(RuntimeError): client._validate_action(action, request)


def test_client_rejects_invalid_wire_before_rpc(visual_client, observation):
    client, core = visual_client
    context = client.open_episode("env1", "episode1")
    request = act_request(core, context, observation)
    request.observations[0].data = b"x"
    with pytest.raises(ValueError): client.act_request(request)
    assert not core.adapter.forwards


@pytest.mark.parametrize("prediction,execution", [(0, 0), (101, 8), (8, 9), (16, 0)])
def test_client_rejects_invalid_descriptor_horizons(visual_client, prediction, execution):
    client, core = visual_client
    core.prediction_horizon, core.execution_horizon = prediction, execution
    with pytest.raises(RuntimeError, match="action contract"): client.describe()


def test_large_model_startup_budget_remains_bounded(visual_core):
    _, config = visual_core
    assert PolicyCore(dict(config, startup_timeout_seconds=1800)).budgets["startup_timeout_seconds"] == 1800
    with pytest.raises(ValueError, match="startup_timeout_seconds"):
        PolicyCore(dict(config, startup_timeout_seconds=1801))
