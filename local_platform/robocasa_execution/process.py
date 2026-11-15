"""Bounded native policy process; no simulator or ML imports in the supervisor.

Uses the established request/ownership protocol, with the independently frozen
RoboCasa IO and RNG schemas. It does not grant model qualification.
"""
import contextlib
import json
import math
import os
from pathlib import Path
import select
import signal
import subprocess
import time

from . import io, native_input
from .policy import (PROTOCOL, HORIZON, EXECUTION_HORIZON, MAX_PACKET, _json, _digest,
                     _chunk, _validate_state, encode_observation)
from local_platform.native.policy_protocol import (PolicyError, PolicyTimeout, PolicyRemoteError,
    is_sha256 as _sha, validate_rng as _validate_rng)
from local_platform.native.processes import process_identity


class JsonPolicyProcess:
    """Single request at a time; timeout/protocol error closes the whole child group."""

    def __init__(self, command, identity_sha256, *, timeout=120, startup_timeout=300, stderr_path=None,
                 allow_synthetic=False, pass_fds=(), process_started=None, process_starting=None, bind_parent=False):
        if (not isinstance(command, (list, tuple)) or not command or
                any(not isinstance(x, str) or not x for x in command) or not _sha(identity_sha256)):
            raise ValueError("Explicit command argv and model identity SHA256 are required")
        if any(not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0 for x in (timeout, startup_timeout)):
            raise ValueError("Finite positive request timeouts are required")
        self.identity_sha256, self.timeout = identity_sha256, timeout
        self.allow_synthetic = allow_synthetic
        self._sequence, self._buffer, self._closed = 0, bytearray(), False
        self._stderr = None
        self.last_forward = None
        self.last_error = None
        self._last_rng = None
        self.forward_count = 0
        if (not isinstance(pass_fds, (list, tuple)) or
                any(type(fd) is not int or fd < 3 for fd in pass_fds)):
            raise ValueError("Inherited execution leases must be explicit file descriptors")
        self._stderr = open(stderr_path, "ab", buffering=0) if stderr_path else None
        gate_read = gate_write = None
        try:
            argv = list(command)
            inherited = tuple(dict.fromkeys(pass_fds))
            if bind_parent:
                gate_read, gate_write = os.pipe()
                argv += ["--parent-pid", str(os.getpid()), "--startup-gate-fd", str(gate_read)]
                inherited += (gate_read,)
                if process_starting:
                    gate_stat = os.fstat(gate_read)
                    process_starting({"device": gate_stat.st_dev, "inode": gate_stat.st_ino})
            self.process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                            stderr=self._stderr, start_new_session=True, bufsize=0,
                                            close_fds=True, pass_fds=inherited,
                                            cwd=Path(__file__).resolve().parents[2],
                                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
            self.process_identity = process_identity(self.process.pid)
            if process_started:
                process_started(self.process_identity)
            if gate_read is not None:
                os.close(gate_read)
                gate_read = None
                os.write(gate_write, b"1")
                os.close(gate_write)
                gate_write = None
            os.set_blocking(self.process.stdin.fileno(), False)
            os.set_blocking(self.process.stdout.fileno(), False)
            self.metadata = self._request("hello", {}, timeout=startup_timeout)
            if (self.metadata.get("profile") != io.PROFILE or self.metadata.get("prediction_horizon") != HORIZON
                    or self.metadata.get("action_width") != 12
                    or self.metadata.get("action_dtype") != "float64"
                    or self.metadata.get("execution_horizon") != EXECUTION_HORIZON):
                raise PolicyError("Worker declared incompatible RoboCasa mobile model dimensions")
            if self.metadata.get("synthetic_worker") and not allow_synthetic:
                raise PolicyError("Synthetic worker is only allowed in explicit transport tests")
        except BaseException:
            self.close()
            raise
        finally:
            for fd in (gate_read, gate_write):
                if fd is not None:
                    os.close(fd)

    def _exchange(self, packet, timeout):
        deadline, sent = time.monotonic() + timeout, 0
        while sent < len(packet):
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([], [self.process.stdin], [], remaining)[1]:
                raise PolicyTimeout("Policy request write timed out; action outcome is unknown")
            sent += os.write(self.process.stdin.fileno(), packet[sent:])
        while b"\n" not in self._buffer:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.process.stdout], [], [], remaining)[0]:
                raise PolicyTimeout("Policy response timed out; no request will be replayed")
            data = os.read(self.process.stdout.fileno(), 65536)
            if not data:
                raise PolicyError(f"Policy worker exited without a response (exit={self.process.poll()})")
            self._buffer.extend(data)
            if len(self._buffer) > MAX_PACKET:
                raise PolicyError("Policy response exceeds packet budget")
        line, _, rest = self._buffer.partition(b"\n")
        self._buffer = bytearray(rest)
        return json.loads(line, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(f"Nonfinite JSON {x}")))

    def _request(self, operation, payload, *, timeout=None):
        if self._closed:
            raise PolicyError("Policy process is closed")
        request = {"protocol": PROTOCOL, "request_id": self._sequence + 1, "identity_sha256": self.identity_sha256,
                   "op": operation, "payload": payload}
        packet = _json(request) + b"\n"
        if len(packet) > MAX_PACKET:
            raise ValueError("Policy request exceeds packet budget")
        self._sequence += 1
        try:
            response = self._exchange(packet, self.timeout if timeout is None else timeout)
            if (not isinstance(response, dict) or response.get("protocol") != PROTOCOL
                    or type(response.get("request_id")) is not int or response["request_id"] != self._sequence
                    or response.get("identity_sha256") != self.identity_sha256):
                raise PolicyError("Policy response request/model identity mismatch")
            if response.get("ok") is not True:
                if (response.get("ok") is not False or not isinstance(response.get("error"), str)
                        or not 1 <= len(response["error"]) <= 4096):
                    raise PolicyError("Malformed worker error response")
                state = response.get("policy_state")
                if operation != "hello":
                    _validate_state(state, self.identity_sha256)
                    maximum = self.forward_count + (operation in {"predict", "predict_native"})
                    if not self.forward_count <= state["forward_count"] <= maximum:
                        raise PolicyError("Remote error returned an impossible inference count")
                    if (state["forward_count"] == self.forward_count and self._last_rng is not None
                            and state["rng"] != self._last_rng):
                        raise PolicyError("Remote error changed RNG without an inference call")
                    self.forward_count, self._last_rng = state["forward_count"], state["rng"]
                self.last_error = {"operation": operation, "error": response["error"], "policy_state": state}
                raise PolicyRemoteError(f"Policy worker rejected {operation}: {response['error']}", policy_state=state)
            if not isinstance(response.get("result"), dict):
                raise PolicyError("Policy response result must be an object")
            return response["result"]
        except BaseException as error:
            if isinstance(error, PolicyRemoteError):
                if operation == "hello":
                    self.close()
                raise
            self.close()
            if isinstance(error, (PolicyError, KeyboardInterrupt, SystemExit)):
                raise
            raise PolicyError(f"Invalid policy response: {error}") from error

    def prepare_case(self, **metadata):
        return self._request("prepare_case", metadata)

    def reset(self, seed=None):
        if seed is not None:
            raise ValueError("Official Pi05 episode reset does not reseed its policy RNG")
        result = self._request("reset", {})
        try:
            _validate_rng(result["rng"])
        except (ValueError, KeyError) as error:
            self.close()
            raise PolicyError(f"Invalid reset RNG evidence: {error}") from error
        if result.get("reseeded") is not False or (self._last_rng is not None and result.get("rng") != self._last_rng):
            self.close()
            raise PolicyError("Episode reset changed the official policy RNG")
        self._last_rng = result["rng"]
        return result

    def predict_chunk(self, observation, instruction=None):
        if instruction is not None:
            observation = {**observation, "instruction": instruction}
        return self._predict("predict", encode_observation(observation))

    def predict_native(self, inputs):
        return self._predict("predict_native", native_input.encode(inputs))

    def _predict(self, operation, encoded):
        response = self._request(operation, encoded)
        try:
            actions = _chunk(response["actions"])
            evidence = response["forward"]
            if evidence.get("real_model_forward") is not True and not self.allow_synthetic:
                raise ValueError("A real checkpoint forward is required")
            if (type(evidence.get("index")) is not int or evidence["index"] != self.forward_count + 1
                    or evidence.get("observation_sha256") != encoded["observation_sha256"]
                    or evidence.get("actions_sha256") != _digest(actions.astype("<f8").tobytes())
                    or evidence.get("identity_sha256") != self.identity_sha256):
                raise ValueError("Forward evidence does not match request/actions/model")
            for key in ("rng_before", "rng_after"):
                _validate_rng(evidence[key])
            if self._last_rng is not None and evidence["rng_before"] != self._last_rng:
                raise ValueError("Forward RNG is discontinuous with acknowledged state")
            self.forward_count, self.last_forward = evidence["index"], evidence
            self._last_rng = evidence["rng_after"]
            return actions
        except Exception as error:
            self.close()
            raise PolicyError(f"Invalid native policy forward: {error}") from error

    def export_state(self):
        state = self._request("export_state", {})
        try:
            _validate_state(state, self.identity_sha256)
            if state["forward_count"] != self.forward_count:
                raise ValueError("Worker RNG state count differs from acknowledged forwards")
            if self._last_rng is not None and state["rng"] != self._last_rng:
                raise ValueError("Worker RNG changed outside an acknowledged inference")
        except Exception as error:
            self.close()
            raise PolicyError(f"Invalid worker RNG state: {error}") from error
        self._last_rng = state["rng"]
        return state

    def restore_state(self, state):
        _validate_state(state, self.identity_sha256)
        if self.forward_count:
            raise PolicyError("State restore is only allowed before this process performs any forward")
        result = self._request("restore_state", state)
        if result != state:
            self.close()
            raise PolicyError("Worker did not restore the exact frozen RNG state")
        self.forward_count = state["forward_count"]
        self._last_rng = state["rng"]
        return result

    def close(self):
        self._closed = True
        process = getattr(self, "process", None)
        if process:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    with contextlib.suppress(ProcessLookupError):
                        os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=2)
            for stream in (process.stdin, process.stdout):
                if stream:
                    stream.close()
        if self._stderr:
            self._stderr.close()
            self._stderr = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()
