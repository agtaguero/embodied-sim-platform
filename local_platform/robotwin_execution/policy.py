"""Isolated, bounded RoboTwin Pi05 inference. Transport tests are not model acceptance.

The worker uses the frozen OpenPI JAX implementation. Its RNG starts at key(0),
advances once per infer, and is not reseeded by the upstream episode reset.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import dataclasses
import hashlib
import importlib.metadata
import io as binary_io
import json
import math
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import time

import numpy as np
from PIL import Image

from . import io

PROTOCOL = "robotwin-policy-json.v2"
MAX_PACKET = 24 * 1024**2
MAX_PIXELS_BYTES = 16 * 1024**2
HORIZON = 50
SOURCE_REVISION = "215abfb217dbac7d5f1273282331b9b1866c0479"
POLICY_SHA256 = "a2ac5236e23b11d0f5a840d4a8fef148d89dba921d5452ec5dfcd5a6ffa46f20"
ARCHIVE_SHA256 = "957b07d4319746c70ed5173c2b0ae11b96872410d139931de603d9b4c974ee1c"
CHECKPOINT_PREFIX = "RoboTwin-lerobot_v30-aloha_agilex-joint-0/29999"
RUNTIME_PACKAGES = ("jax", "jaxlib", "flax", "orbax-checkpoint", "numpy", "torch", "transformers",
                    "ml-dtypes", "tensorstore", "sentencepiece", "pillow", "einops")


class PolicyError(RuntimeError):
    """Inference cannot safely continue; no request is automatically replayed."""


class PolicyTimeout(PolicyError):
    pass


class PolicyRemoteError(PolicyError):
    """An identified worker explicitly rejected a request, with its RNG state."""

    def __init__(self, message, *, policy_state=None):
        super().__init__(message)
        self.policy_state = policy_state


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def binding_identity(binding):
    return _digest(_json(binding))


def _sha(value):
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def _file_sha(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for data in iter(lambda: stream.read(8 * 1024**2), b""):
            h.update(data)
    return h.hexdigest()


def _image(value):
    if (not isinstance(value, np.ndarray) or value.dtype != np.uint8 or value.ndim != 3
            or value.shape[2] != 3 or not all(1 <= n <= 2048 for n in value.shape[:2])):
        raise ValueError("Policy cameras require bounded uint8 HWC RGB")
    return np.ascontiguousarray(value)


def _observation_identity(value):
    return _digest(_json({"profile": value["profile"], "state_sha256": value["state_sha256"],
                          "instruction_sha256": value["instruction_sha256"],
                          "images": {k: {"shape": v["shape"], "sha256": v["sha256"]}
                                     for k, v in value["images"].items()}}))


def encode_observation(value):
    """Lossless PNG transport with hashes of original RGB pixels and float32 state."""
    if value.get("profile") != io.PROFILE or set(value["images"]) != set(io.CAMERAS.values()):
        raise ValueError("Exactly the registered three-camera bilateral profile is required")
    state = io.vector(value["state"], 14, "bilateral state").astype("<f4")
    instruction = value["instruction"]
    if not isinstance(instruction, str) or not instruction or len(instruction.encode()) > 16384:
        raise ValueError("A bounded native instruction is required")
    images = {k: _image(v) for k, v in value["images"].items()}
    if sum(x.nbytes for x in images.values()) > MAX_PIXELS_BYTES:
        raise ValueError("Three-camera raw payload exceeds budget")
    packed = {}
    for name, pixels in images.items():
        stream = binary_io.BytesIO()
        Image.fromarray(pixels).save(stream, format="PNG")
        packed[name] = {"shape": list(pixels.shape), "sha256": _digest(pixels.tobytes()),
                        "png_base64": base64.b64encode(stream.getvalue()).decode("ascii")}
    result = {"profile": io.PROFILE, "state": state.tolist(), "state_sha256": _digest(state.tobytes()),
              "instruction": instruction, "instruction_sha256": _digest(instruction.encode()), "images": packed}
    result["observation_sha256"] = _observation_identity(result)
    return result


def decode_observation(value):
    if value.get("profile") != io.PROFILE or set(value["images"]) != set(io.CAMERAS.values()):
        raise ValueError("Wrong bilateral camera profile")
    state = io.vector(value["state"], 14, "transport state").astype("<f4")
    instruction = value["instruction"]
    if not isinstance(instruction, str) or not instruction or len(instruction.encode()) > 16384:
        raise ValueError("Invalid transport instruction")
    if _digest(state.tobytes()) != value["state_sha256"] or _digest(instruction.encode()) != value["instruction_sha256"]:
        raise ValueError("Raw state/instruction SHA256 mismatch")
    images, total = {}, 0
    for name, item in value["images"].items():
        shape = item["shape"]
        if (not isinstance(shape, list) or len(shape) != 3 or any(type(n) is not int for n in shape)
                or shape[2] != 3 or not all(1 <= n <= 2048 for n in shape[:2])):
            raise ValueError("Invalid camera shape")
        total += math.prod(shape)
        if total > MAX_PIXELS_BYTES:
            raise ValueError("Decoded images exceed budget")
        if not isinstance(item["png_base64"], str) or len(item["png_base64"]) > MAX_PACKET:
            raise ValueError("Encoded image exceeds budget")
        data = base64.b64decode(item["png_base64"], validate=True)
        with Image.open(binary_io.BytesIO(data)) as image:
            if image.format != "PNG" or image.mode != "RGB" or image.size != (shape[1], shape[0]):
                raise ValueError("PNG metadata differs from original RGB shape")
            pixels = np.asarray(image).copy()
        if _digest(pixels.tobytes()) != item["sha256"]:
            raise ValueError("Original RGB SHA256 mismatch")
        images[name] = pixels
    if _observation_identity(value) != value["observation_sha256"]:
        raise ValueError("Observation SHA256 mismatch")
    return {"profile": io.PROFILE, "state": state, "instruction": instruction, "images": images}


def _pack_action_chunk(value):
    """JSON-safe float32 bits, including predictions that may never be consumed."""
    raw = np.asarray(value)
    if raw.dtype.kind not in "fiu" or raw.ndim != 2 or raw.size > 50 * 32:
        raise ValueError("Invalid bounded numeric action chunk")
    with np.errstate(over="ignore", invalid="ignore"):
        raw = np.ascontiguousarray(raw, dtype="<f4")
    return {"encoding": "float32-le-base64", "shape": list(raw.shape),
            "data": base64.b64encode(raw.tobytes()).decode("ascii")}


def _unpack_action_chunk(value, shape):
    if not isinstance(value, dict):
        return value  # Historical finite JSON lists remain readable.
    size = math.prod(shape) * 4
    if (set(value) != {"encoding", "shape", "data"}
            or value["encoding"] != "float32-le-base64"
            or value["shape"] != list(shape)
            or any(type(n) is not int for n in value["shape"])
            or not isinstance(value["data"], str) or len(value["data"]) != 4 * ((size + 2) // 3)):
        raise ValueError("Invalid frozen action chunk encoding or shape")
    raw = base64.b64decode(value["data"], validate=True)
    if len(raw) != size:
        raise ValueError("Invalid frozen action chunk byte count")
    return np.frombuffer(raw, dtype="<f4").reshape(shape).copy()


def _chunk(value):
    result = io.action_chunk(_unpack_action_chunk(value, (HORIZON, 14)), max_actions=HORIZON)
    if result.shape != (HORIZON, 14):
        raise ValueError("Pi05 requires the complete native 50x14 action chunk")
    return result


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
        self._stderr = open(stderr_path, "ab", buffering=0) if stderr_path else None
        self.last_forward = None
        self.last_error = None
        self._last_rng = None
        self.forward_count = 0
        if (not isinstance(pass_fds, (list, tuple)) or
                any(type(fd) is not int or fd < 3 for fd in pass_fds)):
            raise ValueError("Inherited execution leases must be explicit file descriptors")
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
                    or self.metadata.get("action_width") != 14):
                raise PolicyError("Worker declared incompatible bilateral model dimensions")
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
                    maximum = self.forward_count + (operation == "predict")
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
        encoded = encode_observation(observation)
        response = self._request("predict", encoded)
        try:
            actions = _chunk(response["actions"])
            evidence = response["forward"]
            if evidence.get("real_model_forward") is not True and not self.allow_synthetic:
                raise ValueError("A real checkpoint forward is required")
            if (type(evidence.get("index")) is not int or evidence["index"] != self.forward_count + 1
                    or evidence.get("observation_sha256") != encoded["observation_sha256"]
                    or evidence.get("actions_sha256") != _digest(actions.astype("<f4").tobytes())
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


def _validate_rng(value):
    if (not isinstance(value, dict) or value.get("implementation") != "threefry2x32"
            or not isinstance(value.get("key_data"), list) or len(value["key_data"]) != 2
            or any(type(x) is not int or not 0 <= x < 2**32 for x in value["key_data"])):
        raise ValueError("Unsupported serialized JAX RNG key")


def _validate_state(value, identity):
    if (not isinstance(value, dict) or value.get("schema") != "robotwin-pi05-rng.v1"
            or value.get("identity_sha256") != identity or value.get("policy_sha256") != POLICY_SHA256
            or type(value.get("forward_count")) is not int or value["forward_count"] < 0):
        raise ValueError("Unsupported or mismatched frozen policy RNG state")
    _validate_rng(value["rng"])


def process_identity(pid):
    """Linux identity stable across PID reuse; no command-line trust required."""
    raw = Path(f"/proc/{pid}/stat").read_text()
    fields = raw[raw.rfind(")") + 2:].split()
    return {"pid": pid, "pgrp": int(fields[2]), "session": int(fields[3]),
            "start_ticks": int(fields[19]),
            "boot_id": Path("/proc/sys/kernel/random/boot_id").read_text().strip()}


def bind_parent_lifetime(expected_parent):
    """Called before a child may import GPU libraries or open a model."""
    if sys.platform != "linux" or type(expected_parent) is not int or expected_parent <= 1:
        raise RuntimeError("A live Linux supervisor is required")
    import ctypes
    if (os.getppid() != expected_parent or
            ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0) != 0 or
            os.getppid() != expected_parent):
        raise RuntimeError("Model supervisor exited before lifetime binding")


def await_startup_gate(fd, expected_parent):
    bind_parent_lifetime(expected_parent)
    try:
        if not select.select([fd], [], [], 30)[0] or os.read(fd, 1) != b"1":
            raise RuntimeError("Model startup was not acknowledged by its supervisor")
        if os.getppid() != expected_parent:
            raise RuntimeError("Model supervisor exited before startup acknowledgement")
    finally:
        os.close(fd)


def _safe_file(root, relative):
    path = root / relative
    if Path(relative).is_absolute() or ".." in Path(relative).parts or not path.resolve().is_relative_to(root):
        raise ValueError("Manifest path escapes its frozen root")
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Required frozen file missing: {relative}")
    return path


def validate_pi05_binding(binding):
    """Validate exact files before importing a model; no norm/config guessing."""
    if binding.get("schema") != "robotwin-pi05-binding.v1":
        raise ValueError("An explicit frozen RoboTwin Pi05 binding is required")
    executable = Path(sys.executable)
    executable = executable.parent.resolve() / executable.name
    if (binding.get("python") != str(executable) or
            binding.get("python_executable_sha256") != _file_sha(executable.resolve())):
        raise ValueError("Actual model Python executable differs from frozen binding")
    source = Path(binding["source_root"])
    if not source.is_absolute() or source.resolve() != source:
        raise ValueError("Explicit canonical source root required")
    if binding["source_revision"] != SOURCE_REVISION:
        raise ValueError("Unsupported OpenPI source revision")
    if binding.get("bridge_sha256") != _file_sha(__file__):
        raise ValueError("Policy bridge code must be explicitly frozen in the model binding")
    if binding.get("io_sha256") != _file_sha(io.__file__):
        raise ValueError("Bilateral IO code must be explicitly frozen in the model binding")
    revision = subprocess.check_output(["git", "-C", str(source), "rev-parse", "HEAD"], text=True).strip()
    if revision != SOURCE_REVISION:
        raise ValueError("OpenPI source checkout revision mismatch")
    if subprocess.run(["git", "-C", str(source), "diff", "--quiet", "HEAD", "--",
                       "src/openpi", "packages/openpi-client/src"], check=False).returncode:
        raise ValueError("Frozen upstream OpenPI source has tracked modifications")
    files = binding["source_files_sha256"]
    required = {str(p.relative_to(source)) for directory in (source / "src/openpi", source / "packages/openpi-client/src")
                for p in directory.rglob("*.py")}
    tracked = set(subprocess.check_output(["git", "-C", str(source), "ls-tree", "-r", "--name-only", "HEAD", "--",
                                         "src/openpi", "packages/openpi-client/src"], text=True).splitlines())
    if not required.issubset(tracked):
        raise ValueError("Frozen OpenPI import roots contain untracked Python source")
    if not required or not required.issubset(files) or files.get("src/openpi/policies/policy.py") != POLICY_SHA256:
        raise ValueError("Binding must freeze all OpenPI/client Python files and audited RNG implementation")
    for relative, expected in files.items():
        if not _sha(expected) or _file_sha(_safe_file(source, relative)) != expected:
            raise ValueError(f"Frozen OpenPI source changed: {relative}")
    config = binding["config"]
    if (config.get("base") != "pi05_aloha" or config.get("adapt_to_pi") is not False
            or config.get("use_delta_joint_actions") is not True):
        raise ValueError("Explicit RoboTwin Aloha transform configuration required")
    asset_id = config.get("asset_id")
    if not isinstance(asset_id, str) or not asset_id or Path(asset_id).parts != (asset_id,) or asset_id in (".", ".."):
        raise ValueError("Exact checkpoint norm asset id is required")
    model_root, checkpoint = Path(binding["model_root"]), Path(binding["checkpoint_root"])
    if (not model_root.is_absolute() or model_root.resolve() != model_root
            or checkpoint != model_root / CHECKPOINT_PREFIX):
        raise ValueError("Checkpoint must explicitly select official RoboTwin step 29999")
    if (checkpoint / "model.safetensors").exists():
        raise ValueError("This binding requires the official Orbax checkpoint, not a PyTorch substitution")
    manifest_path = _safe_file(model_root, "installation.json")
    if _file_sha(manifest_path) != binding["checkpoint_manifest_sha256"]:
        raise ValueError("Checkpoint inventory SHA256 mismatch")
    manifest = json.loads(manifest_path.read_text())
    if manifest.get("archive_sha256") != ARCHIVE_SHA256 or manifest.get("archive_size") != 12443100901:
        raise ValueError("Manifest is not the official RoboTwin checkpoint archive")
    inventory = manifest["files"]
    seen = set()
    for item in inventory:
        relative = item["path"]
        if relative in seen:
            raise ValueError("Duplicate checkpoint inventory path")
        seen.add(relative)
        path = _safe_file(model_root, relative)
        if path.stat().st_size != item["size"] or _file_sha(path) != item["sha256"]:
            raise ValueError(f"Checkpoint file missing, partial or changed: {relative}")
    params = {str(p.relative_to(model_root)) for p in (checkpoint / "params").rglob("*") if p.is_file()}
    norm_relative = f"{CHECKPOINT_PREFIX}/assets/{asset_id}/norm_stats.json"
    if not params or not params.issubset(seen) or norm_relative not in seen:
        raise ValueError("Complete params and explicit norm asset must be present in frozen inventory")
    norm = _safe_file(model_root, norm_relative)
    if _file_sha(norm) != binding["norm_stats_sha256"]:
        raise ValueError("Exact checkpoint normalization SHA256 mismatch")
    tokenizer = Path(binding["tokenizer_path"])
    if not tokenizer.is_absolute() or _file_sha(tokenizer) != binding["tokenizer_sha256"]:
        raise ValueError("Frozen local tokenizer mismatch")
    return {"source": source, "checkpoint": checkpoint, "norm": norm, "tokenizer": tokenizer}


class Pi05Backend:
    def __init__(self, binding):
        versions = {name: importlib.metadata.version(name) for name in RUNTIME_PACKAGES}
        if (binding.get("runtime_packages") != versions
                or binding.get("python_version") != ".".join(map(str, sys.version_info[:3]))):
            raise ValueError("Actual model Python/dependency versions differ from frozen binding")
        verified = validate_pi05_binding(binding)
        self.identity_sha256 = binding_identity(binding)
        self.forward_count, self.case_metadata = 0, {}
        os.environ.update(XLA_PYTHON_CLIENT_PREALLOCATE="false", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1")
        sys.path[:0] = [str(verified["source"] / "src"), str(verified["source"] / "packages/openpi-client/src")]
        import jax
        import openpi
        from openpi.policies import policy_config
        from openpi.shared import download, normalize
        from openpi.training import config
        if not Path(openpi.__file__).resolve().is_relative_to(verified["source"]):
            raise ValueError("OpenPI imported outside frozen source root")
        self.jax, self.device = jax, jax.devices("gpu")[0]
        base = config.get_config(binding["config"]["base"])
        data = dataclasses.replace(base.data, adapt_to_pi=False, use_delta_joint_actions=True,
                                   assets=config.AssetsConfig(assets_dir=str(verified["checkpoint"] / "assets"),
                                                              asset_id=binding["config"]["asset_id"]))
        selected = dataclasses.replace(base, data=data)
        if not selected.model.pi05 or selected.model.action_horizon != HORIZON or selected.model.action_dim != 32:
            raise ValueError("Frozen Pi05 architecture is incompatible")
        stats = normalize.load(verified["norm"].parent)
        for key in ("state", "actions"):
            for field in ("mean", "std", "q01", "q99"):
                values = np.asarray(getattr(stats[key], field))
                if values.shape != (14,) or not np.isfinite(values).all():
                    raise ValueError("Checkpoint normalization must cover exactly 14 finite native dimensions")
        original = download.maybe_download

        def local_only(url, **_):
            if str(url) == "gs://big_vision/paligemma_tokenizer.model":
                return verified["tokenizer"]
            path = Path(url)
            if "://" in str(url) or not path.exists():
                raise ValueError(f"Unregistered model resource requested: {url}")
            return path

        download.maybe_download = local_only
        try:
            with jax.default_device(self.device):
                self.policy = policy_config.create_trained_policy(selected, verified["checkpoint"], norm_stats=stats)
        finally:
            download.maybe_download = original
        self.metadata = {"profile": io.PROFILE, "prediction_horizon": HORIZON, "action_width": 14,
                         "model_ready": False, "source_revision": SOURCE_REVISION,
                         "runtime_packages": versions, "python_version": binding["python_version"],
                         "config": binding["config"], "identity_sha256": self.identity_sha256,
                         "rng_semantics": "initial_key_0; infer_split_once; episode_reset_does_not_reseed",
                         "forward_counter_semantics": "policy.infer calls including calls that raised",
                         "state_restore": "frozen_rng_and_forward_count_only; no_inflight_chunk_replay"}
        if self.rng()["key_data"] != [0, 0]:
            raise ValueError("Unexpected initial official policy RNG")

    def rng(self):
        value = {"implementation": str(self.jax.random.key_impl(self.policy._rng)),
                 "key_data": np.asarray(self.jax.random.key_data(self.policy._rng)).tolist()}
        _validate_rng(value)
        return value

    def prepare_case(self, metadata):
        self.case_metadata = metadata
        return {"prepared": True, "rng": self.rng()}

    def reset(self):
        return {"reset": True, "rng": self.rng(), "reseeded": False}

    def predict(self, payload):
        obs, before = decode_observation(payload), self.rng()
        self.forward_count += 1
        with self.jax.default_device(self.device):
            actions = _chunk(self.policy.infer(io.model_input(obs))["actions"])
        evidence = {"index": self.forward_count, "identity_sha256": self.identity_sha256,
                    "observation_sha256": payload["observation_sha256"], "rng_before": before, "rng_after": self.rng(),
                    "actions_sha256": _digest(actions.astype("<f4").tobytes()), "real_model_forward": True}
        return {"actions": actions, "forward": evidence}

    def export_state(self):
        return {"schema": "robotwin-pi05-rng.v1", "identity_sha256": self.identity_sha256,
                "policy_sha256": POLICY_SHA256, "forward_count": self.forward_count, "rng": self.rng()}

    def restore_state(self, state):
        _validate_state(state, self.identity_sha256)
        if self.forward_count:
            raise ValueError("Only a fresh model process can restore acknowledged RNG state")
        with self.jax.default_device(self.device):
            self.policy._rng = self.jax.random.wrap_key_data(np.asarray(state["rng"]["key_data"], dtype=np.uint32),
                                                            impl="threefry2x32")
        self.forward_count = state["forward_count"]
        return self.export_state()


def serve(backend_factory):
    """Keep even native-library fd1 prints off the JSON protocol stream."""
    protocol_out = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    backend = None
    sequence = 0
    while True:
        line = sys.stdin.buffer.readline(MAX_PACKET + 1)
        if not line:
            return
        request = {}
        verified_request = False
        try:
            if len(line) > MAX_PACKET or not line.endswith(b"\n"):
                raise ValueError("Input packet budget exceeded")
            request = json.loads(line, parse_constant=lambda x: (_ for _ in ()).throw(ValueError(x)))
            if not isinstance(request, dict):
                request = {}
                raise ValueError("Request must be an object")
            if (request.get("protocol") != PROTOCOL or type(request.get("request_id")) is not int
                    or request["request_id"] != sequence + 1):
                raise ValueError("Invalid request protocol or sequence")
            sequence += 1
            if backend is None:
                if request["op"] != "hello":
                    raise ValueError("First request must be hello")
                backend = backend_factory()
            if request["identity_sha256"] != backend.identity_sha256:
                raise ValueError("Frozen model binding identity mismatch")
            op, payload = request["op"], request["payload"]
            if not isinstance(payload, dict):
                raise ValueError("Payload must be an object")
            verified_request = True
            if op == "hello":
                result = backend.metadata
            elif op == "prepare_case":
                result = backend.prepare_case(payload)
            elif op == "reset":
                if payload:
                    raise ValueError("Episode reset cannot reseed")
                result = backend.reset()
            elif op == "predict":
                result = backend.predict(payload)
                result = {**result, "actions": _pack_action_chunk(result["actions"])}
            elif op == "export_state":
                result = backend.export_state()
            elif op == "restore_state":
                result = backend.restore_state(payload)
            else:
                raise ValueError("Unsupported policy operation")
            response = {"protocol": PROTOCOL, "request_id": sequence,
                        "identity_sha256": backend.identity_sha256, "ok": True, "result": result}
            packet = _json(response) + b"\n"
            if len(packet) > MAX_PACKET:
                raise ValueError("Output packet budget exceeded")
            protocol_out.write(packet)
        except Exception as error:
            state = None
            if verified_request and backend is not None:
                with contextlib.suppress(Exception):
                    candidate_state = backend.export_state()
                    _validate_state(candidate_state, backend.identity_sha256)
                    state = candidate_state
            protocol_out.write(_json({"protocol": PROTOCOL, "request_id": request.get("request_id"),
                                      "identity_sha256": request.get("identity_sha256"), "ok": False,
                                      "error": f"{type(error).__name__}: {str(error)[:2000]}",
                                      "policy_state": state}) + b"\n")
            if state is None:
                return  # An unobservable RNG boundary cannot safely continue.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("worker", "validate-binding", "forward"))
    parser.add_argument("--binding", type=Path, required=True)
    parser.add_argument("--observation", type=Path, help="Lossless encoded observation JSON for real forward")
    parser.add_argument("--report", type=Path)
    parser.add_argument("--parent-pid", type=int)
    parser.add_argument("--startup-gate-fd", type=int)
    args = parser.parse_args()
    if args.parent_pid is not None or args.startup_gate_fd is not None:
        if args.mode == "worker":
            if args.parent_pid is None or args.startup_gate_fd is None:
                parser.error("worker lifetime binding requires both parent and gate")
            await_startup_gate(args.startup_gate_fd, args.parent_pid)
        elif args.parent_pid is not None and args.startup_gate_fd is None:
            bind_parent_lifetime(args.parent_pid)
        else:
            parser.error("only the model worker accepts a startup gate")
    binding = json.loads(args.binding.read_text())
    if args.mode == "worker":
        serve(lambda: Pi05Backend(binding))
    elif args.mode == "validate-binding":
        validate_pi05_binding(binding)
        print(json.dumps({"identity_sha256": binding_identity(binding), "files_verified": True, "model_ready": False}))
    else:
        if args.observation is None or args.report is None or args.report.exists():
            parser.error("forward requires --observation and a new --report path")
        payload = json.loads(args.observation.read_text())
        decode_observation(payload)
        with contextlib.redirect_stdout(sys.stderr):
            backend = Pi05Backend(binding)
            result = backend.predict(payload)
        actions = _chunk(result["actions"])
        if not np.isfinite(actions).all():
            raise ValueError("Model qualification requires an entirely finite action chunk")
        args.report.write_text(json.dumps({"schema": "robotwin-pi05-forward.v1", "identity_sha256": binding_identity(binding),
                                           "metadata": backend.metadata, "forward": result["forward"],
                                           "actions": actions.tolist(), "shape": [50, 14], "finite": True,
                                           "model_ready": False, "native_control_verified": False}, indent=2) + "\n")


if __name__ == "__main__":
    main()
