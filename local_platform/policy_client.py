"""Environment-side gRPC client; deliberately does not import model code."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import time
import uuid

import grpc
import numpy as np

from .rpc import policy_pb2 as p
from .rpc import policy_pb2_grpc as service

MAX_MESSAGE_BYTES = 32 * 1024 * 1024


def fingerprint(request: p.ActRequest) -> str:
    canonical = p.ActRequest()
    canonical.CopyFrom(request)
    canonical.header.request_id = ""
    observations = sorted(canonical.observations, key=lambda value: value.name)
    del canonical.observations[:]
    canonical.observations.extend(observations)
    return hashlib.sha256(canonical.SerializeToString(deterministic=True)).hexdigest()


class PolicyError(RuntimeError):
    def __init__(self, error: p.Error):
        self.code = error.code
        self.accepted = error.command_accepted if error.HasField("command_accepted") else None
        self.recovery_action = error.recovery_action
        super().__init__(f"{error.code}: {error.detail}")


@dataclass(frozen=True)
class PolicyStep:
    action: np.ndarray
    prediction_compute_ns: int
    payload_sha256: str
    inference_seq: int


class PolicyClient:
    def __init__(self, endpoint: str, scope: dict, binding: dict, token: str):
        if not endpoint.startswith("127.0.0.1:") or not token:
            raise ValueError("Local policy endpoint must use loopback and a token")
        self.scope, self.binding = p.Scope(**scope), p.Binding(**binding)
        self.channel = grpc.insecure_channel(endpoint, options=[
            ("grpc.max_send_message_length", MAX_MESSAGE_BYTES),
            ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
            ("grpc.enable_retries", 0),
        ])
        self.stub = service.PolicyInferenceStub(self.channel)
        self.metadata = (("authorization", "Bearer " + token),)

    def _header(self) -> p.Header:
        return p.Header(scope=self.scope, request_id=uuid.uuid4().hex)

    def _call(self, method: str, request, timeout: float):
        response = getattr(self.stub, method)(request, timeout=timeout, metadata=self.metadata)
        if response.WhichOneof("outcome") == "error":
            raise PolicyError(response.error)
        return response

    def describe(self, timeout: float = 5.):
        descriptor = self._call("Describe", p.DescribeRequest(header=self._header()), timeout).descriptor
        if descriptor.scope != self.scope or descriptor.binding != self.binding or descriptor.protocol_version != "1.0.0":
            raise RuntimeError("Policy scope, model binding or protocol mismatch")
        if descriptor.action_space != "ENVIRONMENT_COMMAND" or descriptor.prediction_horizon != 1 or descriptor.execution_horizon != 1:
            raise RuntimeError("Unsupported policy action contract")
        return descriptor

    def open_episode(self, env_id: str, episode_id: str, policy_seed: int = 0, timeout: float = 5.) -> str:
        key = p.EpisodeKey(env_id=env_id, episode_id=episode_id)
        result = self._call("OpenEpisode", p.OpenEpisodeRequest(header=self._header(), episode=key, policy_seed=policy_seed), timeout).opened
        if result.episode != key or not result.context_id or result.next_inference_seq < 1:
            raise RuntimeError("Policy returned an invalid episode identity")
        return result.context_id

    def _validate_action(self, action: p.Action, request: p.ActRequest) -> PolicyStep:
        if (action.binding != self.binding or action.context_id != request.context_id or action.episode != request.episode
                or action.inference_seq != request.inference_seq or action.control_step != request.control_step
                or action.next_inference_seq != request.inference_seq + 1 or action.payload_sha256 != fingerprint(request)):
            raise RuntimeError("Policy response identity mismatch")
        tensor = action.environment_action
        if tensor.name != "command" or tensor.dtype != p.FLOAT32 or list(tensor.shape) != [1] or len(tensor.data) != 4:
            raise RuntimeError("Policy response action shape/dtype mismatch")
        value = np.frombuffer(tensor.data, dtype="<f4").copy()
        if not np.isfinite(value).all() or np.any(np.abs(value) > 3.):
            raise RuntimeError("Policy response action is non-finite or outside [-3,3]")
        return PolicyStep(value, action.prediction_compute_ns, action.payload_sha256, action.inference_seq)

    def act(self, context_id: str, env_id: str, episode_id: str, inference_seq: int, observation,
            *, task_context: dict | None = None, rpc_timeout: float = 5., recovery_timeout: float = 60.) -> PolicyStep:
        value = np.asarray(observation, dtype="<f4")
        if value.shape != (4,) or not np.isfinite(value).all() or inference_seq < 1:
            raise ValueError("Expected a finite observation of shape (4,) and sequence >= 1")
        request = p.ActRequest(
            header=self._header(), context_id=context_id, episode=p.EpisodeKey(env_id=env_id, episode_id=episode_id),
            inference_seq=inference_seq, control_step=inference_seq - 1,
            observations=[p.Tensor(name="proprio", dtype=p.FLOAT32, shape=[4], data=value.tobytes(order="C"))],
            task_context=p.TaskContext(**(task_context or {})),
        )
        return self.act_request(request, rpc_timeout=rpc_timeout, recovery_timeout=recovery_timeout)

    def act_request(self, request: p.ActRequest, *, rpc_timeout: float = 5., recovery_timeout: float = 60.) -> PolicyStep:
        """Retain exact bytes across timeout/query/replay. The caller owns one env.step."""
        if request.header.scope != self.scope or rpc_timeout <= 0 or recovery_timeout <= 0:
            raise ValueError("Invalid request scope or timeout budget")
        request = p.ActRequest.FromString(request.SerializeToString(deterministic=True))
        deadline, send = time.monotonic() + recovery_timeout, True
        while time.monotonic() < deadline:
            try:
                timeout = min(rpc_timeout, deadline - time.monotonic())
                if send:
                    response = self._call("Act", request, timeout)
                    if response.WhichOneof("outcome") == "action":
                        return self._validate_action(response.action, request)
                    if response.WhichOneof("outcome") != "pending":
                        raise RuntimeError("Policy returned an empty Act response")
                    send = False
                else:
                    query = p.GetActionResultRequest(header=request.header, context_id=request.context_id,
                        episode=request.episode, inference_seq=request.inference_seq)
                    cache = self._call("GetActionResult", query, timeout).cache
                    if cache.status == p.COMPLETED:
                        if cache.WhichOneof("result") == "failure":
                            raise PolicyError(cache.failure)
                        if cache.WhichOneof("result") != "action":
                            raise RuntimeError("Completed inference has no action or failure")
                        return self._validate_action(cache.action, request)
                    if cache.status == p.EXPIRED:
                        raise RuntimeError("Inference result expired; abort this episode")
                    if cache.status == p.NOT_SEEN:
                        send = True
                    elif cache.status != p.IN_PROGRESS:
                        raise RuntimeError("Invalid inference cache status")
            except grpc.RpcError as exc:
                if exc.code() not in (grpc.StatusCode.DEADLINE_EXCEEDED, grpc.StatusCode.UNAVAILABLE):
                    raise
                send = False
            time.sleep(min(.01, max(0., deadline - time.monotonic())))
        raise TimeoutError("Inference result is unknown; do not advance physics")

    def close_episode(self, context_id: str, env_id: str, episode_id: str, timeout: float = 5.):
        return self._call("CloseEpisode", p.CloseEpisodeRequest(header=self._header(), context_id=context_id,
            episode=p.EpisodeKey(env_id=env_id, episode_id=episode_id)), timeout).closed

    def close(self):
        self.channel.close()
