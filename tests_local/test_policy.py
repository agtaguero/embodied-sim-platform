"""Real safetensors and independent-process policy protocol tests."""
import hashlib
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
from safetensors.numpy import save_file

from local_platform.policy_adapter import LinearTanhPolicy, canonical_manifest_hash, linear_tanh_action
from local_platform.policy_client import PolicyClient, PolicyError
from local_platform.policy_runtime import PolicyCore, PolicyService, Rejected
from local_platform.rpc import policy_pb2 as p
from local_platform.rpc import policy_pb2_grpc as service

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def artifacts(tmp_path):
    weights = tmp_path / "weights.safetensors"
    manifest_path = tmp_path / "manifest.json"
    W = np.asarray([[1., -2., .5, .25]], dtype=np.float32)
    b = np.asarray([.1], dtype=np.float32)
    save_file({"W": W, "b": b}, str(weights))
    manifest = {"id": "model_test", "name": "Continuous control test baseline", "algorithm": "linear-tanh-v1",
        "task_id": "InvertedPendulum-v5", "io_profile_id": "inverted-pendulum-state-v1",
        "weights_sha256": hashlib.sha256(weights.read_bytes()).hexdigest(), "training": {"method": "test_fixture"}}
    manifest_path.write_text(json.dumps(manifest))
    config = {
        "weights_path": str(weights), "manifest_path": str(manifest_path), "token": "private-test-token-123456789",
        "scope": {"project_id": "local", "run_id": "run1", "attempt_id": "attempt1", "shard_id": "shard1", "policy_epoch": "epoch1"},
        "binding": {"model_id": manifest["id"], "model_manifest_sha256": canonical_manifest_hash(manifest),
            "policy_runtime_release_id": "numpy-policy-local-v1", "policy_adapter_release_id": "linear-tanh-v1",
            "io_profile_id": manifest["io_profile_id"], "execution_profile_id": "inverted-pendulum-local-v1"},
    }
    return weights, manifest_path, manifest, config, W, b


def request(core, context, seq=1, observation=(.1, -.02, .3, -.4)):
    return p.ActRequest(header=p.Header(scope=core.scope, request_id="trace1"), context_id=context,
        episode=p.EpisodeKey(env_id="env1", episode_id="episode1"), inference_seq=seq, control_step=seq - 1,
        observations=[p.Tensor(name="proprio", dtype=p.FLOAT32, shape=[4], data=np.asarray(observation, dtype="<f4").tobytes())])


def opened(core):
    q = p.OpenEpisodeRequest(header=p.Header(scope=core.scope), episode=p.EpisodeKey(env_id="env1", episode_id="episode1"), policy_seed=1)
    return q, core.open(q).opened.context_id


