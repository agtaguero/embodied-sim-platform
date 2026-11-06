"""Dedicated loopback gRPC inference process for registered robot policies.

The local process transport does not claim production TLS/workload isolation.
Each launch owns one immutable model/scope and a private bearer credential.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import os
from pathlib import Path
import signal
import threading
import time
import uuid

import grpc
import numpy as np

from .rpc import policy_pb2 as p
from .rpc import policy_pb2_grpc as service

MAX_MESSAGE_BYTES = 32 * 1024 * 1024


class Rejected(Exception):
    def __init__(self, code, detail, accepted=False, recovery="FIX_REQUEST"):
        self.error = p.Error(code=code, detail=detail, command_accepted=accepted, recovery_action=recovery)


@dataclass
class Episode:
    context_id: str
    env_id: str
    episode_id: str
    seed: int
    next_seq: int = 1
    ledger: dict = field(default_factory=dict)
    pending: p.Pending | None = None
    cached: p.ActResponse | None = None
    cached_seq: int = 0
    language: tuple | None = None
    closed: bool = False
    failed: bool = False
    adapter_initialized: bool = False
    chunk: object | None = None
    chunk_offset: int = 0
    chunk_id: str = ""


def _fingerprint(request):
    # Same canonical wire rule as PolicyClient; request_id is tracing only.
    canonical = p.ActRequest()
    canonical.CopyFrom(request)
    canonical.header.request_id = ""
    observations = sorted(canonical.observations, key=lambda tensor: tensor.name)
    del canonical.observations[:]
    canonical.observations.extend(observations)
    return hashlib.sha256(canonical.SerializeToString(deterministic=True)).hexdigest()


class PolicyCore:
    def __init__(self, config: dict, adapter=None):
        self.scope, self.binding = p.Scope(**config["scope"]), p.Binding(**config["binding"])
        for message in (self.scope, self.binding):
            if any(not getattr(message, item.name) or len(getattr(message, item.name)) > 128 for item in message.DESCRIPTOR.fields):
                raise ValueError("Every scope/binding field must contain 1..128 characters")
        self.token = config["token"]
        if not isinstance(self.token, str) or len(self.token) < 16:
            raise ValueError("Policy token must contain at least 16 characters")
        self.budgets = {}
        for name, default, maximum in (
            ("max_contexts", 8, 128), ("max_episodes", 10000, 100000),
            ("max_episode_commands", 100000, 100000), ("max_prediction_compute_ms", 1000, 300000),
            ("rpc_wait_timeout_ms", 5000, 60000), ("recovery_deadline_ms", 60000, 600000),
            ("startup_timeout_seconds", 60, 1800),
        ):
            value = config.get(name, default)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
                raise ValueError(f"Invalid {name}")
            self.budgets[name] = value
        # Only trusted caller code can supply an adapter object. Requests and
        # stored configuration never select an arbitrary Python import path.
        injected = adapter is not None
        self.integration_plan = config.get("integration_plan")
        from .vla.benchmark_policy import configuration
        self.benchmark_policy = configuration(config)
        self.benchmark_rng_directory = config.get("benchmark_rng_directory")
        if self.benchmark_policy is None and (self.benchmark_rng_directory is not None or config.get("benchmark_rng_restore") is not None):
            raise ValueError("RNG checkpoints are restricted to the benchmark task lifecycle")
        self.generic_io = bool(self.integration_plan and self.integration_plan.get("input_profile") == "robot-observation-v1")
        if self.integration_plan is not None:
            from .integration import validate_binding
            validate_binding(self.integration_plan, require_current=True)
        if injected:
            from .integration.bindings import PHYSICAL_SCHEMA_VERSION
            if (not self.generic_io or self.integration_plan.get("schema_version") != PHYSICAL_SCHEMA_VERSION
                    or self.budgets["max_contexts"] != 1):
                raise ValueError("Injected policy adapters require one context and a physical IO binding")
            self.adapter = adapter
        elif config.get("vla_key"):
            from .vla.policy import VLAPolicy
            if self.budgets["max_contexts"] != 1:
                raise ValueError("This VLA release supports exactly one active context per model process")
            self.adapter = VLAPolicy(config)
        else:
            raise ValueError("A supported VLA model or a validated external adapter is required")
        self.action_dim = None if self.generic_io else self.adapter.action_dim
        self.prediction_horizon = getattr(self.adapter, "prediction_horizon", 1)
        self.execution_horizon = getattr(self.adapter, "execution_horizon", 1)
        if (self.binding.model_id != self.adapter.manifest["id"]
                or self.binding.model_manifest_sha256 != self.adapter.manifest_sha256
                or self.binding.io_profile_id != self.adapter.io_profile):
            raise ValueError("Frozen model/manifest/IO binding does not match loaded artifacts")
        if injected:
            from .integration.external_bindings import validate_model_binding
            manifest = self.adapter.manifest
            plan = self.integration_plan
            validate_model_binding({"id": manifest["id"], "model_kind": getattr(adapter, "model_kind", None),
                "algorithm": manifest.get("descriptor", {}).get("algorithm"), "status": "READY",
                "descriptor": manifest.get("descriptor"), "content_sha256": self.adapter.manifest_sha256}, plan)
            if (manifest.get("release_id") != plan["release_id"]
                    or self.binding.policy_adapter_release_id != plan["release_id"]
                    or getattr(adapter, "weights_sha256", None) != plan["weights_sha256"]
                    or getattr(adapter, "output_profile", None) != plan["output_profile"]
                    or self.prediction_horizon != plan["prediction_horizon"]
                    or self.execution_horizon != plan["execution_horizon"]
                    or type(self.prediction_horizon) is not int or type(self.execution_horizon) is not int):
                raise ValueError("Injected policy adapter differs from frozen release/weights/IO/horizons")
            if any(not callable(getattr(adapter, name, None)) for name in ("reset", "predict_chunk", "validation_report")):
                raise ValueError("Injected policy adapter must implement reset, predict_chunk and validation_report")
        # Fixed independent warmup only; no evaluation cases or hidden state.
        self.validation = self.adapter.validation_report()
        if self.benchmark_policy is not None:
            if not callable(getattr(self.adapter, "reset_episode", None)):
                raise ValueError("Benchmark policy requires history-only episode reset support")
            # Validation consumes RNG independently. Start the task stream only
            # afterwards; opening episodes must never rewind it.
            self.adapter.reset(self.benchmark_policy["seed"])
            self.validation = {**self.validation, "benchmark_policy": self.benchmark_policy}
        if self.benchmark_rng_directory is not None:
            from .vla.rng_checkpoint import SCHEMA, binding_for, read_checkpoint, validate_directory
            if any(not callable(getattr(self.adapter, method, None)) for method in ("export_rng_state", "restore_rng_state")):
                raise ValueError("Benchmark policy adapter does not support typed RNG checkpoints")
            self.benchmark_rng_directory = validate_directory(self.benchmark_rng_directory)
            self.benchmark_rng_binding = binding_for(config, self.adapter, self.benchmark_policy)
            restore = config.get("benchmark_rng_restore")
            if restore is not None:
                document = read_checkpoint(restore, self.benchmark_rng_binding)
                self.adapter.restore_rng_state(document["state"])
            self.validation = {**self.validation, "benchmark_rng_checkpoint": {
                "schema": SCHEMA, "binding": self.benchmark_rng_binding,
                "directory": self.benchmark_rng_directory, "restored": restore is not None,
                "restore_sha256": restore["sha256"] if restore is not None else None}}
        elif config.get("benchmark_rng_restore") is not None:
            raise ValueError("RNG restore requires a private checkpoint output directory")
        self.lock = threading.Lock()
        self.contexts: dict[str, Episode] = {}
        self.keys: dict[tuple, str] = {}
        self.prediction_calls = 0
        self.prediction_compute_ns = 0

    def check(self, request):
        if request.header.scope != self.scope:
            raise Rejected("POLICY_SCOPE_MISMATCH", "Scope or policy epoch is stale", recovery="ABORT_EPISODE")
        if request.ByteSize() > MAX_MESSAGE_BYTES:
            raise Rejected("MESSAGE_TOO_LARGE", "Entire message exceeds 32 MiB")

    def _episode(self, request):
        episode = self.contexts.get(request.context_id)
        if episode is None or (episode.env_id, episode.episode_id) != (request.episode.env_id, request.episode.episode_id):
            raise Rejected("EPISODE_MISMATCH", "Unknown context or episode identity", recovery="ABORT_EPISODE")
        return episode

    def describe(self, request):
        self.check(request)
        return p.DescribeResponse(descriptor=p.Descriptor(protocol_version="1.0.0", scope=self.scope,
            binding=self.binding, max_contexts=self.budgets["max_contexts"], max_request_bytes=MAX_MESSAGE_BYTES,
            max_response_bytes=MAX_MESSAGE_BYTES, prediction_horizon=self.prediction_horizon, execution_horizon=self.execution_horizon,
            action_space="ENVIRONMENT_COMMAND"))

    def open(self, request):
        self.check(request)
        if self.benchmark_policy is not None and request.policy_seed != self.benchmark_policy["seed"]:
            raise Rejected("TASK_SEED_CONFLICT", "Episode seed differs from the frozen benchmark task seed")
        key = (request.episode.env_id, request.episode.episode_id)
        if any(not value or len(value) > 128 for value in key):
            raise Rejected("INVALID_EPISODE", "Episode identifiers must contain 1..128 characters")
        with self.lock:
            if key in self.keys:
                episode = self.contexts[self.keys[key]]
                if episode.closed:
                    raise Rejected("EPISODE_CLOSED", "A closed episode cannot be reopened", recovery="ABORT_EPISODE")
                if episode.seed != request.policy_seed:
                    raise Rejected("EPISODE_SEED_CONFLICT", "The episode already has a different seed")
            else:
                if len(self.contexts) >= self.budgets["max_episodes"]:
                    raise Rejected("EPISODE_BUDGET", "Epoch episode budget exhausted", recovery="ABORT_EPISODE")
                if sum(not item.closed for item in self.contexts.values()) >= self.budgets["max_contexts"]:
                    raise Rejected("CONTEXT_LIMIT", "Maximum active contexts reached")
                episode = Episode(uuid.uuid4().hex, *key, request.policy_seed)
                self.contexts[episode.context_id] = episode
                self.keys[key] = episode.context_id
            return p.OpenEpisodeResponse(opened=p.Opened(context_id=episode.context_id,
                episode=request.episode, next_inference_seq=episode.next_seq))

    def act(self, request):
        self.check(request)
        with self.lock:
            episode = self._episode(request)
            if episode.closed:
                raise Rejected("EPISODE_CLOSED", "Episode is closed", recovery="ABORT_EPISODE")
            names = [value.name for value in request.observations]
            if len(set(names)) != len(names):
                raise Rejected("INVALID_TENSOR", "Duplicate observation names")
            digest, seq = _fingerprint(request), request.inference_seq
            if seq in episode.ledger:
                if episode.ledger[seq] != digest:
                    raise Rejected("INFERENCE_SEQUENCE_CONFLICT", "Same sequence has a different payload")
                if episode.pending and episode.pending.inference_seq == seq:
                    return p.ActResponse(pending=episode.pending)
                if episode.cached_seq == seq and episode.cached is not None:
                    return p.ActResponse.FromString(episode.cached.SerializeToString())
                raise Rejected("INFERENCE_RESULT_EXPIRED", "Accepted response is no longer cached", True, "ABORT_EPISODE")
            if episode.failed:
                raise Rejected("EPISODE_FAILED", "An accepted inference failed; close the episode", recovery="ABORT_EPISODE")
            if episode.pending:
                raise Rejected("BUSY", "Only one Act may be in flight per context", recovery="QUERY_RESULT")
            if seq != episode.next_seq or request.control_step + 1 != seq:
                raise Rejected("OUT_OF_ORDER", "Expected next sequence and control_step=sequence-1")
            if seq > self.budgets["max_episode_commands"]:
                raise Rejected("COMMAND_BUDGET", "Episode command budget exhausted", recovery="ABORT_EPISODE")
            if self.generic_io:
                from .integration.wire import observation_from_tensors
                try:
                    observation = observation_from_tensors(request.observations)
                    source = observation["provenance"]
                    if (source.get("benchmark") != self.integration_plan["benchmark_id"]
                            or source.get("robot") != self.integration_plan["robot_id"]
                            or source.get("controlled_arm") != self.integration_plan["controlled_arm"]):
                        raise ValueError("Observation embodiment differs from the frozen binding")
                except (ValueError, TypeError, KeyError) as exc:
                    raise Rejected("INVALID_TENSOR", str(exc)) from exc
            else:
                specifications = self.adapter.observation_specs
                if set(names) != set(specifications):
                    raise Rejected("INVALID_TENSOR", "VLA requires exactly the registered native image and state tensors")
                observation = {}
                for tensor in request.observations:
                    dtype, shape = specifications[tensor.name]
                    numpy_dtype, wire_dtype = ("u1", p.UINT8) if dtype == "uint8" else ("<f4", p.FLOAT32)
                    size = int(np.prod(shape)) * np.dtype(numpy_dtype).itemsize
                    if tensor.dtype != wire_dtype or tuple(tensor.shape) != shape or len(tensor.data) != size:
                        raise Rejected("INVALID_TENSOR", f"Invalid shape, dtype or byte count for {tensor.name}")
                    value = np.frombuffer(tensor.data, dtype=numpy_dtype).reshape(shape).copy()
                    if not np.isfinite(value).all():
                        raise Rejected("INVALID_TENSOR", "Non-finite state observations are forbidden")
                    observation[tensor.name] = value
            task = request.task_context
            language = (task.instruction_id, task.instruction_text, task.locale, task.context_version)
            if episode.language and language[:3] != episode.language[:3] and language[3] == episode.language[3]:
                raise Rejected("LANGUAGE_VERSION_CONFLICT", "Changed task text requires a new context version")
            if len(task.instruction_text.encode()) > 65536:
                raise Rejected("INVALID_CONTEXT", "Task text exceeds registered limit")
            if (not task.instruction_text.strip() or not task.instruction_id or not task.context_version):
                raise Rejected("INVALID_CONTEXT", "VLA requires a named, versioned task instruction")
            if self.generic_io and (task.instruction_text != observation["instruction"]
                                    or task.instruction_id != self.integration_plan["task_id"]):
                raise Rejected("INVALID_CONTEXT", "Instruction differs from the observation or frozen task")
            if episode.language is not None and language != episode.language:
                raise Rejected("LANGUAGE_VERSION_CONFLICT", "This fixed VLA case cannot change language mid-episode")
            episode.language = language
            episode.ledger[seq] = digest
            episode.next_seq += 1
            episode.cached, episode.cached_seq = None, 0
            episode.pending = p.Pending(inference_seq=seq, payload_sha256=digest)

        # Accepted computation survives RPC cancellation. Duplicates observe pending
        # or this cached completion and never execute another forward pass.
        started = time.monotonic_ns()
        try:
            if not episode.adapter_initialized:
                if self.benchmark_policy is not None:
                    self.adapter.reset_episode()
                else:
                    self.adapter.reset(episode.seed)
                episode.adapter_initialized = True
            if episode.chunk is None or episode.chunk_offset >= self.execution_horizon:
                episode.chunk = self.adapter.predict_chunk(observation, task.instruction_text)
                if self.generic_io and (not isinstance(episode.chunk, (list, tuple))
                                        or len(episode.chunk) != self.prediction_horizon):
                    raise ValueError("Semantic action chunk differs from its declared horizon")
                episode.chunk_offset = 0
                episode.chunk_id = f"{episode.context_id}:{seq}"
            offset = episode.chunk_offset
            value = episode.chunk[offset].copy()
            episode.chunk_offset += 1
            chunk_id = episode.chunk_id
            compute_ns = time.monotonic_ns() - started
            if compute_ns > self.budgets["max_prediction_compute_ms"] * 1_000_000:
                raise TimeoutError("Completed prediction exceeded its compute budget")
            if self.generic_io:
                from .integration.wire import action_to_tensor
                value["source_observation_seq"] = seq - offset
                tensor = action_to_tensor(value)
            else:
                tensor = p.Tensor(name="command", dtype=p.FLOAT32, shape=[self.action_dim], data=value.tobytes())
            response = p.ActResponse(action=p.Action(context_id=episode.context_id, episode=request.episode,
                inference_seq=seq, control_step=request.control_step,
                environment_action=tensor,
                binding=self.binding, payload_sha256=digest, next_inference_seq=seq + 1,
                chunk_id=chunk_id, chunk_offset=offset, prediction_compute_ns=compute_ns))
        except Exception as exc:
            compute_ns = time.monotonic_ns() - started
            response = p.ActResponse(error=p.Error(code="POLICY_ERROR", detail=str(exc),
                command_accepted=True, recovery_action="ABORT_EPISODE"))
        with self.lock:
            self.prediction_calls += 1
            self.prediction_compute_ns += compute_ns
            episode.pending = None
            episode.cached, episode.cached_seq = response, seq
            episode.failed = response.WhichOneof("outcome") == "error"
        return response

    def query(self, request):
        self.check(request)
        with self.lock:
            episode = self._episode(request)
            seq = request.inference_seq
            if seq < 1:
                raise Rejected("INVALID_SEQUENCE", "Inference sequence starts at one")
            if episode.closed:
                return p.GetActionResultResponse(cache=p.CachedResult(status=p.EXPIRED))
            if episode.pending and episode.pending.inference_seq == seq:
                cache = p.CachedResult(status=p.IN_PROGRESS, pending=episode.pending)
            elif episode.cached_seq == seq and episode.cached is not None:
                cache = p.CachedResult(status=p.COMPLETED)
                if episode.cached.WhichOneof("outcome") == "error":
                    cache.failure.CopyFrom(episode.cached.error)
                else:
                    cache.action.CopyFrom(episode.cached.action)
            else:
                cache = p.CachedResult(status=p.EXPIRED if seq in episode.ledger else p.NOT_SEEN)
            return p.GetActionResultResponse(cache=cache)

    def close(self, request):
        self.check(request)
        with self.lock:
            episode = self._episode(request)
            if episode.pending:
                raise Rejected("BUSY", "An accepted inference is still in progress", recovery="QUERY_RESULT")
            already_closed = episode.closed
            if not already_closed and self.benchmark_rng_directory is not None:
                from .vla.rng_checkpoint import write_checkpoint
                try:
                    write_checkpoint(self.benchmark_rng_directory, episode.episode_id, self.benchmark_rng_binding,
                                     self.adapter.export_rng_state())
                except Exception as exc:
                    raise Rejected("RNG_CHECKPOINT_FAILED", f"Could not save the episode RNG checkpoint: {type(exc).__name__}",
                                   recovery="ABORT_EPISODE") from exc
            episode.closed = True
            episode.ledger.clear()
            episode.cached = None
            episode.language = None
            episode.chunk = None
            return p.CloseEpisodeResponse(closed=p.Closed(context_id=episode.context_id, already_closed=already_closed))


class PolicyService(service.PolicyInferenceServicer):
    def __init__(self, core):
        self.core = core

    def _call(self, handler, request, context, response_type):
        values = [item.value for item in context.invocation_metadata() if item.key == "authorization"]
        if len(values) != 1 or not hmac.compare_digest(values[0], "Bearer " + self.core.token):
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid policy credential")
        try:
            return handler(request)
        except Rejected as exc:
            return response_type(error=exc.error)

    def Describe(self, request, context):
        return self._call(self.core.describe, request, context, p.DescribeResponse)

    def OpenEpisode(self, request, context):
        return self._call(self.core.open, request, context, p.OpenEpisodeResponse)

    def Act(self, request, context):
        return self._call(self.core.act, request, context, p.ActResponse)

    def GetActionResult(self, request, context):
        return self._call(self.core.query, request, context, p.GetActionResultResponse)

    def CloseEpisode(self, request, context):
        return self._call(self.core.close, request, context, p.CloseEpisodeResponse)


class PolicyServiceV2:
    """Explicit source-action transport backed by the same replay-safe core.

