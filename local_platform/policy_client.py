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
from .vla.profile import IO_PROFILE as VLA_IO_PROFILE, OBSERVATIONS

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
    action: object
    prediction_compute_ns: int
    payload_sha256: str
    inference_seq: int
    chunk_id: str = ""
    chunk_offset: int = 0
    prediction_horizon: int = 1
    execution_horizon: int = 1
    action_profile: str = "environment-command"


class PolicyClient:
    def __init__(self, endpoint: str, scope: dict, binding: dict, token: str):
        if not endpoint.startswith("127.0.0.1:") or not token:
            raise ValueError("Local policy endpoint must use loopback and a token")
        self.scope, self.binding = p.Scope(**scope), p.Binding(**binding)
        self.is_vla = self.binding.io_profile_id == VLA_IO_PROFILE
        self.action_dim, self.action_limit = (7, 1.) if self.is_vla else (1, 3.)
        self.prediction_horizon = self.execution_horizon = 1
        self._described = False
        self._chunks: dict[str, tuple[int, str, int]] = {}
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
        if (self.binding.io_profile_id not in (VLA_IO_PROFILE, "inverted-pendulum-state-v1")
                or descriptor.action_space != "ENVIRONMENT_COMMAND"
                or not 1 <= descriptor.execution_horizon <= descriptor.prediction_horizon <= 100
                or (not self.is_vla and (descriptor.prediction_horizon, descriptor.execution_horizon) != (1, 1))):
            raise RuntimeError("Unsupported policy action contract")
        self.prediction_horizon, self.execution_horizon = descriptor.prediction_horizon, descriptor.execution_horizon
        self._described = True
        return descriptor

    def open_episode(self, env_id: str, episode_id: str, policy_seed: int = 0, timeout: float = 5.) -> str:
        key = p.EpisodeKey(env_id=env_id, episode_id=episode_id)
        result = self._call("OpenEpisode", p.OpenEpisodeRequest(header=self._header(), episode=key, policy_seed=policy_seed), timeout).opened
        if result.episode != key or not result.context_id or result.next_inference_seq < 1:
            raise RuntimeError("Policy returned an invalid episode identity")
        return result.context_id

    def _validate_identity(self, action, request):
        if (action.binding != self.binding or action.context_id != request.context_id or action.episode != request.episode
                or action.inference_seq != request.inference_seq or action.control_step != request.control_step
                or action.next_inference_seq != request.inference_seq + 1 or action.payload_sha256 != fingerprint(request)):
            raise RuntimeError("Policy response identity mismatch")

    def _validate_chunk(self, action, request):
        if (not action.chunk_id or len(action.chunk_id.encode("utf-8")) > 128
                or action.chunk_offset >= self.execution_horizon
                or action.chunk_offset != (request.inference_seq - 1) % self.execution_horizon):
            raise RuntimeError("Policy response chunk metadata is invalid")
        previous = self._chunks.get(request.context_id)
        current = (action.inference_seq, action.chunk_id, action.chunk_offset)
        if previous:
            seq, chunk_id, _ = previous
            if action.inference_seq == seq and current != previous:
                raise RuntimeError("Policy replay changed chunk metadata")
            if action.inference_seq == seq + 1 and ((action.chunk_offset > 0) != (action.chunk_id == chunk_id)):
                raise RuntimeError("Policy response chunk identity is inconsistent")
        self._chunks[request.context_id] = current

    def _validate_action(self, action: p.Action, request: p.ActRequest) -> PolicyStep:
        self._validate_identity(action, request)
        tensor = action.environment_action
        if (tensor.name != "command" or tensor.dtype != p.FLOAT32
                or list(tensor.shape) != [self.action_dim] or len(tensor.data) != 4 * self.action_dim):
            raise RuntimeError("Policy response action shape/dtype mismatch")
        value = np.frombuffer(tensor.data, dtype="<f4").copy()
        if not np.isfinite(value).all() or np.any(np.abs(value) > self.action_limit):
            raise RuntimeError(f"Policy response action is non-finite or outside [-{self.action_limit:g},{self.action_limit:g}]")
        self._validate_chunk(action, request)
        return PolicyStep(value, action.prediction_compute_ns, action.payload_sha256, action.inference_seq,
            action.chunk_id, action.chunk_offset, self.prediction_horizon, self.execution_horizon)

    def act(self, context_id: str, env_id: str, episode_id: str, inference_seq: int, observation,
            *, task_context: dict | None = None, rpc_timeout: float = 5., recovery_timeout: float = 60.) -> PolicyStep:
        if self.is_vla:
            observations = self._observation_tensors(observation)
        else:
            value = np.asarray(observation, dtype="<f4")
            if value.shape != (4,) or not np.isfinite(value).all():
                raise ValueError("Expected a finite observation of shape (4,)")
            observations = [p.Tensor(name="proprio", dtype=p.FLOAT32, shape=[4], data=value.tobytes(order="C"))]
        if isinstance(inference_seq, bool) or not isinstance(inference_seq, int) or not 1 <= inference_seq < 2**64:
            raise ValueError("Expected an integer sequence >= 1")
        request = p.ActRequest(
            header=self._header(), context_id=context_id, episode=p.EpisodeKey(env_id=env_id, episode_id=episode_id),
            inference_seq=inference_seq, control_step=inference_seq - 1,
            observations=observations,
            task_context=p.TaskContext(**(task_context or {})),
        )
        return self.act_request(request, rpc_timeout=rpc_timeout, recovery_timeout=recovery_timeout)

    @staticmethod
    def _observation_tensors(observation: dict) -> list:
        if not isinstance(observation, dict) or set(observation) != set(OBSERVATIONS):
            raise ValueError("VLA requires exactly the five registered raw image and state tensors")
        tensors = []
        for name, (dtype, shape) in OBSERVATIONS.items():
            value = observation[name]
            expected = np.dtype("u1" if dtype == "uint8" else "<f4")
            if (not isinstance(value, np.ndarray) or value.dtype != expected or value.shape != shape
                    or not np.isfinite(value).all()):
                raise ValueError(f"Invalid raw VLA tensor {name}: expected finite {dtype} {shape}")
            tensors.append(p.Tensor(name=name, dtype=p.UINT8 if dtype == "uint8" else p.FLOAT32,
                shape=shape, data=value.tobytes(order="C")))
        return tensors

    def act_observation(self, context_id: str, env_id: str, episode_id: str, inference_seq: int,
            observation: dict, *, instruction: str, task_id: str,
            rpc_timeout: float = 5., recovery_timeout: float = 60.) -> PolicyStep:
        """Send native LIBERO tensors unchanged; model-specific transforms stay remote."""
        if not self.is_vla:
            raise ValueError("Raw visual observations require the LIBERO VLA IO profile")
        return self.act(context_id, env_id, episode_id, inference_seq, observation,
            task_context={"instruction_id": task_id, "instruction_text": instruction,
                "locale": "en", "context_version": "libero-bddl.v1"},
            rpc_timeout=rpc_timeout, recovery_timeout=recovery_timeout)

    def _validate_vla_request(self, request: p.ActRequest):
        names = [tensor.name for tensor in request.observations]
        if len(names) != len(OBSERVATIONS) or set(names) != set(OBSERVATIONS):
            raise ValueError("VLA requires exactly the five registered tensors without duplicates")
        for tensor in request.observations:
            dtype, shape = OBSERVATIONS[tensor.name]
            expected, wire = (np.dtype("u1"), p.UINT8) if dtype == "uint8" else (np.dtype("<f4"), p.FLOAT32)
            if (tensor.dtype != wire or tuple(tensor.shape) != shape
                    or len(tensor.data) != int(np.prod(shape)) * expected.itemsize
                    or not np.isfinite(np.frombuffer(tensor.data, dtype=expected)).all()):
                raise ValueError(f"Invalid VLA wire tensor {tensor.name}")
        task = request.task_context
        if (not task.instruction_text.strip() or len(task.instruction_text.encode()) > 65536
                or not task.instruction_id or not task.context_version):
            raise ValueError("VLA requires a named, versioned instruction within 65536 bytes")

    def act_request(self, request: p.ActRequest, *, rpc_timeout: float = 5., recovery_timeout: float = 60.) -> PolicyStep:
        """Retain exact bytes across timeout/query/replay. The caller owns one env.step."""
        if request.header.scope != self.scope or rpc_timeout <= 0 or recovery_timeout <= 0:
            raise ValueError("Invalid request scope or timeout budget")
        if request.ByteSize() > MAX_MESSAGE_BYTES or request.inference_seq < 1 or request.control_step + 1 != request.inference_seq:
            raise ValueError("Invalid request size, sequence or control step")
        if self.is_vla:
            self._validate_vla_request(request)
            if not self._described:
                self.describe(timeout=rpc_timeout)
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
        closed = self._call("CloseEpisode", p.CloseEpisodeRequest(header=self._header(), context_id=context_id,
            episode=p.EpisodeKey(env_id=env_id, episode_id=episode_id)), timeout).closed
        if closed.context_id != context_id:
            raise RuntimeError("Policy returned an invalid closed context")
        self._chunks.pop(context_id, None)
        return closed

    def close(self):
        self.channel.close()