def test_real_weights_golden_and_manifest_binding(artifacts):
    weights, manifest, _, config, W, b = artifacts
    adapter = LinearTanhPolicy(weights, manifest)
    observation = np.asarray([.1, -.02, .3, -.4], dtype=np.float32)
    expected = (3 * np.tanh(W.astype(float) @ observation.astype(float) + b)).astype(np.float32)
    np.testing.assert_array_equal(adapter.predict(observation), expected)
    np.testing.assert_array_equal(linear_tanh_action(W, b, observation), expected)
    assert len(adapter.validation_report()["golden"]) == 3
    config["binding"]["model_manifest_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="binding"):
        PolicyCore(config)


@pytest.mark.parametrize("kind", ["hash", "shape", "dtype", "nonfinite", "extra", "oversize", "pickle"])
def test_restricted_loader_rejects_bad_artifacts(artifacts, kind):
    weights, manifest_path, manifest, _, W, b = artifacts
    tensors = {"W": W, "b": b}
    if kind == "hash":
        manifest["weights_sha256"] = "0" * 64
    elif kind == "oversize":
        weights.write_bytes(b"a" * (1024 * 1024 + 1))
    elif kind == "pickle":
        weights.write_bytes(b"not a safetensors checkpoint")
    else:
        if kind == "shape": tensors["W"] = np.zeros((4, 1), dtype=np.float32)
        if kind == "dtype": tensors["W"] = W.astype(np.float64)
        if kind == "nonfinite": tensors["b"] = np.asarray([float("nan")], dtype=np.float32)
        if kind == "extra": tensors["hidden"] = b
        save_file(tensors, str(weights))
    if kind != "hash":
        manifest["weights_sha256"] = hashlib.sha256(weights.read_bytes()).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(Exception):
        LinearTanhPolicy(weights, manifest_path)


def test_validation_cli_runs_in_another_process(artifacts, tmp_path):
    weights, manifest, _, _, _, _ = artifacts
    output = tmp_path / "validation.json"
    result = subprocess.run([sys.executable, "-m", "local_platform.model_validate", "--weights", str(weights),
        "--manifest", str(manifest), "--output", str(output)], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    report = json.loads(output.read_text())
    assert report["valid"] and report["validator_pid"] != os.getpid()
    assert report["model_kind"] == "continuous_control_baseline"
    weights.write_bytes(b"corrupt")
    result = subprocess.run([sys.executable, "-m", "local_platform.model_validate", "--weights", str(weights),
        "--manifest", str(manifest), "--output", str(output)], cwd=ROOT, capture_output=True, text=True, timeout=20)
    assert result.returncode == 1
    assert not json.loads(output.read_text())["valid"]


def test_sequence_replay_expiry_and_episode_tombstone(artifacts):
    core = PolicyCore(artifacts[3])
    open_request, context = opened(core)
    assert core.open(open_request).opened.context_id == context
    q = request(core, context)
    result = core.act(q)
    q.header.request_id = "new-trace"
    assert core.act(q) == result
    assert core.prediction_calls == 1
    q.observations[0].data = np.ones(4, dtype="<f4").tobytes()
    with pytest.raises(Rejected) as exc:
        core.act(q)
    assert exc.value.error.code == "INFERENCE_SEQUENCE_CONFLICT"
    core.act(request(core, context, 2))
    query = p.GetActionResultRequest(header=q.header, context_id=context, episode=q.episode, inference_seq=1)
    assert core.query(query).cache.status == p.EXPIRED
    with pytest.raises(Rejected) as exc:
        core.act(request(core, context, 1))
    assert exc.value.error.code == "INFERENCE_RESULT_EXPIRED"
    close = p.CloseEpisodeRequest(header=q.header, context_id=context, episode=q.episode)
    assert not core.close(close).closed.already_closed
    assert core.close(close).closed.already_closed
    with pytest.raises(Rejected) as exc:
        core.open(open_request)
    assert exc.value.error.code == "EPISODE_CLOSED"


def test_invalid_input_does_not_consume_sequence_and_scope_checked_first(artifacts):
    core = PolicyCore(artifacts[3])
    _, context = opened(core)
    q = request(core, context)
    q.observations[0].shape[:] = [2, 2]
    with pytest.raises(Rejected): core.act(q)
    q = request(core, context)
    q.observations.add().CopyFrom(q.observations[0])
    with pytest.raises(Rejected): core.act(q)
    q = request(core, context)
    q.header.scope.policy_epoch = "stale"
    with pytest.raises(Rejected) as exc: core.act(q)
    assert exc.value.error.code == "POLICY_SCOPE_MISMATCH"
    assert core.act(request(core, context)).action.inference_seq == 1
    assert core.prediction_calls == 1


def test_one_inflight_computation_and_cached_failure(artifacts):
    core = PolicyCore(artifacts[3])
    _, context = opened(core)
    started, release = threading.Event(), threading.Event()
    def failure(_):
        started.set()
        assert release.wait(5)
        raise ValueError("deterministic model failure")
    core.adapter.predict = failure
    q = request(core, context)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(core.act, q)
        assert started.wait(5)
        assert core.act(q).WhichOneof("outcome") == "pending"
        with pytest.raises(Rejected) as exc: core.act(request(core, context, 2))
        assert exc.value.error.code == "BUSY"
        release.set()
        failed = future.result(timeout=5)
    assert failed.error.code == "POLICY_ERROR" and failed.error.command_accepted
    assert core.act(q) == failed and core.prediction_calls == 1
    query = p.GetActionResultRequest(header=q.header, context_id=context, episode=q.episode, inference_seq=1)
    assert core.query(query).cache.failure == failed.error
    with pytest.raises(Rejected) as exc: core.act(request(core, context, 2))
    assert exc.value.error.code == "EPISODE_FAILED"


def test_compute_budget_is_a_cached_policy_failure(artifacts):
    config = dict(artifacts[3], max_prediction_compute_ms=1)
    core = PolicyCore(config)
    _, context = opened(core)
    original = core.adapter.predict
    def slow(observation):
        time.sleep(.005)
        return original(observation)
    core.adapter.predict = slow
    q = request(core, context)
    result = core.act(q)
    assert result.error.code == "POLICY_ERROR"
    assert "compute budget" in result.error.detail
    assert core.act(q) == result and core.prediction_calls == 1


def test_deadline_recovers_cached_action_without_reprediction(artifacts):
    config = artifacts[3]
    core = PolicyCore(config)
    original = core.adapter.predict
    def slow(observation):
        time.sleep(.08)
        return original(observation)
    core.adapter.predict = slow
    server = grpc.server(ThreadPoolExecutor(max_workers=4))
    service.add_PolicyInferenceServicer_to_server(PolicyService(core), server)
    port = server.add_insecure_port("127.0.0.1:0")
    server.start()
    client = PolicyClient(f"127.0.0.1:{port}", config["scope"], config["binding"], config["token"])
    try:
        client.describe()
        context = client.open_episode("env1", "episode1")
        result = client.act(context, "env1", "episode1", 1, np.zeros(4), rpc_timeout=.01, recovery_timeout=2.)
        assert result.action.shape == (1,) and core.prediction_calls == 1
        np.testing.assert_array_equal(result.action, original(np.zeros(4, dtype="<f4")))
        wrong = PolicyClient(f"127.0.0.1:{port}", config["scope"], config["binding"], "wrong")
        try:
            with pytest.raises(grpc.RpcError) as exc: wrong.describe()
            assert exc.value.code() == grpc.StatusCode.UNAUTHENTICATED
        finally:
            wrong.close()
    finally:
        client.close()
        server.stop(0).wait()


def test_real_policy_subprocess_and_framework_free_environment_client(artifacts, tmp_path):
    config = artifacts[3]
    config_file, ready_file = tmp_path / "private-config.json", tmp_path / "ready.json"
    config_file.write_text(json.dumps(config))
    process = subprocess.Popen([sys.executable, "-m", "local_platform.policy_runtime", "--config", str(config_file),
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
        client = PolicyClient(ready["endpoint"], config["scope"], config["binding"], config["token"])
        client.describe()
        context = client.open_episode("env1", "episode1", 5)
        result = client.act(context, "env1", "episode1", 1, np.zeros(4))
        np.testing.assert_allclose(result.action, [3 * np.tanh(.1)], atol=1e-7)
        assert client.close_episode(context, "env1", "episode1").context_id == context
        probe = subprocess.run([sys.executable, "-c", "import sys; import local_platform.policy_client; assert 'local_platform.policy_adapter' not in sys.modules; assert 'safetensors' not in sys.modules; assert 'torch' not in sys.modules"], cwd=ROOT, capture_output=True, text=True, timeout=10)
        assert probe.returncode == 0, probe.stderr
    finally:
        if client: client.close()
        process.terminate()
        try: process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)