Core computation and its immutable ledger are reused, but no v1 endpoint is
registered for a bound v2 process and no source command is presented on the
wire as an executable environment command.
    """
    def __init__(self, core, plan):
        from .integration import validate_binding
        self.core, self.plan = core, validate_binding(plan, require_current=True)
        if (core.binding.model_id != plan["model_id"] or core.binding.io_profile_id != plan["input_profile"]
                or core.execution_horizon != plan["execution_horizon"] or core.prediction_horizon != plan["prediction_horizon"]):
            raise ValueError("Policy runtime differs from its frozen v2 descriptor")

    def _call(self, handler, request, context, response_type):
        values = [item.value for item in context.invocation_metadata() if item.key == "authorization"]
        if len(values) != 1 or not hmac.compare_digest(values[0], "Bearer " + self.core.token):
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid policy credential")
        try:
            return handler(request)
        except Rejected as exc:
            return response_type(error=exc.error)

    def _action(self, action):
        from .rpc import policy_v2_pb2 as v2
        return v2.Action(context_id=action.context_id, episode=action.episode,
            inference_seq=action.inference_seq, control_step=action.control_step,
            source_action=action.environment_action, binding=action.binding,
            payload_sha256=action.payload_sha256, next_inference_seq=action.next_inference_seq,
            chunk_id=action.chunk_id, chunk_offset=action.chunk_offset,
            prediction_compute_ns=action.prediction_compute_ns,
            binding_plan_sha256=self.plan["sha256"], output_profile_id=self.plan["output_profile"])

    def _describe(self, request):
        from .rpc import policy_v2_pb2 as v2
        self.core.check(request)
        return v2.DescribeResponse(descriptor=v2.Descriptor(protocol_version="2.0.0",
            scope=self.core.scope, binding=self.core.binding, binding_plan_sha256=self.plan["sha256"],
            input_profile_id=self.plan["input_profile"], output_profile_id=self.plan["output_profile"],
            prediction_horizon=self.core.prediction_horizon, execution_horizon=self.core.execution_horizon,
            chunk_owner="policy_runtime"))

    def _act(self, request):
        from .rpc import policy_v2_pb2 as v2
        if request.binding_plan_sha256 != self.plan["sha256"]:
            raise Rejected("BINDING_PLAN_MISMATCH", "Request integration plan differs from the frozen model session")
        if request.ByteSize() > MAX_MESSAGE_BYTES:
            raise Rejected("MESSAGE_TOO_LARGE", "Entire v2 message exceeds 32 MiB")
        result = self.core.act(request.input)
        outcome = result.WhichOneof("outcome")
        if outcome == "action":
            return v2.ActResponse(action=self._action(result.action))
        return v2.ActResponse(**{outcome: getattr(result, outcome)})

    def _query(self, request):
        from .rpc import policy_v2_pb2 as v2
        result = self.core.query(request).cache
        cache = v2.CachedResult(status=result.status)
        outcome = result.WhichOneof("result")
        if outcome == "action":
            cache.action.CopyFrom(self._action(result.action))
        elif outcome is not None:
            getattr(cache, outcome).CopyFrom(getattr(result, outcome))
        return v2.GetActionResultResponse(cache=cache)

    def Describe(self, request, context):
        from .rpc import policy_v2_pb2 as v2
        return self._call(self._describe, request, context, v2.DescribeResponse)

    def OpenEpisode(self, request, context):
        return self._call(self.core.open, request, context, p.OpenEpisodeResponse)

    def Act(self, request, context):
        from .rpc import policy_v2_pb2 as v2
        return self._call(self._act, request, context, v2.ActResponse)

    def GetActionResult(self, request, context):
        from .rpc import policy_v2_pb2 as v2
        return self._call(self._query, request, context, v2.GetActionResultResponse)

    def CloseEpisode(self, request, context):
        return self._call(self.core.close, request, context, p.CloseEpisodeResponse)


def main():
    # A control-plane crash must also stop its independently spawned policy.
    import ctypes
    import sys
    parent = os.getppid()
    if sys.platform == "linux":
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0 or os.getppid() != parent:
            raise RuntimeError("Cannot bind policy lifecycle to its parent process")
    parser = argparse.ArgumentParser(description="Isolated continuous-control policy gRPC runtime")
    parser.add_argument("--config", required=True)
    parser.add_argument("--ready-file", required=True)
    args = parser.parse_args()
    started = time.monotonic()
    config = json.loads(Path(args.config).read_text())
    core = PolicyCore(config)
    if len(json.dumps(core.validation, allow_nan=False).encode("utf-8")) >= 1024 * 1024:
        raise ValueError("Policy validation evidence exceeds the 1 MiB ready-file budget")
    if time.monotonic() - started > core.budgets["startup_timeout_seconds"]:
        raise TimeoutError("Policy loading and warmup exceeded startup budget")
    server = grpc.server(ThreadPoolExecutor(max_workers=16), options=[
        ("grpc.max_send_message_length", MAX_MESSAGE_BYTES), ("grpc.max_receive_message_length", MAX_MESSAGE_BYTES),
    ])
    if config.get("integration_plan") is not None:
        from .rpc import policy_v2_pb2_grpc as service_v2
        service_v2.add_PolicyInferenceV2Servicer_to_server(PolicyServiceV2(core, config["integration_plan"]), server)
    else:
        service.add_PolicyInferenceServicer_to_server(PolicyService(core), server)
    port = server.add_insecure_port("127.0.0.1:0")
    if port == 0:
        raise RuntimeError("Cannot bind private policy endpoint")
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    server.start()
    ready = {"endpoint": f"127.0.0.1:{port}", "pid": os.getpid(), "manifest_sha256": core.adapter.manifest_sha256,
        "weights_sha256": core.adapter.weights_sha256, "model_kind": getattr(core.adapter, "model_kind", "vision_language_action"),
        "protocol_version": "2.0.0" if config.get("integration_plan") is not None else "1.0.0", "budgets": core.budgets, "startup_seconds": time.monotonic() - started,
        "validation": core.validation}
    if config.get("integration_plan") is not None:
        ready["integration_plan_sha256"] = config["integration_plan"]["sha256"]
        ready["input_profile_id"] = config["integration_plan"]["input_profile"]
        ready["output_profile_id"] = config["integration_plan"]["output_profile"]
    path = Path(args.ready_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(ready, sort_keys=True, indent=2))
    temporary.replace(path)
    stopped.wait()
    server.stop(1).wait(2)


if __name__ == "__main__":
    main()
