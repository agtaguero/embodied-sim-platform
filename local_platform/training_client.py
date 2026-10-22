"""Synchronous four-RPC SDK; uncertain commands retain their original bytes."""
from __future__ import annotations

import time
import uuid

import grpc
import numpy as np

from local_platform.rpc import simulation_pb2 as pb
from local_platform.rpc import simulation_pb2_grpc as rpc


class TrainingError(RuntimeError):
    def __init__(self, error):
        self.code = error.code
        self.command_accepted = error.command_accepted if error.HasField("command_accepted") else None
        self.physics_effect = error.physics_effect
        self.recovery_action = error.recovery_action
        super().__init__(f"{pb.BusinessErrorCode.Name(error.code)}: {error.message}")


class TrainingClient:
    def __init__(self, endpoint, token, shard, *, timeout=10, recovery_seconds=30):
        host, separator, port = endpoint.rpartition(":")
        if host != "127.0.0.1" or not separator or not port.isdecimal() or not 1 <= int(port) <= 65535:
            raise ValueError("Local training requires an explicit loopback endpoint")
        self.channel = grpc.insecure_channel(endpoint, options=[("grpc.max_receive_message_length", 1048576),
                                                                 ("grpc.max_send_message_length", 1048576)])
        self.stub = rpc.SimulationDataPlaneStub(self.channel)
        self.auth = (("authorization", "Bearer " + token),)
        self.shard = pb.ShardReference(**shard)
        self.timeout, self.recovery_seconds = timeout, recovery_seconds
        self.last_request = None
        self.descriptor = self.describe()
        self.n = len(self.descriptor.env_ids)
        if self.descriptor.contract_version != "0.6.1" or self.descriptor.api_version != "v1" or self.descriptor.binding.task_release_id != "InvertedPendulum-v5" or self.descriptor.binding.policy_io_profile_id != "inverted-pendulum-state-v1":
            self.close()
            raise RuntimeError("Unexpected training shard contract or PolicyIO binding")
        if len(self.descriptor.observation_specs) != 1 or list(self.descriptor.observation_specs[0].shape) != [self.n, 4] or len(self.descriptor.action_specs) != 1 or list(self.descriptor.action_specs[0].shape) != [self.n, 1]:
            self.close()
            raise RuntimeError("Unexpected training tensor schema")
        observation_spec, action_spec = self.descriptor.observation_specs[0], self.descriptor.action_specs[0]
        if observation_spec.name != "proprio" or observation_spec.dtype != pb.TENSOR_DTYPE_FLOAT32 or action_spec.name != "command" or action_spec.dtype != pb.TENSOR_DTYPE_FLOAT32 or not action_spec.finite_only:
            self.close()
            raise RuntimeError("Unexpected training tensor dtype/name or finite-action contract")
        for bound, expected in ((action_spec.lower_bound, -3.), (action_spec.upper_bound, 3.)):
            if bound.dtype != pb.TENSOR_DTYPE_FLOAT32 or list(bound.shape) != [] or len(bound.data) != 4 or np.frombuffer(bound.data, dtype="<f4")[0] != expected:
                self.close()
                raise RuntimeError("Training action bounds do not match the shared PolicyIO")
        self.next_seq = self.descriptor.command_window.next_command_seq
        self.episode_ids = list(self.descriptor.episode_ids)
        self.states = list(self.descriptor.slot_states)
        self.observations = None

    def metadata(self):
        return pb.RequestMetadata(shard=self.shard, request_id=uuid.uuid4().hex)

    def _check_metadata(self, metadata):
        if metadata.shard != self.shard:
            raise RuntimeError("Response scope/epoch differs from the addressed training shard")

    def describe(self):
        response = self.stub.DescribeShard(pb.DescribeShardRequest(metadata=self.metadata()), metadata=self.auth, timeout=self.timeout)
        self._check_metadata(response.metadata)
        if response.WhichOneof("outcome") == "error":
            raise TrainingError(response.error)
        if response.WhichOneof("outcome") != "descriptor":
            raise RuntimeError("Missing shard descriptor")
        return response.descriptor

    def query(self, sequence):
        response = self.stub.GetCommandResult(pb.GetCommandResultRequest(metadata=self.metadata(), command_seq=sequence),
                                             metadata=self.auth, timeout=self.timeout)
        self._check_metadata(response.metadata)
        if response.WhichOneof("outcome") == "error":
            raise TrainingError(response.error)
        return response.cache

    def _consume(self, result):
        if result.WhichOneof("outcome") == "failure":
            raise TrainingError(result.failure)
        outcome = result.WhichOneof("outcome")
        if outcome not in ("reset", "step"):
            raise RuntimeError("Command result has no committed transition")
        state = getattr(result, outcome).state
        if list(state.env_ids) != list(self.descriptor.env_ids) or len(state.observations) != 1:
            raise RuntimeError("Invalid response state batch")
        observation = state.observations[0]
        if observation.name != "proprio" or observation.dtype != pb.TENSOR_DTYPE_FLOAT32 or list(observation.shape) != [self.n, 4] or len(observation.data) != self.n * 16:
            raise RuntimeError("Invalid observation tensor")
        values = np.frombuffer(observation.data, dtype="<f4").reshape(self.n, 4).copy()
        if not np.isfinite(values).all():
            raise RuntimeError("Nonfinite native observation")
        self.observations = values
        self.episode_ids, self.states = list(state.episode_ids), list(state.slot_states)
        self.next_seq = result.command_window.next_command_seq
        return result

    def execute(self, method, request):
        # Keep exactly the same protobuf bytes for retries after an unknown outcome.
        request_type = type(request)
        payload = request.SerializeToString(deterministic=True)
        self.last_request = (method, payload)
        sequence = request.header.command_seq
        deadline = time.monotonic() + self.recovery_seconds
        send = True
        delay = .1
        while True:
            try:
                if send:
                    response = getattr(self.stub, method)(request_type.FromString(payload), metadata=self.auth, timeout=self.timeout)
                    self._check_metadata(response.metadata)
                    outcome = response.WhichOneof("outcome")
                    if outcome == "error":
                        raise TrainingError(response.error)
                    if outcome == "result":
                        if response.result.command_seq != sequence:
                            raise RuntimeError("Response command sequence mismatch")
                        return self._consume(response.result)
                    if outcome != "pending":
                        raise RuntimeError("Empty mutating response")
                cache = self.query(sequence)
                if cache.status == pb.RESULT_CACHE_STATUS_COMPLETED:
                    return self._consume(cache.result)
                if cache.status == pb.RESULT_CACHE_STATUS_EXPIRED:
                    raise RuntimeError("Training command result expired; stop this trajectory")
                send = cache.status == pb.RESULT_CACHE_STATUS_NOT_SEEN
                if cache.status not in (pb.RESULT_CACHE_STATUS_IN_PROGRESS, pb.RESULT_CACHE_STATUS_NOT_SEEN):
                    raise RuntimeError("Unknown result-cache status")
            except grpc.RpcError as exc:
                if exc.code() not in (grpc.StatusCode.DEADLINE_EXCEEDED, grpc.StatusCode.UNAVAILABLE):
                    raise
                send = False
            if time.monotonic() >= deadline:
                raise TimeoutError("Training command recovery deadline exceeded; outcome remains uncertain")
            time.sleep(delay)
            delay = min(1., delay * 1.5)

    def reset(self, seeds, indices=None):
        indices = list(range(self.n)) if indices is None else list(indices)
        if len(seeds) != len(indices):
            raise ValueError("One seed is required per reset target")
        request = pb.ResetRequest(header=pb.CommandHeader(metadata=self.metadata(), command_seq=self.next_seq),
            targets=[pb.ResetTarget(env_id=self.descriptor.env_ids[i], expected_episode_id=self.episode_ids[i], seed=int(seed))
                     for i, seed in zip(indices, seeds)])
        return self.execute("Reset", request).reset

    def step(self, actions, behavior_policy_version="training"):
        values = np.asarray(actions, dtype="<f4", order="C")
        request = pb.StepRequest(header=pb.CommandHeader(metadata=self.metadata(), command_seq=self.next_seq),
            actions=[pb.Tensor(name="command", dtype=pb.TENSOR_DTYPE_FLOAT32, shape=values.shape, data=values.tobytes())],
            expected_episode_ids=self.episode_ids, action_mask=[state == pb.SLOT_STATE_ACTIVE for state in self.states],
            behavior_policy_version=behavior_policy_version)
        return self.execute("Step", request).step

    def close(self):
        self.channel.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
