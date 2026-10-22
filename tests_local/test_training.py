import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import grpc
import numpy as np
import pytest
from safetensors.numpy import load_file

from local_platform.policy_adapter import linear_tanh_action
from local_platform.rpc import simulation_pb2 as pb
from local_platform.training_client import TrainingClient, TrainingError

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def native_session(tmp_path):
    processes = []

    def start(**overrides):
        directory = tmp_path / uuid.uuid4().hex
        directory.mkdir()
        config = {"token": uuid.uuid4().hex, "project_id": "test", "session_id": uuid.uuid4().hex,
                  "shard_id": "shard-0", "worker_epoch": uuid.uuid4().hex, "horizon": 3,
                  "max_wall_seconds": 120, "max_env_steps": 50000, **overrides}
        config_path, ready = directory / "config.json", directory / "ready.json"
        config_path.write_text(json.dumps(config))
        log = (directory / "environment.log").open("w")
        process = subprocess.Popen([sys.executable, "-m", "local_platform.training_env", "--config", str(config_path),
                                    "--ready-file", str(ready)], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        processes.append((process, log))
        deadline = time.monotonic() + 20
        while not ready.exists():
            if process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError((directory / "environment.log").read_text())
            time.sleep(.05)
        info = json.loads(ready.read_text())
        return info, config, directory

    yield start
    for process, log in processes:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        log.close()


def client_for(info, config):
    return TrainingClient(info["endpoint"], config["token"], info["shard"])


def test_real_rpc_replay_does_not_advance_and_done_does_not_autoreset(native_session):
    info, config, _ = native_session()
    assert info["pid"] != os.getpid()
    with client_for(info, config) as client:
        reset = client.reset([42])
        episode = reset.state.episode_ids[0]
        transition = client.step([[0.]])
        method, payload = client.last_request
        request = pb.StepRequest.FromString(payload)
        request.header.metadata.request_id = "different-trace-same-command"
        replay = client.stub.Step(request, metadata=client.auth)
        assert replay.result.step == transition
        assert list(replay.result.step.state.step_indices) == [1]
        assert client.query(2).result.step == transition
        assert client.query(999).status == pb.RESULT_CACHE_STATUS_NOT_SEEN
        assert client.describe().command_window.next_command_seq == 3
        client.step([[0.]])
        final = client.step([[0.]])
        assert list(final.state.step_indices) == [3]
        assert list(final.truncated) == [True]
        assert list(final.state.slot_states) == [pb.SLOT_STATE_DONE]
        assert final.state.episode_ids[0] == episode
        terminal = client.observations.copy()
        with pytest.raises(TrainingError) as caught:
            client.step([[0.]])
        assert caught.value.code == pb.BUSINESS_ERROR_CODE_NO_ACTIVE_ENVIRONMENTS
        assert caught.value.command_accepted is False
        assert client.describe().command_window.next_command_seq == 5
        assert np.array_equal(client.observations, terminal)
        next_episode = client.reset([43])
        assert next_episode.previous_episode_ids[0] == episode
        assert next_episode.state.episode_ids[0] != episode
        assert list(next_episode.state.step_indices) == [0]


def test_two_native_slots_preflight_masks_and_hold_done_observation(native_session):
    info, config, _ = native_session(num_envs=2, horizon=2)
    with client_for(info, config) as client:
        client.reset([42, 43])
        with pytest.raises(TrainingError) as caught:
            client.step([[0.], [4.]])
        assert caught.value.code == pb.BUSINESS_ERROR_CODE_ACTION_OUT_OF_BOUNDS
        assert client.describe().command_window.next_command_seq == 2
        request = pb.StepRequest.FromString(client.last_request[1])
        request.actions[0].data = np.zeros((2, 1), dtype="<f4").tobytes()
        request.action_mask[:] = [True, False]
        bad = client.stub.Step(request, metadata=client.auth)
        assert bad.error.code == pb.BUSINESS_ERROR_CODE_INVALID_ACTION_MASK
        first = client.step([[0.], [0.]])
        assert list(first.state.step_indices) == [1, 1]
        first_other = client.observations[1].copy()
        subset = client.reset([44], indices=[0])
        assert list(subset.reset_applied) == [True, False]
        assert list(subset.interrupted_previous_episode) == [True, False]
        assert np.array_equal(first_other, client.observations[1])
        second = client.step([[0.], [0.]])
        assert list(second.state.slot_states) == [pb.SLOT_STATE_ACTIVE, pb.SLOT_STATE_DONE]
        terminal = client.observations[1].copy()
        last = client.step([[0.], [123.]])  # bounds apply only to active rows
        assert list(last.valid_transition) == [True, False]
        assert last.rewards[1] == 0 and not last.terminated[1] and not last.truncated[1]
        assert np.array_equal(terminal, client.observations[1])
        assert list(last.state.step_indices) == [2, 2]


def test_epoch_auth_sequence_conflict_and_expired_results(native_session):
    info, config, _ = native_session(cache_results=1, horizon=10)
    with client_for(info, config) as client:
        client.reset([42])
        client.step([[0.]])
        old = pb.StepRequest.FromString(client.last_request[1])
        client.step([[0.]])
        assert client.query(2).status == pb.RESULT_CACHE_STATUS_EXPIRED
        expired = client.stub.Step(old, metadata=client.auth)
        assert expired.error.code == pb.BUSINESS_ERROR_CODE_RESULT_EXPIRED
        assert expired.error.command_accepted
        altered = pb.StepRequest.FromString(client.last_request[1])
        altered.actions[0].data = np.asarray([[1.]], dtype="<f4").tobytes()
        conflict = client.stub.Step(altered, metadata=client.auth)
        assert conflict.error.code == pb.BUSINESS_ERROR_CODE_SEQUENCE_CONFLICT
        assert client.describe().command_window.next_command_seq == 4
        altered.header.command_seq = 90
        assert client.stub.Step(altered, metadata=client.auth).error.code == pb.BUSINESS_ERROR_CODE_OUT_OF_ORDER
        request = pb.GetCommandResultRequest(metadata=client.metadata(), command_seq=2)
        request.metadata.shard.worker_epoch = "old-epoch"
        stale = client.stub.GetCommandResult(request, metadata=client.auth)
        assert stale.error.code == pb.BUSINESS_ERROR_CODE_STALE_WORKER_EPOCH
        assert not stale.error.HasField("command_accepted")
        with pytest.raises(grpc.RpcError) as caught:
            client.stub.DescribeShard(pb.DescribeShardRequest(metadata=client.metadata()), metadata=(("authorization", "Bearer wrong"),))
        assert caught.value.code() == grpc.StatusCode.UNAUTHENTICATED


def test_sdk_recovers_a_lost_reply_without_a_second_native_step(native_session):
    info, config, _ = native_session(horizon=10)
    with client_for(info, config) as client:
        client.reset([42])
        original = client.stub.Step
        calls = []

        class LostReply(grpc.RpcError):
            def code(self):
                return grpc.StatusCode.DEADLINE_EXCEEDED

        def lose_reply(request, **kwargs):
            response = original(request, **kwargs)  # Actual native transition commits remotely.
            calls.append(response)
            raise LostReply()

        client.stub.Step = lose_reply
        recovered = client.step([[0.]])
        assert len(calls) == 1
        assert recovered == calls[0].result.step
        assert list(recovered.state.step_indices) == [1]
        client.stub.Step = original
        subsequent = client.step([[0.]])
        assert list(subsequent.state.step_indices) == [2]


def test_transition_budget_rejects_before_acceptance(native_session):
    info, config, _ = native_session(horizon=10, max_env_steps=1)
    with client_for(info, config) as client:
        client.reset([42])
        client.step([[0.]])
        saved = client.observations.copy()
        with pytest.raises(TrainingError) as caught:
            client.step([[0.]])
        assert caught.value.code == pb.BUSINESS_ERROR_CODE_SESSION_BUDGET_EXHAUSTED
        assert caught.value.command_accepted is False
        assert client.query(3).status == pb.RESULT_CACHE_STATUS_NOT_SEEN
        assert client.describe().command_window.next_command_seq == 3
        assert client.describe().lease_and_budget.remaining_env_control_steps == 0
        assert np.array_equal(saved, client.observations)


def test_independent_cem_learns_from_real_rpc_transitions(native_session):
    info, config, directory = native_session(horizon=200)
    training = {"endpoint": info["endpoint"], "token": config["token"], "shard": info["shard"],
                "iterations": 6, "population": 12, "episodes_per_candidate": 1,
                "seed": 42, "max_wall_seconds": 90, "max_env_steps": 30000}
    path = directory / "training-config.json"
    path.write_text(json.dumps(training))
    output = directory / "model"
    process = subprocess.run([sys.executable, "-m", "local_platform.trainer", "--config", str(path),
                              "--output-dir", str(output)], cwd=ROOT, capture_output=True, text=True, timeout=100)
    assert process.returncode == 0, process.stdout + process.stderr
    report = json.loads((output / "training.json").read_text())
    assert report["trainer_pid"] not in (os.getpid(), info["pid"])
    assert not report["environment_modules_loaded_in_trainer"]
    assert report["parameters_changed"] and report["parameter_updates"] >= 1
    assert report["actual_transitions"] > 100
    assert report["improved_on_training_check"]
    assert report["trained_check_mean_reward"] > report["baseline_mean_reward"]
    assert max(report["training_seeds"]) < 100000
    weights = load_file(str(output / "weights.safetensors"))
    assert weights["W"].shape == (1, 4) and weights["b"].shape == (1,)
    assert weights["W"].dtype == np.float32
    for item in json.loads((output / "golden.json").read_text()):
        actual = linear_tanh_action(weights["W"], weights["b"], np.asarray(item["observation"], dtype=np.float32))
        np.testing.assert_array_equal(actual, np.asarray(item["action"], dtype=np.float32))
