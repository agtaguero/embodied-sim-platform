"""RPC transport tests with explicit test doubles for the three supported VLAs.

These tests establish transport semantics, not real checkpoint inference.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import grpc
import numpy as np
import pytest

from local_platform.models.policy_client import PolicyClient
from local_platform.models.policy_runtime import PolicyCore, PolicyService, Rejected
from local_platform.rpc import policy_pb2 as p
from local_platform.rpc import policy_pb2_grpc as service
from local_platform.integration.native_profile import IO_PROFILE
from tests.models.policy_transport_fixture import TransportTestVLA
from tests.models.test_vla_policy import act_request as request

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(params=["pi05-libero", "groot17-libero10", "oft-libero10"])
def policy_config(monkeypatch, request):
    monkeypatch.setattr("local_platform.vla.policy.VLAPolicy", TransportTestVLA)
    key = request.param
    return {
        "vla_key": key, "max_contexts": 1, "token": "private-test-token-123456789",
        "scope": {"project_id": "local", "run_id": "run1", "attempt_id": "attempt1", "shard_id": "shard1", "policy_epoch": "epoch1"},
        "binding": {"model_id": "transport-test-" + key, "model_manifest_sha256": "a" * 64,
            "policy_runtime_release_id": "test-vla-runtime", "policy_adapter_release_id": key,
            "io_profile_id": IO_PROFILE, "execution_profile_id": "libero-common-v1"},
    }


def opened(core):
    q = p.OpenEpisodeRequest(header=p.Header(scope=core.scope), episode=p.EpisodeKey(env_id="env1", episode_id="episode1"), policy_seed=1)
    return q, core.open(q).opened.context_id


def test_vla_manifest_binding_must_match_loaded_adapter(policy_config, monkeypatch):
    adapter = TransportTestVLA(policy_config)
    monkeypatch.setattr("local_platform.vla.policy.VLAPolicy", lambda _: adapter)
    policy_config["binding"]["model_manifest_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="binding"):
        PolicyCore(policy_config)


def test_sequence_replay_expiry_and_episode_tombstone(policy_config, vla_policy_observation):
    core = PolicyCore(policy_config)
    open_request, context = opened(core)
    assert core.open(open_request).opened.context_id == context
    q = request(core, context, vla_policy_observation)
    result = core.act(q)
    q.header.request_id = "new-trace"
    assert core.act(q) == result
    assert core.prediction_calls == 1
    q.observations[0].data = bytes([1]) + q.observations[0].data[1:]
    with pytest.raises(Rejected) as exc:
        core.act(q)
    assert exc.value.error.code == "INFERENCE_SEQUENCE_CONFLICT"
    core.act(request(core, context, vla_policy_observation, 2))
    query = p.GetActionResultRequest(header=q.header, context_id=context, episode=q.episode, inference_seq=1)
    assert core.query(query).cache.status == p.EXPIRED
    with pytest.raises(Rejected) as exc:
        core.act(request(core, context, vla_policy_observation, 1))
    assert exc.value.error.code == "INFERENCE_RESULT_EXPIRED"
    close = p.CloseEpisodeRequest(header=q.header, context_id=context, episode=q.episode)
    assert not core.close(close).closed.already_closed
    assert core.close(close).closed.already_closed
    with pytest.raises(Rejected) as exc:
        core.open(open_request)
    assert exc.value.error.code == "EPISODE_CLOSED"


def test_invalid_input_does_not_consume_sequence_and_scope_checked_first(policy_config, vla_policy_observation):
    core = PolicyCore(policy_config)
    _, context = opened(core)
    q = request(core, context, vla_policy_observation)
    q.observations[0].shape[:] = [2, 2]
    with pytest.raises(Rejected): core.act(q)
    q = request(core, context, vla_policy_observation)
    q.observations.add().CopyFrom(q.observations[0])
    with pytest.raises(Rejected): core.act(q)
    q = request(core, context, vla_policy_observation)
    q.header.scope.policy_epoch = "stale"
    with pytest.raises(Rejected) as exc: core.act(q)
    assert exc.value.error.code == "POLICY_SCOPE_MISMATCH"
    assert core.act(request(core, context, vla_policy_observation)).action.inference_seq == 1
    assert core.prediction_calls == 1


def test_one_inflight_computation_and_cached_failure(policy_config, vla_policy_observation):
    core = PolicyCore(policy_config)
    _, context = opened(core)
    started, release = threading.Event(), threading.Event()
    def failure(_, instruction):
        started.set()
        assert release.wait(5)
        raise ValueError("deterministic test adapter failure")
    core.adapter.predict_chunk = failure
    q = request(core, context, vla_policy_observation)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(core.act, q)
        assert started.wait(5)
        assert core.act(q).WhichOneof("outcome") == "pending"
        with pytest.raises(Rejected) as exc: core.act(request(core, context, vla_policy_observation, 2))
        assert exc.value.error.code == "BUSY"
        release.set()
        failed = future.result(timeout=5)
    assert failed.error.code == "POLICY_ERROR" and failed.error.command_accepted
    assert core.act(q) == failed and core.prediction_calls == 1
    query = p.GetActionResultRequest(header=q.header, context_id=context, episode=q.episode, inference_seq=1)
    assert core.query(query).cache.failure == failed.error
    with pytest.raises(Rejected) as exc: core.act(request(core, context, vla_policy_observation, 2))
    assert exc.value.error.code == "EPISODE_FAILED"


def test_compute_budget_is_a_cached_policy_failure(policy_config, vla_policy_observation):
    config = dict(policy_config, max_prediction_compute_ms=1)
    core = PolicyCore(config)
    _, context = opened(core)
    original = core.adapter.predict_chunk
    def slow(vla_policy_observation, instruction):
        time.sleep(.005)
        return original(vla_policy_observation, instruction)
    core.adapter.predict_chunk = slow
    q = request(core, context, vla_policy_observation)
    result = core.act(q)
    assert result.error.code == "POLICY_ERROR"
    assert "compute budget" in result.error.detail
    assert core.act(q) == result and core.prediction_calls == 1


def test_deadline_recovers_cached_action_without_reprediction(policy_config, vla_policy_observation):
    config = policy_config
    core = PolicyCore(config)
    original = core.adapter.predict_chunk
    def slow(vla_policy_observation, instruction):
        time.sleep(.08)
        return original(vla_policy_observation, instruction)
    core.adapter.predict_chunk = slow
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    service.add_PolicyInferenceServicer_to_server(PolicyService(core), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    client = PolicyClient(f"127.0.0.1:{port}", config["scope"], config["binding"], config["token"])
    try:
        client.describe()
        context = client.open_episode("env1", "episode1")
        result = client.act_observation(context, "env1", "episode1", 1, vla_policy_observation,
            instruction="put the book in the caddy", task_id="task0", rpc_timeout=.01, recovery_timeout=2.)
        assert result.action.shape == (7,) and core.prediction_calls == 1
        np.testing.assert_array_equal(result.action, np.zeros(7, dtype=np.float32))
        assert len(core.adapter.forwards) == 1
        wrong = PolicyClient(f"127.0.0.1:{port}", config["scope"], config["binding"], "wrong")
        try:
            with pytest.raises(grpc.RpcError) as exc: wrong.describe()
            assert exc.value.code() == grpc.StatusCode.UNAUTHENTICATED
        finally:
            wrong.close()
    finally:
        client.close()
        server.stop(0).wait()


def test_policy_subprocess_and_framework_free_environment_client(policy_config, vla_policy_observation, tmp_path):
    config = policy_config
    config_file, ready_file = tmp_path / "private-config.json", tmp_path / "ready.json"
    config_file.write_text(json.dumps(config))
    process = subprocess.Popen([sys.executable, str(ROOT / "tests/models/policy_transport_fixture.py"), "--config", str(config_file),
        "--ready-file", str(ready_file)], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
    client = None
    try:
        deadline = time.monotonic() + 20
        while not ready_file.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        if not ready_file.exists():
            process.terminate()
            stdout, stderr = process.communicate(timeout=5)
            pytest.fail(f"Policy did not become ready: {stdout} {stderr}")
        ready = json.loads(ready_file.read_text())
        assert ready["pid"] == process.pid != os.getpid()
        assert ready["budgets"]["max_prediction_compute_ms"] == 1000
        assert ready["model_kind"] == "vision_language_action"
        assert ready["validation"] == {"test_only": True}
        client = PolicyClient(ready["endpoint"], config["scope"], config["binding"], config["token"])
        client.describe()
        context = client.open_episode("env1", "episode1", 5)
        result = client.act_observation(context, "env1", "episode1", 1, vla_policy_observation,
            instruction="put the book in the caddy", task_id="task0")
        np.testing.assert_array_equal(result.action, np.zeros(7, dtype=np.float32))
        assert client.close_episode(context, "env1", "episode1").context_id == context
        probe = subprocess.run([sys.executable, "-c", "import sys; import local_platform.models.policy_client; assert 'local_platform.vla.policy' not in sys.modules; assert 'safetensors' not in sys.modules; assert 'torch' not in sys.modules; assert 'jax' not in sys.modules"], cwd=ROOT, capture_output=True, text=True, timeout=10)
        assert probe.returncode == 0, probe.stderr
    finally:
        if client: client.close()
        process.terminate()
        try: process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)
