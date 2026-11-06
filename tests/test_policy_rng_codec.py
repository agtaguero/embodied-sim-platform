"""CPU-only native framework doubles prove exact RNG transport, not inference."""
from contextlib import nullcontext
import base64
import copy
import json
import random
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.vla.rng_state import export_state, restore_state, validate_state


class FakeTensor:
    def __init__(self, values):
        self.values = np.asarray(values, dtype=np.uint8).copy()

    def detach(self): return self
    def cpu(self): return self
    def numpy(self): return self.values.copy()


class FakeGenerator:
    def __init__(self, seed=1, device="cpu"):
        self.seed, self.device = seed, device

    def get_state(self):
        return FakeTensor(np.frombuffer(bytes([77]) + self.seed.to_bytes(8, "little"), dtype=np.uint8))

    def set_state(self, state):
        values = state.numpy()
        if values.shape != (9,) or values[0] != 77:
            raise ValueError("Malformed generator internals")
        self.seed = int.from_bytes(values[1:].tobytes(), "little")

    def sample(self):
        self.seed = (6364136223846793005 * self.seed + 1) % 2**64
        return self.seed


class FakeTorch:
    uint8 = np.uint8
    Generator = FakeGenerator

    def __init__(self, seed=1, devices=2):
        self.cpu_generator = FakeGenerator(seed)
        self.cuda_generators = [FakeGenerator(seed + index + 1) for index in range(devices)]
        self.cuda = SimpleNamespace(device_count=lambda: len(self.cuda_generators),
            get_rng_state_all=lambda: [generator.get_state() for generator in self.cuda_generators],
            set_rng_state_all=self.set_cuda)

    @staticmethod
    def tensor(values, dtype, device):
        assert device == "cpu"
        return FakeTensor(values)
    def get_rng_state(self): return self.cpu_generator.get_state()
    def set_rng_state(self, state): self.cpu_generator.set_state(state)
    def set_cuda(self, states):
        for generator, state in zip(self.cuda_generators, states): generator.set_state(state)
    def sample(self): return [self.cpu_generator.sample(), *[generator.sample() for generator in self.cuda_generators]]


class FakeJaxRandom:
    @staticmethod
    def key_data(key): return key.copy()
    @staticmethod
    def key_impl(key): return "threefry2x32"
    @staticmethod
    def wrap_key_data(values, impl):
        assert impl == "threefry2x32"
        return values.copy()


def native_model(algorithm, seed=1):
    if algorithm == "pi05-libero":
        return SimpleNamespace(_jax=SimpleNamespace(random=FakeJaxRandom(), default_device=lambda _: nullcontext()),
                               _device="mock-device", _policy=SimpleNamespace(_rng=np.array([seed, seed + 1], np.uint32)))
    return SimpleNamespace(_torch=FakeTorch(seed))


def draw(native, algorithm):
    if algorithm == "pi05-libero":
        data = native._policy._rng.astype(np.uint64)
        native._policy._rng = ((data * 1664525 + 1013904223) % 2**32).astype(np.uint32)
        model = native._policy._rng.tolist()
    else:
        model = native._torch.sample()
    return [random.random(), random.gauss(0, 1), np.random.random(), np.random.normal(), model]


@pytest.fixture(autouse=True)
def preserve_global_rngs():
    py, numpy = random.getstate(), np.random.get_state()
    try:
        random.seed(1234)
        np.random.seed(5678)
        yield
    finally:
        random.setstate(py)
        np.random.set_state(numpy)


@pytest.mark.parametrize("algorithm", ["pi05-libero", "groot17-libero10", "oft-libero10"])
def test_typed_rng_roundtrip_into_fresh_model_continues_every_random_stream(algorithm):
    native = native_model(algorithm, 23)
    draw(native, algorithm)
    saved = json.loads(json.dumps(export_state(native, algorithm)))
    validate_state(saved, algorithm)
    expected = [draw(native, algorithm) for _ in range(5)]
    fresh = native_model(algorithm, 999)
    random.seed(999)
    np.random.seed(999)
    restore_state(fresh, algorithm, saved)
    assert [draw(fresh, algorithm) for _ in range(5)] == expected
    # Restoring never normalizes or mutates the supplied checkpoint object.
    assert saved == json.loads(json.dumps(saved))


@pytest.mark.parametrize("change", ["python_version", "python_words", "python_position", "python_gaussian",
                                    "numpy_algorithm", "numpy_words", "numpy_position", "numpy_flag", "extra"])
def test_malformed_common_state_is_rejected_before_any_live_rng_mutation(change):
    algorithm = "pi05-libero"
    native = native_model(algorithm)
    state = export_state(native, algorithm)
    before = copy.deepcopy(state)
    if change == "python_version": state["python"]["version"] = True
    elif change == "python_words": state["python"]["words"][0] = 2**32
    elif change == "python_position": state["python"]["position"] = 625
    elif change == "python_gaussian": state["python"]["gaussian"] = float("nan")
    elif change == "numpy_algorithm": state["numpy"]["algorithm"] = "PCG64"
    elif change == "numpy_words": state["numpy"]["words"].pop()
    elif change == "numpy_position": state["numpy"]["position"] = -1
    elif change == "numpy_flag": state["numpy"]["has_gaussian"] = 2
    else: state["pickle"] = "forbidden"
    with pytest.raises(ValueError): restore_state(native, algorithm, state)
    assert export_state(native, algorithm) == before


@pytest.mark.parametrize("change", ["implementation", "shape", "word_type", "unknown_field"])
def test_invalid_jax_state_cannot_mutate_global_or_native_rng(change):
    native = native_model("pi05-libero")
    state = export_state(native, "pi05-libero")
    before = copy.deepcopy(state)
    if change == "implementation": state["jax"]["implementation"] = "other"
    elif change == "shape": state["jax"]["shape"] = [1, 2]
    elif change == "word_type": state["jax"]["words"][0] = False
    else: state["jax"]["pickle"] = "forbidden"
    with pytest.raises(ValueError): restore_state(native, "pi05-libero", state)
    assert export_state(native, "pi05-libero") == before


@pytest.mark.parametrize("change", ["device_count", "byte_count", "base64", "internals", "oversize", "unknown_field"])
def test_invalid_torch_state_is_validated_on_detached_generators_before_live_mutations(change):
    native = native_model("groot17-libero10")
    state = export_state(native, "groot17-libero10")
    before = copy.deepcopy(state)
    if change == "device_count": state["torch"]["cuda_device_count"] = 1
    elif change == "byte_count": state["torch"]["cpu"]["bytes"] = 8
    elif change == "base64": state["torch"]["cpu"]["base64"] = "!" * 12
    elif change == "internals":
        state["torch"]["cuda"][-1]["base64"] = base64.b64encode(bytes(9)).decode()
    elif change == "oversize":
        state["torch"]["cpu"] = {"bytes": 65537, "base64": base64.b64encode(bytes(65537)).decode()}
    else: state["torch"]["unknown"] = []
    with pytest.raises(ValueError): restore_state(native, "groot17-libero10", state)
    assert export_state(native, "groot17-libero10") == before


def test_static_validation_needs_no_native_runtime_and_rejects_unknown_algorithm():
    state = export_state(native_model("oft-libero10"), "oft-libero10")
    validate_state(state, "oft-libero10")
    with pytest.raises(ValueError): validate_state(state, "pi05-libero")
    with pytest.raises(ValueError): validate_state(state, "unknown")
