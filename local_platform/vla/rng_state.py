"""Typed RNG state for supported benchmark policies; never loads pickle."""
from __future__ import annotations

import base64
import binascii
import json
import math
import random

import numpy as np


SCHEMA = "native-policy-rng.v1"
ALGORITHMS = {"pi05-libero", "groot17-libero10", "oft-libero10"}
MAX_STATE_BYTES = 256 * 1024
MAX_TORCH_BYTES = 64 * 1024


def _object(value, keys, name):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError(f"Invalid {name} RNG fields")
    return value


def _int(value, low, high, name):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Invalid {name} RNG integer")
    return value


def _float(value, name, nullable=False):
    if nullable and value is None:
        return None
    if type(value) not in (float, int):
        raise ValueError(f"Invalid {name} RNG float")
    try:
        value = float(value)
    except (ValueError, OverflowError) as exc:
        raise ValueError(f"Invalid {name} RNG float") from exc
    if not math.isfinite(value):
        raise ValueError(f"Invalid {name} RNG float")
    return value


def _words(values, count, name):
    if type(values) is not list or len(values) != count:
        raise ValueError(f"Invalid {name} RNG word count")
    return [_int(value, 0, 2**32 - 1, name) for value in values]


def _common_states(state):
    py = _object(state["python"], {"version", "words", "position", "gaussian"}, "Python")
    if type(py["version"]) is not int or py["version"] != 3:
        raise ValueError("Unsupported Python RNG version")
    python_state = (3, tuple(_words(py["words"], 624, "Python")) +
                    (_int(py["position"], 0, 624, "Python"),),
                    _float(py["gaussian"], "Python", nullable=True))
    numpy = _object(state["numpy"], {"algorithm", "words", "position", "has_gaussian", "gaussian"}, "NumPy")
    if numpy["algorithm"] != "MT19937":
        raise ValueError("Unsupported NumPy RNG algorithm")
    numpy_state = ("MT19937", np.asarray(_words(numpy["words"], 624, "NumPy"), dtype=np.uint32),
                   _int(numpy["position"], 0, 624, "NumPy"),
                   _int(numpy["has_gaussian"], 0, 1, "NumPy"), _float(numpy["gaussian"], "NumPy"))
    # Probe detached generators before touching the live global generators.
    random.Random().setstate(python_state)
    np.random.RandomState().set_state(numpy_state)
    return python_state, numpy_state


def _torch_module(native):
    module = getattr(native, "_torch", None)
    if module is None:
        import torch as module
    return module


def _torch_bytes(tensor):
    array = tensor.detach().cpu().numpy()
    if array.dtype != np.uint8 or array.ndim != 1 or not 0 < array.size <= MAX_TORCH_BYTES:
        raise ValueError("Invalid native Torch RNG byte state")
    return array.tobytes()


def _pack_bytes(data):
    return {"bytes": len(data), "base64": base64.b64encode(data).decode("ascii")}