class PolicyClientV2(PolicyClient):
    """Bound physical-robot IO client with checkpoint-independent wire payloads.

The checked replay loop is shared with v1, while every wire message uses the
separate v2 service and explicitly identifies the observation/action schemas.
    """
    def __init__(self, endpoint, scope, binding, token, integration_plan):
        from .integration import INPUT_PROFILE, validate_binding
        from .rpc import policy_v2_pb2_grpc as service_v2
        self.integration_plan = validate_binding(integration_plan, require_current=True)
        if binding.get("io_profile_id") != INPUT_PROFILE or binding.get("model_id") != integration_plan["model_id"]:
            raise ValueError("Policy binding differs from the integration plan")
        super().__init__(endpoint, scope, binding, token)
        self.is_vla, self.action_dim, self.action_limit = True, None, None
        self.stub = service_v2.PolicyInferenceV2Stub(self.channel)

    def _source_action(self, action):
        if (action.binding_plan_sha256 != self.integration_plan["sha256"]
                or action.output_profile_id != self.integration_plan["output_profile"]):
            raise RuntimeError("Policy source action differs from the frozen integration profile")
        # Internal validation representation only. This is never exposed as a
        # v1 wire/environment command; PolicyStep carries its source profile.
        return p.Action(context_id=action.context_id, episode=action.episode,
            inference_seq=action.inference_seq, control_step=action.control_step,
            environment_action=action.source_action, binding=action.binding,
            payload_sha256=action.payload_sha256, next_inference_seq=action.next_inference_seq,
            chunk_id=action.chunk_id, chunk_offset=action.chunk_offset,
            prediction_compute_ns=action.prediction_compute_ns)

    def _call(self, method, request, timeout):
        from .rpc import policy_v2_pb2 as v2
        wire = v2.ActRequest(input=request, binding_plan_sha256=self.integration_plan["sha256"]) if method == "Act" else request
        response = getattr(self.stub, method)(wire, timeout=timeout, metadata=self.metadata)
        if response.WhichOneof("outcome") == "error":
            raise PolicyError(response.error)
        if method == "Act":
            if response.WhichOneof("outcome") == "action":
                return p.ActResponse(action=self._source_action(response.action))
            if response.WhichOneof("outcome") == "pending":
                return p.ActResponse(pending=response.pending)
            raise RuntimeError("Policy returned an empty v2 Act response")
        if method == "GetActionResult":
            if response.WhichOneof("outcome") != "cache":
                raise RuntimeError("Policy returned an empty v2 inference cache")
            source = response.cache
            cache = p.CachedResult(status=source.status)
            result = source.WhichOneof("result")
            if result == "action":
                cache.action.CopyFrom(self._source_action(source.action))
            elif result is not None:
                getattr(cache, result).CopyFrom(getattr(source, result))
            return p.GetActionResultResponse(cache=cache)
        return response

    def describe(self, timeout=5.):
        descriptor = self._call("Describe", p.DescribeRequest(header=self._header()), timeout).descriptor
        plan = self.integration_plan
        if (descriptor.scope != self.scope or descriptor.binding != self.binding
                or descriptor.protocol_version != "2.0.0" or descriptor.binding_plan_sha256 != plan["sha256"]
                or descriptor.input_profile_id != plan["input_profile"]
                or descriptor.output_profile_id != plan["output_profile"]
                or descriptor.prediction_horizon != plan["prediction_horizon"]
                or descriptor.execution_horizon != plan["execution_horizon"]
                or descriptor.chunk_owner != "policy_runtime"):
            raise RuntimeError("Policy v2 descriptor differs from the frozen binding")
        self.prediction_horizon, self.execution_horizon = descriptor.prediction_horizon, descriptor.execution_horizon
        self._described = True
        return descriptor

    def _validate_action(self, action, request):
        from .integration.wire import action_from_tensor
        self._validate_identity(action, request)
        try:
            value = action_from_tensor(action.environment_action)
        except (ValueError, TypeError, KeyError) as exc:
            raise RuntimeError(f"Invalid semantic policy action: {exc}") from exc
        if value.get("source_observation_seq") != request.inference_seq - action.chunk_offset:
            raise RuntimeError("Action source observation does not match its chunk")
        self._validate_chunk(action, request)
        return PolicyStep(value, action.prediction_compute_ns, action.payload_sha256, action.inference_seq,
            action.chunk_id, action.chunk_offset, self.prediction_horizon, self.execution_horizon,
            self.integration_plan["output_profile"])

    @staticmethod
    def _observation_tensors(observation):
        from .integration.wire import observation_to_tensors
        return observation_to_tensors(observation)

    def _validate_vla_request(self, request):
        from .integration.wire import observation_from_tensors
        observation = observation_from_tensors(request.observations)
        source, plan = observation["provenance"], self.integration_plan
        if any(source.get(key) != plan[target] for key, target in
               (("benchmark", "benchmark_id"), ("robot", "robot_id"), ("controlled_arm", "controlled_arm"))):
            raise ValueError("Observation embodiment differs from the frozen binding")
        task = request.task_context
        if (task.instruction_text != observation["instruction"] or task.instruction_id != plan["task_id"]
                or task.context_version != "bound-robot-instruction.v1"):
            raise ValueError("Instruction differs from the observation or frozen task")

    def act_observation(self, context_id, env_id, episode_id, inference_seq, observation, *,
                        instruction, task_id, rpc_timeout=5., recovery_timeout=60.):
        return self.act(context_id, env_id, episode_id, inference_seq, observation,
            task_context={"instruction_id": task_id, "instruction_text": instruction,
                          "locale": "en", "context_version": "bound-robot-instruction.v1"},
            rpc_timeout=rpc_timeout, recovery_timeout=recovery_timeout)
