"""Local, scoped four-RPC data plane over real MuJoCo environments.

The service contains no policy/model loading. Each slot owns one native env.
"""
from __future__ import annotations

import argparse
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import copy
import hashlib
import json
import os
from pathlib import Path
import secrets
import signal
import threading
import time
import uuid

import grpc
import numpy as np

from local_platform.rpc import simulation_pb2 as pb
from local_platform.rpc import simulation_pb2_grpc as rpc


def milliseconds():
    return int(time.time() * 1000)


def tensor(name, values):
    values = np.asarray(values, dtype="<f4", order="C")
    return pb.Tensor(name=name, dtype=pb.TENSOR_DTYPE_FLOAT32, shape=values.shape, data=values.tobytes())


class TrainingEnvironment(rpc.SimulationDataPlaneServicer):
    def __init__(self, config):
        import gymnasium as gym
        self.config = dict(config)
        self.n = int(config.get("num_envs", 1))
        self.horizon = int(config.get("horizon", 200))
        if not 1 <= self.n <= 2 or not 1 <= self.horizon <= 1000:
            raise ValueError("Local training supports 1–2 independent environments and horizon 1–1000")
        if config.get("task_id", "InvertedPendulum-v5") != "InvertedPendulum-v5":
            raise ValueError("Only native InvertedPendulum-v5 is registered for local training")
        self.token = config["token"]
        if not isinstance(self.token, str) or len(self.token) < 16:
            raise ValueError("A scoped token of at least 16 characters is required")
        self.scope = pb.ShardReference(**{name: config.get(name, default) for name, default in
            (("project_id", "local"), ("session_id", uuid.uuid4().hex), ("shard_id", "shard-0"),
             ("worker_epoch", uuid.uuid4().hex))})
        if any(not 1 <= len(getattr(self.scope, name)) <= 128 for name in
               ("project_id", "session_id", "shard_id", "worker_epoch")):
            raise ValueError("Invalid shard identifiers")
        self.env_ids = [f"env-{i}" for i in range(self.n)]
        self.environments = [gym.make("InvertedPendulum-v5", max_episode_steps=self.horizon) for _ in range(self.n)]
        self.dt = float(self.environments[0].unwrapped.dt)
        self.physics_dt = float(self.environments[0].unwrapped.model.opt.timestep)
        self.rows = [dict(episode="", state=pb.SLOT_STATE_UNINITIALIZED, step=0, time=0.,
                         obs=np.zeros(4, dtype="<f4")) for _ in range(self.n)]
        self.state = pb.SHARD_STATE_READY
        self.lock = threading.Lock()
        self.next_seq, self.last_seq = 1, 0
        self.pending = None
        self.fingerprints = {}
        self.results = OrderedDict()
        self.cache_size = int(config.get("cache_results", 128))
        self.max_commands = int(config.get("max_commands", 500000))
        self.remaining = int(config.get("max_env_steps", 250000))
        seconds = int(config.get("max_wall_seconds", 600))
        if not 1 <= self.cache_size <= 1024 or not 1 <= self.max_commands <= 1000000 or not 1 <= self.remaining <= 1000000 or not 1 <= seconds <= 3600:
            raise ValueError("Invalid local session resource budgets")
        self.deadline = milliseconds() + seconds * 1000
        self.actual_transitions = 0

    def _window(self):
        return pb.CommandWindow(next_command_seq=self.next_seq,
            in_progress_command_seq=self.pending.command_seq if self.pending else 0,
            last_completed_command_seq=self.last_seq, replayable_command_seqs=list(self.results))

    def _metadata(self, request):
        return pb.ResponseMetadata(shard=request.shard, request_id=request.request_id, server_unix_time_ms=milliseconds())

    def _error(self, code, message, *, accepted=False, physics=pb.PHYSICS_EFFECT_NOT_STARTED,
               recovery=pb.RECOVERY_ACTION_FIX_REQUEST):
        error = pb.BusinessError(code=code, message=message, physics_effect=physics,
                                 recovery_action=recovery, next_command_seq=self.next_seq)
        if accepted is not None:
            error.command_accepted = accepted
        return error

    def _authorize(self, metadata, context):
        received = dict(context.invocation_metadata()).get("authorization", "")
        if not secrets.compare_digest(received, "Bearer " + self.token):
            context.abort(grpc.StatusCode.UNAUTHENTICATED, "Invalid training-session credentials")
        for name in ("project_id", "session_id", "shard_id"):
            if getattr(metadata.shard, name) != getattr(self.scope, name):
                context.abort(grpc.StatusCode.PERMISSION_DENIED, "Credentials do not authorize this shard")
        if metadata.shard.worker_epoch != self.scope.worker_epoch:
            return self._error(pb.BUSINESS_ERROR_CODE_STALE_WORKER_EPOCH, "Worker epoch is not live", accepted=None,
                physics=pb.PHYSICS_EFFECT_MAY_HAVE_OCCURRED, recovery=pb.RECOVERY_ACTION_RECREATE_SESSION_AND_RESET)
        if not 1 <= len(metadata.request_id) <= 128:
            return self._error(pb.BUSINESS_ERROR_CODE_INVALID_REQUEST, "request_id must contain 1–128 characters")
        return None

    def _batch(self, rows):
        return pb.StateBatch(env_ids=self.env_ids, episode_ids=[r["episode"] for r in rows],
            slot_states=[r["state"] for r in rows], step_indices=[r["step"] for r in rows],
            sim_times_seconds=[r["time"] for r in rows],
            observation_valid=[r["state"] != pb.SLOT_STATE_UNINITIALIZED for r in rows],
            observations=[tensor("proprio", np.stack([r["obs"] for r in rows]))],
            task_contexts=[pb.PolicyTaskContext() for _ in rows])

    def DescribeShard(self, request, context):
        response = pb.DescribeShardResponse(metadata=self._metadata(request.metadata))
        error = self._authorize(request.metadata, context)
        if error:
            response.error.CopyFrom(error)
            return response
        with self.lock:
            descriptor = pb.ShardDescriptor(contract_version="0.6.1", api_version="v1",
                binding=pb.ReleaseBinding(compatibility_profile_id="local-inverted-pendulum-v1",
                    task_release_id="InvertedPendulum-v5", backend_release_id="mujoco-local",
                    robot_profile_id="cart-pole-v1", observation_profile_id="proprio-4-f32-v1",
                    action_profile_id="command-1-f32-minus3-plus3-v1", controller_profile_id="native-force-v1",
                    policy_io_profile_id="inverted-pendulum-state-v1", runtime_bundle_release_id="local-mujoco-v1",
                    backend="mujoco"), env_ids=self.env_ids,
                slot_states=[r["state"] for r in self.rows], episode_ids=[r["episode"] for r in self.rows],
                observation_specs=[pb.TensorSpec(name="proprio", dtype=pb.TENSOR_DTYPE_FLOAT32, shape=[self.n, 4], finite_only=True)],
                action_specs=[pb.TensorSpec(name="command", dtype=pb.TENSOR_DTYPE_FLOAT32, shape=[self.n, 1], finite_only=True,
                    lower_bound=tensor("minimum", -3.), upper_bound=tensor("maximum", 3.))],
                executed_command_specs=[pb.TensorSpec(name="command", dtype=pb.TENSOR_DTYPE_FLOAT32, shape=[self.n, 1], finite_only=True)],
                control_period_seconds=self.dt, physics_step_seconds=self.physics_dt,
                physics_steps_per_control=int(round(self.dt / self.physics_dt)),
                reset_mode=pb.RESET_MODE_EXPLICIT, reset_capability=pb.RESET_CAPABILITY_SUBSET_AT_CONTROL_BOUNDARY,
                limits=pb.TransportLimits(max_request_bytes=1048576, max_response_bytes=1048576, max_tensor_bytes=65536,
                    max_tensor_count=1, max_tensor_rank=2, max_envs_per_shard=2, max_inflight_mutating_commands=1,
                    max_queued_mutating_commands=0, compression_enabled=False, max_commands_per_epoch=self.max_commands),
                lease_and_budget=pb.LeaseBudgetSnapshot(lease_expires_at_unix_ms=self.deadline,
                    session_hard_deadline_unix_ms=self.deadline, remaining_env_control_steps=self.remaining),
                command_window=self._window(), state=self.state, minimum_retained_completed_results=1,
                result_cache_reserved_bytes=1048576)
            response.descriptor.CopyFrom(descriptor)
        return response

    def _validate_reset(self, request):
        indices = []
        for target in request.targets:
            if target.env_id not in self.env_ids:
                return self._error(pb.BUSINESS_ERROR_CODE_INVALID_REQUEST, "Unknown environment slot")
            i = self.env_ids.index(target.env_id)
            if target.expected_episode_id != self.rows[i]["episode"]:
                return self._error(pb.BUSINESS_ERROR_CODE_EPISODE_MISMATCH, "Reset targets a stale episode")
            if target.case_set_id or target.case_id or target.repeat_id:
                return self._error(pb.BUSINESS_ERROR_CODE_INVALID_REQUEST, "This training session does not authorize evaluation cases")
            if target.HasField("seed") and target.seed >= 100000:
                return self._error(pb.BUSINESS_ERROR_CODE_INVALID_REQUEST, "Training seeds must be below 100000")
            indices.append(i)
        if not indices or indices != sorted(set(indices)):
            return self._error(pb.BUSINESS_ERROR_CODE_INVALID_REQUEST, "Reset targets must be nonempty, unique and in slot order")
        return None

    def _validate_step(self, request):
        if list(request.expected_episode_ids) != [r["episode"] for r in self.rows]:
            return self._error(pb.BUSINESS_ERROR_CODE_EPISODE_MISMATCH, "Step episode IDs do not match all slots")
        active = [r["state"] == pb.SLOT_STATE_ACTIVE for r in self.rows]
        if list(request.action_mask) != active:
            return self._error(pb.BUSINESS_ERROR_CODE_INVALID_ACTION_MASK, "action_mask must equal the ACTIVE slots")
        if not any(active):
            return self._error(pb.BUSINESS_ERROR_CODE_NO_ACTIVE_ENVIRONMENTS, "Reset is required before another Step")
        if not 1 <= len(request.behavior_policy_version) <= 128:
            return self._error(pb.BUSINESS_ERROR_CODE_INVALID_REQUEST, "A bounded behavior policy version is required")
        if len(request.actions) != 1:
            return self._error(pb.BUSINESS_ERROR_CODE_INVALID_TENSOR, "Exactly one command tensor is required")
        action = request.actions[0]
        if action.name != "command" or action.dtype != pb.TENSOR_DTYPE_FLOAT32 or list(action.shape) != [self.n, 1] or len(action.data) != self.n * 4:
            return self._error(pb.BUSINESS_ERROR_CODE_INVALID_TENSOR, "command must be little-endian FLOAT32[N,1]")
        values = np.frombuffer(action.data, dtype="<f4")
        if not np.isfinite(values).all():
            return self._error(pb.BUSINESS_ERROR_CODE_INVALID_TENSOR, "Action contains nonfinite values")
        if np.any(np.abs(values[np.asarray(active)]) > 3):
            return self._error(pb.BUSINESS_ERROR_CODE_ACTION_OUT_OF_BOUNDS, "Active actions must lie in [-3,3]")
        if sum(active) > self.remaining:
            return self._error(pb.BUSINESS_ERROR_CODE_SESSION_BUDGET_EXHAUSTED, "Environment transition budget exhausted")
        return None

    def _apply(self, method, request, rows):
        if method == "Reset":
            previous = [r["episode"] for r in rows]
            applied, seeds, interrupted = [False] * self.n, [0] * self.n, [False] * self.n
            for target in request.targets:
                i = self.env_ids.index(target.env_id)
                seed = int(target.seed) if target.HasField("seed") else (request.header.command_seq * self.n + i) % 100000
                observation, _ = self.environments[i].reset(seed=seed)
                observation = np.asarray(observation, dtype="<f4")
                if observation.shape != (4,) or not np.isfinite(observation).all():
                    raise RuntimeError("Native reset produced an invalid observation")
                interrupted[i] = rows[i]["state"] == pb.SLOT_STATE_ACTIVE
                rows[i] = dict(episode=uuid.uuid4().hex, state=pb.SLOT_STATE_ACTIVE, step=0, time=0., obs=observation)
                applied[i], seeds[i] = True, seed
            return pb.ResetResult(state=self._batch(rows), reset_applied=applied, realized_seeds=seeds,
                                  previous_episode_ids=previous, interrupted_previous_episode=interrupted)
        actions = np.frombuffer(request.actions[0].data, dtype="<f4").reshape(self.n, 1)
        rewards, terminated, truncated, reasons = [0.] * self.n, [False] * self.n, [False] * self.n, [""] * self.n
        for i, active in enumerate(request.action_mask):
            if not active:
                continue
            observation, reward, term, trunc, _ = self.environments[i].step(actions[i].copy())
            self.actual_transitions += 1
            observation = np.asarray(observation, dtype="<f4")
            if observation.shape != (4,) or not np.isfinite(observation).all() or not np.isfinite(reward):
                raise RuntimeError("Native step produced an invalid transition")
            rows[i].update(obs=observation, step=rows[i]["step"] + 1)
            rows[i]["time"] = rows[i]["step"] * self.dt
            if term or trunc:
                rows[i]["state"] = pb.SLOT_STATE_DONE
                reasons[i] = "native_terminated" if term else "horizon_reached"
            rewards[i], terminated[i], truncated[i] = float(reward), bool(term), bool(trunc)
        return pb.StepResult(state=self._batch(rows), rewards=rewards, terminated=terminated, truncated=truncated,
            valid_transition=list(request.action_mask), end_reasons=reasons,
            executed_commands=[tensor("command", np.where(np.asarray(request.action_mask)[:, None], actions, 0))],
            behavior_policy_version=request.behavior_policy_version, success_now=[False] * self.n, success_valid=[False] * self.n)

    def _command(self, method, request, context):
        response = (pb.ResetResponse if method == "Reset" else pb.StepResponse)(metadata=self._metadata(request.header.metadata))
        error = self._authorize(request.header.metadata, context)
        if error:
            response.error.CopyFrom(error)
            return response
        semantic = type(request)()
        semantic.CopyFrom(request)
        semantic.header.metadata.request_id = ""
        digest = hashlib.sha256(method.encode() + semantic.SerializeToString(deterministic=True)).hexdigest()
        seq = request.header.command_seq
        with self.lock:
            error = None
            if seq in self.fingerprints:
                if digest != self.fingerprints[seq]:
                    error = self._error(pb.BUSINESS_ERROR_CODE_SEQUENCE_CONFLICT, "Sequence was accepted with different contents")
                elif seq in self.results:
                    response.result.CopyFrom(self.results[seq])
                    return response
                elif self.pending and seq == self.pending.command_seq:
                    response.pending.CopyFrom(self.pending)
                    return response
                else:
                    error = self._error(pb.BUSINESS_ERROR_CODE_RESULT_EXPIRED, "Accepted result was evicted; it will not execute again", accepted=True,
                        physics=pb.PHYSICS_EFFECT_MAY_HAVE_OCCURRED, recovery=pb.RECOVERY_ACTION_RESET_SHARD_OR_RECREATE_SESSION)
            elif self.pending:
                error = self._error(pb.BUSINESS_ERROR_CODE_SHARD_BUSY, "A mutating command is already in flight", recovery=pb.RECOVERY_ACTION_QUERY_OR_REPLAY_SAME_COMMAND)
            elif seq != self.next_seq:
                error = self._error(pb.BUSINESS_ERROR_CODE_OUT_OF_ORDER, "Reset and Step share one sequence starting at 1")
            elif self.state == pb.SHARD_STATE_POISONED:
                error = self._error(pb.BUSINESS_ERROR_CODE_SHARD_POISONED, "Recreate the poisoned shard", recovery=pb.RECOVERY_ACTION_RECREATE_SESSION_AND_RESET)
            elif self.state == pb.SHARD_STATE_CLOSED:
                error = self._error(pb.BUSINESS_ERROR_CODE_SESSION_CLOSED, "Session closed")
            elif milliseconds() >= self.deadline:
                error = self._error(pb.BUSINESS_ERROR_CODE_LEASE_EXPIRED, "Local session deadline elapsed")
            elif len(self.fingerprints) >= self.max_commands:
                error = self._error(pb.BUSINESS_ERROR_CODE_SESSION_BUDGET_EXHAUSTED, "Command fingerprint budget exhausted")
            elif request.ByteSize() > 1048576:
                error = self._error(pb.BUSINESS_ERROR_CODE_LIMIT_EXCEEDED, "Request exceeds local transport limit")
            else:
                error = self._validate_reset(request) if method == "Reset" else self._validate_step(request)
            if error:
                response.error.CopyFrom(error)
                return response
            accepted_at = milliseconds()
            self.fingerprints[seq] = digest
            self.next_seq += 1
            if method == "Step":
                self.remaining -= sum(request.action_mask)
            self.pending = pb.CommandPending(command_seq=seq, accepted_at_unix_ms=accepted_at, payload_sha256=digest)
            self.pending.command_window.CopyFrom(self._window())
            rows = copy.deepcopy(self.rows)
        started = time.monotonic()
        result = pb.CommandResult(command_seq=seq, accepted_at_unix_ms=accepted_at, payload_sha256=digest)
        try:
            applied = self._apply(method, request, rows)
            getattr(result, method.lower()).CopyFrom(applied)
        except Exception as exc:
            result.failure.CopyFrom(self._error(pb.BUSINESS_ERROR_CODE_EXECUTION_INTERRUPTED,
                f"Native command failed: {type(exc).__name__}: {str(exc)[:300]}", accepted=True,
                physics=pb.PHYSICS_EFFECT_MAY_HAVE_OCCURRED, recovery=pb.RECOVERY_ACTION_RECREATE_SESSION_AND_RESET))
        with self.lock:
            if result.WhichOneof("outcome") == "failure":
                self.state = pb.SHARD_STATE_POISONED
            else:
                self.rows = rows
                self.state = pb.SHARD_STATE_RUNNING
            self.pending = None
            self.last_seq = seq
            result.completed_at_unix_ms = milliseconds()
            result.command_wall_time_seconds = time.monotonic() - started
            self.results[seq] = result
            while len(self.results) > self.cache_size:
                self.results.popitem(last=False)
            result.command_window.CopyFrom(self._window())
            response.result.CopyFrom(result)
        return response

    def Reset(self, request, context):
        return self._command("Reset", request, context)

    def Step(self, request, context):
        return self._command("Step", request, context)

    def GetCommandResult(self, request, context):
        response = pb.GetCommandResultResponse(metadata=self._metadata(request.metadata))
        error = self._authorize(request.metadata, context)
        if error:
            response.error.CopyFrom(error)
            return response
        with self.lock:
            if request.command_seq < 1:
                response.error.CopyFrom(self._error(pb.BUSINESS_ERROR_CODE_INVALID_REQUEST, "command_seq must be positive"))
                return response
            cache = pb.CachedCommandResult(command_seq=request.command_seq, command_window=self._window())
            if request.command_seq in self.results:
                cache.status = pb.RESULT_CACHE_STATUS_COMPLETED
                cache.result.CopyFrom(self.results[request.command_seq])
            elif self.pending and self.pending.command_seq == request.command_seq:
                cache.status = pb.RESULT_CACHE_STATUS_IN_PROGRESS
                cache.pending.CopyFrom(self.pending)
            elif request.command_seq in self.fingerprints:
                cache.status = pb.RESULT_CACHE_STATUS_EXPIRED
            else:
                cache.status = pb.RESULT_CACHE_STATUS_NOT_SEEN
            response.cache.CopyFrom(cache)
        return response

    def close(self):
        for environment in self.environments:
            environment.close()
        self.state = pb.SHARD_STATE_CLOSED


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--ready-file", required=True, type=Path)
    args = parser.parse_args()
    if os.name == "posix":
        import ctypes
        parent = os.getppid()
        if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
            raise RuntimeError("Cannot install parent-death signal")
        if os.getppid() != parent:
            return 1
    config = json.loads(args.config.read_text())
    service = TrainingEnvironment(config)
    server = grpc.server(ThreadPoolExecutor(max_workers=8), options=[("grpc.max_receive_message_length", 1048576), ("grpc.max_send_message_length", 1048576)])
    rpc.add_SimulationDataPlaneServicer_to_server(service, server)
    port = server.add_insecure_port(f"127.0.0.1:{int(config.get('port', 0))}")
    if not port:
        raise RuntimeError("Could not bind a loopback training port")
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    server.start()
    ready = {"endpoint": f"127.0.0.1:{port}", "pid": os.getpid(), "num_envs": service.n, "horizon": service.horizon,
             "task_id": "InvertedPendulum-v5", "shard": {name: getattr(service.scope, name) for name in
                  ("project_id", "session_id", "shard_id", "worker_epoch")}}
    args.ready_file.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.ready_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(ready))
    temporary.replace(args.ready_file)
    print(json.dumps({"type": "ready", **ready}), flush=True)
    try:
        while not stopped.wait(.2) and milliseconds() < service.deadline:
            pass
    finally:
        server.stop(5).wait(timeout=6)
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