def _unpack_bytes(value, expected_length):
    value = _object(value, {"bytes", "base64"}, "Torch")
    length = _int(value["bytes"], 1, MAX_TORCH_BYTES, "Torch byte count")
    encoded = value["base64"]
    if (length != expected_length or type(encoded) is not str
            or len(encoded) != 4 * ((length + 2) // 3)):
        raise ValueError("Torch RNG byte length differs from the loaded runtime")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ValueError("Invalid Torch RNG base64") from exc
    if len(data) != length or base64.b64encode(data).decode("ascii") != encoded:
        raise ValueError("Noncanonical Torch RNG base64")
    return data


def _bounded(state):
    try:
        data = json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError("RNG state must contain finite JSON values") from exc
    if len(data) > MAX_STATE_BYTES:
        raise ValueError("RNG state exceeds its bounded JSON budget")


def validate_state(state, algorithm):
    """Validate typed JSON without importing a model or framework runtime."""
    if algorithm not in ALGORITHMS:
        raise ValueError("Unsupported policy RNG algorithm")
    framework = "jax" if algorithm == "pi05-libero" else "torch"
    _object(state, {"schema", "algorithm", "python", "numpy", framework}, "policy")
    if state["schema"] != SCHEMA or state["algorithm"] != algorithm:
        raise ValueError("Policy RNG schema or algorithm differs")
    _bounded(state)
    _common_states(state)
    if framework == "jax":
        saved = _object(state["jax"], {"implementation", "shape", "words"}, "JAX")
        shape = saved["shape"]
        if (type(saved["implementation"]) is not str or not 1 <= len(saved["implementation"]) <= 64
                or type(shape) is not list or not 1 <= len(shape) <= 4
                or any(type(dimension) is not int or not 1 <= dimension <= 16 for dimension in shape)
                or math.prod(shape) > 16):
            raise ValueError("Invalid JAX RNG implementation or key shape")
        _words(saved["words"], math.prod(shape), "JAX")
    else:
        saved = _object(state["torch"], {"cpu", "cuda_device_count", "cuda"}, "Torch")
        count = _int(saved["cuda_device_count"], 0, 16, "Torch CUDA device count")
        if type(saved["cuda"]) is not list or len(saved["cuda"]) != count:
            raise ValueError("Invalid Torch RNG CUDA state count")
        for item in [saved["cpu"], *saved["cuda"]]:
            _object(item, {"bytes", "base64"}, "Torch")
            _unpack_bytes(item, item["bytes"])


def export_state(native, algorithm):
    """Return detached JSON values for Python, NumPy and the model framework."""
    if algorithm not in ALGORITHMS:
        raise ValueError("Unsupported policy RNG algorithm")
    py, numpy = random.getstate(), np.random.get_state()
    state = {"schema": SCHEMA, "algorithm": algorithm,
        "python": {"version": py[0], "words": list(py[1][:-1]), "position": py[1][-1], "gaussian": py[2]},
        "numpy": {"algorithm": numpy[0], "words": numpy[1].tolist(), "position": numpy[2],
                  "has_gaussian": numpy[3], "gaussian": float(numpy[4])}}
    _common_states(state)
    if algorithm == "pi05-libero":
        rng = native._jax.random
        key = native._policy._rng
        data = np.asarray(rng.key_data(key))
        if data.dtype != np.uint32 or not 1 <= data.ndim <= 4 or not 0 < data.size <= 16:
            raise ValueError("Unsupported native JAX RNG key shape")
        state["jax"] = {"implementation": str(rng.key_impl(key)), "shape": list(data.shape),
                        "words": data.reshape(-1).tolist()}
    else:
        torch = _torch_module(native)
        cuda = torch.cuda.get_rng_state_all()
        count = torch.cuda.device_count()
        if len(cuda) != count or not 0 <= count <= 16:
            raise ValueError("Torch CUDA RNG device count differs")
        state["torch"] = {"cpu": _pack_bytes(_torch_bytes(torch.get_rng_state())),
                          "cuda_device_count": count, "cuda": [_pack_bytes(_torch_bytes(item)) for item in cuda]}
    validate_state(state, algorithm)
    return state


def restore_state(native, algorithm, state):
    """Validate every component first, then restore the loaded policy's RNGs."""
    validate_state(state, algorithm)
    framework = "jax" if algorithm == "pi05-libero" else "torch"
    python_state, numpy_state = _common_states(state)
    if framework == "jax":
        saved = _object(state["jax"], {"implementation", "shape", "words"}, "JAX")
        rng = native._jax.random
        current_data = np.asarray(rng.key_data(native._policy._rng))
        implementation = rng.key_impl(native._policy._rng)
        shape = saved["shape"]
        if (type(saved["implementation"]) is not str or saved["implementation"] != str(implementation)
                or type(shape) is not list or not 1 <= len(shape) <= 4
                or any(type(dimension) is not int or not 1 <= dimension <= 16 for dimension in shape)
                or math.prod(shape) > 16 or tuple(shape) != current_data.shape
                or current_data.dtype != np.uint32):
            raise ValueError("JAX RNG implementation or key shape differs from the loaded policy")
        words = _words(saved["words"], math.prod(shape), "JAX")
        with native._jax.default_device(native._device):
            restored_key = rng.wrap_key_data(np.asarray(words, dtype=np.uint32).reshape(shape), impl=implementation)
        # The key is assigned only after both framework and global states validate.
        native._policy._rng = restored_key
    else:
        torch = _torch_module(native)
        saved = _object(state["torch"], {"cpu", "cuda_device_count", "cuda"}, "Torch")
        count = _int(saved["cuda_device_count"], 0, 16, "Torch CUDA device count")
        if count != torch.cuda.device_count() or type(saved["cuda"]) is not list or len(saved["cuda"]) != count:
            raise ValueError("Torch RNG CUDA device count differs from the loaded runtime")
        current_cuda = torch.cuda.get_rng_state_all()
        if len(current_cuda) != count:
            raise ValueError("Native Torch CUDA RNG state count differs")
        cpu_bytes = _unpack_bytes(saved["cpu"], len(_torch_bytes(torch.get_rng_state())))
        cuda_bytes = [_unpack_bytes(item, len(_torch_bytes(current)))
                      for item, current in zip(saved["cuda"], current_cuda)]
        cpu = torch.tensor(np.frombuffer(cpu_bytes, dtype=np.uint8).copy(), dtype=torch.uint8, device="cpu")
        cuda = [torch.tensor(np.frombuffer(data, dtype=np.uint8).copy(), dtype=torch.uint8, device="cpu")
                for data in cuda_bytes]
        # Let the framework reject malformed generator internals on temporary
        # generators, before any live CPU/CUDA state is changed.
        torch.Generator(device="cpu").set_state(cpu)
        for index, item in enumerate(cuda):
            torch.Generator(device=f"cuda:{index}").set_state(item)
        torch.set_rng_state(cpu)
        torch.cuda.set_rng_state_all(cuda)
    random.setstate(python_state)
    np.random.set_state(numpy_state)
