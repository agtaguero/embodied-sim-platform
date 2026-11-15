"""RoboCasa policy contract/failure tests. Synthetic objects are not model acceptance."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from local_platform.robocasa_execution import io, policy


@pytest.fixture
def observation():
    # Asymmetric pixels expose accidental flips or left/right camera swaps.
    image = np.indices((256, 256)).sum(axis=0).astype(np.uint8)
    return {"profile": io.PROFILE, "state": np.arange(16, dtype=np.float32) / 7,
            "instruction": "Open the cabinet beside the stove",
            "images": {name: np.stack((image, np.full_like(image, i * 40), image[::-1]), axis=-1)
                       for i, name in enumerate(io.CAMERAS)}}


def test_three_cameras_quaternion_state_lossless_roundtrip(observation):
    encoded = policy.encode_observation(observation)
    restored = policy.decode_observation(encoded)
    np.testing.assert_array_equal(restored["state"], observation["state"])
    assert restored["instruction"] == observation["instruction"]
    for camera in io.CAMERAS:
        np.testing.assert_array_equal(restored["images"][camera], observation["images"][camera])
    assert len(policy._json(encoded)) < policy.MAX_PACKET


@pytest.mark.parametrize("field", ["state", "image", "instruction", "digest", "camera", "profile"])
def test_transport_tampering_fails_before_forward(observation, field):
    packet = policy.encode_observation(observation)
    if field == "state": packet["state"][0] += 0.5
    if field == "image": packet["images"][io.CAMERAS[0]] = "A" * 262144
    if field == "instruction": packet["instruction"] = "different task"
    if field == "digest": packet["observation_sha256"] = "0" * 64
    if field == "camera": packet["images"].pop(io.CAMERAS[-1])
    if field == "profile": packet["profile"] = "libero"
    with pytest.raises(ValueError):
        policy.decode_observation(packet)


def test_signed_oversize_or_malformed_pixels_rejected(observation):
    for encoded in ("A", "!" * 262144, "A" * (policy.MAX_PACKET + 1)):
        packet = policy.encode_observation(observation)
        packet["images"][io.CAMERAS[0]] = encoded
        packet["observation_sha256"] = policy._digest(policy._json(
            {k: v for k, v in packet.items() if k != "observation_sha256"}))
        with pytest.raises(ValueError):
            policy.decode_observation(packet)


def test_model_input_preserves_orientation_and_native_quaternions(observation):
    seen = []
    def resize(pixels, height, width):
        seen.append((pixels.copy(), height, width))
        return pixels[:height, :width].copy()
    tools = SimpleNamespace(resize_with_pad=resize, convert_to_uint8=lambda x: x)
    actual = policy.model_input(observation, tools)
    np.testing.assert_array_equal(actual["observation/state"], observation["state"])
    for camera, key in zip(io.CAMERAS, ("observation/image", "observation/right_image", "observation/wrist_image")):
        np.testing.assert_array_equal(actual[key], observation["images"][camera][:224, :224])
    assert all((h, w) == (224, 224) for _, h, w in seen)
    assert actual["prompt"] == observation["instruction"]


@pytest.mark.parametrize("shape", [(50, 7), (50, 14), (5, 12), (51, 12), (0, 12)])
def test_other_checkpoint_action_contract_rejected(shape):
    with pytest.raises(ValueError):
        policy._chunk(np.zeros(shape))


def test_chunk_preserves_unused_nonfinite_tail_but_consumed_action_rejects_it():
    values = np.arange(600, dtype=np.float32).reshape(50, 12)
    np.testing.assert_array_equal(policy._chunk(values), values)
    values[10, 10] = np.nan
    assert np.isnan(policy._chunk(values)[10, 10])
    with pytest.raises(ValueError):
        io.action(policy._chunk(values)[10])


def test_wire_preserves_float64_bits_and_unused_nonfinite_tail():
    values = np.full((50, 12), np.nextafter(0.5, 0.0), dtype=np.float64)
    values[0, 0] = 1.234567890123456
    values[10, :3] = [np.nan, np.inf, -np.inf]
    packet = policy._pack_action_chunk(values)
    assert packet["encoding"] == "float64-le-base64"
    decoded = policy._chunk(packet)
    assert decoded.dtype == np.float64
    assert decoded.tobytes() == values.tobytes()
    assert io.gym_action(decoded[0])["action.gripper_close"][0] < 0.5
    with pytest.raises(ValueError):
        io.action(decoded[10])


@pytest.mark.parametrize("mutation", ["old_encoding", "wrong_shape", "boolean_shape", "short_data", "bad_base64", "extra_field"])
def test_float64_wire_rejects_changed_encoding_or_shape(mutation):
    packet = policy._pack_action_chunk(np.zeros((50, 12)))
    if mutation == "old_encoding":
        from local_platform.robotwin_execution.policy import _pack_action_chunk
        packet = _pack_action_chunk(np.zeros((50, 12)))
    elif mutation == "wrong_shape": packet["shape"] = [12, 50]
    elif mutation == "boolean_shape": packet["shape"] = [True, 12]
    elif mutation == "short_data": packet["data"] = packet["data"][:-4]
    elif mutation == "bad_base64": packet["data"] = "!" + packet["data"][1:]
    else: packet["dtype"] = "float64"
    with pytest.raises(ValueError):
        policy._chunk(packet)


def norm_stats():
    return {"norm_stats": {key: {"mean": [0.0] * 32, "std": [1.0] * 32, "q01": None, "q99": None}
                           for key in ("state", "actions")}}


def test_zero_variance_native_channels_are_valid():
    value = norm_stats()
    value["norm_stats"]["state"]["std"][10] = 0.0
    policy.validate_norm_stats(value)


@pytest.mark.parametrize("fault", ["quantiles", "short", "negative", "nonfinite", "missing"])
def test_norm_stats_reject_libero_and_invalid_arrays(fault):
    value = norm_stats()
    if fault == "quantiles": value["norm_stats"]["state"]["q01"] = [-1] * 32
    if fault == "short": value["norm_stats"]["actions"]["std"] = [1] * 7
    if fault == "negative": value["norm_stats"]["state"]["std"][0] = -1
    if fault == "nonfinite": value["norm_stats"]["state"]["mean"][0] = float("inf")
    if fault == "missing": value["norm_stats"].pop("actions")
    with pytest.raises(ValueError):
        policy.validate_norm_stats(value)


def test_registered_inventories_and_architecture_are_frozen():
    source, checkpoint = policy._specifications()
    assert source["revision"] == "5a6beda9ff99da30b4e1b59320f6a32971d7c397"
    assert len(checkpoint["files"]) == 20
    assert sum(x["size"] for x in checkpoint["files"]) == 12440863932
    assert not any(x["path"].startswith("train_state/") for x in checkpoint["files"])
    assert policy.MODEL_CONFIG["action_horizon"] == 50
    assert policy.MODEL_CONFIG["action_dim"] == 32
    assert policy.MODEL_CONFIG["discrete_state_input"] is True
    assert policy.EXECUTION_HORIZON == 5


def test_inventory_digests_reject_tampering_extra_files_and_symlinks(tmp_path):
    root = tmp_path / "checkpoint"
    root.mkdir()
    payload = b"frozen metadata"
    (root / "params").write_bytes(payload)
    (root / "installation.json").write_text("{}")
    digest = hashlib.sha1(b"blob " + str(len(payload)).encode() + b"\0" + payload).hexdigest()
    files = [{"path": "params", "size": len(payload), "digest_type": "git-blob-sha1", "digest": digest}]
    policy._inventory(root, files)
    (root / "params").write_bytes(b"x" * len(payload))
    with pytest.raises(ValueError, match="digest"):
        policy._inventory(root, files)
    (root / "params").write_bytes(payload)
    (root / "unregistered.py").write_text("pass")
    with pytest.raises(ValueError, match="unexpected"):
        policy._inventory(root, files)
    (root / "unregistered.py").unlink()
    (root / "params").unlink()
    external = tmp_path / "external"
    external.write_bytes(payload)
    (root / "params").symlink_to(external)
    with pytest.raises(ValueError):
        policy._inventory(root, files)


def test_binding_rejects_libero_or_quantile_config_before_model_import(monkeypatch):
    def forbidden(*_):
        pytest.fail("Must fail before loading any model")
    monkeypatch.setattr(policy, "_load_policy", forbidden)
    binding = {"schema": "robocasa-pi05-binding.v1", "profile": io.PROFILE,
               "config": {**policy.MODEL_CONFIG, "action_horizon": 10}, "use_quantile_norm": False}
    with pytest.raises(ValueError, match="architecture"):
        policy.Pi05Backend(binding)
    binding.update(config=policy.MODEL_CONFIG, use_quantile_norm=True)
    with pytest.raises(ValueError, match="normalization"):
        policy.Pi05Backend(binding)


def test_runtime_version_mismatch_has_no_fallback(monkeypatch):
    monkeypatch.setattr(policy.importlib.metadata, "version", lambda name: "wrong")
    with pytest.raises(ValueError, match="no dependency fallback"):
        policy._versions()


@pytest.fixture
def binding_runtime(tmp_path, monkeypatch):
    """Only package metadata and small manifests; never import a model runtime."""
    versions = {name: policy.REQUIRED_VERSIONS.get(name, "fixture-version") for name in policy.RUNTIME_PACKAGES}
    versions.update(pytest="8.3.5", iniconfig="2.1.0", pluggy="1.6.0", packaging="25.0")
    def version(name):
        if name not in versions:
            raise policy.importlib.metadata.PackageNotFoundError(name)
        return versions[name]
    monkeypatch.setattr(policy.importlib.metadata, "version", version)
    monkeypatch.setattr(policy, "_load_policy", lambda *_: pytest.fail("Dependency rejection must precede model construction"))
    model, source = tmp_path / "model", tmp_path / "source"
    for folder in (model, source):
        folder.mkdir()
        (folder / "installation.json").write_text("{}")
    tokenizer = tmp_path / "tokenizer.model"
    tokenizer.write_bytes(b"binding metadata fixture; not a usable model")
    return (model, source, tokenizer), versions


def test_freeze_records_upstream_import_dependencies(binding_runtime):
    paths, _ = binding_runtime
    binding = policy.create_binding(*paths)
    expected = {"pytest": "8.3.5", "iniconfig": "2.1.0", "pluggy": "1.6.0", "packaging": "25.0"}
    assert {name: binding["runtime_packages"][name] for name in expected} == expected


def test_missing_pytest_rejects_freeze_and_existing_binding_before_loading(binding_runtime):
    paths, versions = binding_runtime
    binding = policy.create_binding(*paths)
    del versions["pytest"]
    with pytest.raises(policy.importlib.metadata.PackageNotFoundError, match="pytest"):
        policy.create_binding(*paths)
    with pytest.raises(policy.importlib.metadata.PackageNotFoundError, match="pytest"):
        policy.Pi05Backend(binding)


@pytest.mark.parametrize("package", ["pytest", "iniconfig", "pluggy", "packaging"])
def test_import_dependency_drift_rejects_freeze_and_binding_before_loading(binding_runtime, package):
    paths, versions = binding_runtime
    binding = policy.create_binding(*paths)
    versions[package] = "0.0.0"
    with pytest.raises(ValueError, match="no dependency fallback"):
        policy.create_binding(*paths)
    with pytest.raises(ValueError, match="no dependency fallback"):
        policy.Pi05Backend(binding)


@pytest.fixture
def backend(monkeypatch):
    class FakePolicy:
        _rng = np.array([0, 0], dtype=np.uint32)
        fail = False
        def infer(self, observation):
            self._rng = self._rng + np.array([1, 2], dtype=np.uint32)
            if self.fail:
                raise RuntimeError("Synthetic failure after RNG advance")
            return {"actions": np.tile(np.arange(12, dtype=np.float32), (50, 1))}
    fake_jax = SimpleNamespace(
        default_device=lambda _: contextlib.nullcontext(),
        random=SimpleNamespace(key_impl=lambda _: "threefry2x32", key_data=lambda x: x,
                               wrap_key_data=lambda x, impl: x.copy()))
    image_tools = SimpleNamespace(resize_with_pad=lambda x, h, w: x[:h, :w], convert_to_uint8=lambda x: x)
    monkeypatch.setattr(policy, "validate_pi05_binding", lambda binding: {})
    monkeypatch.setattr(policy, "_load_policy", lambda _: (FakePolicy(), fake_jax, "synthetic", image_tools))
    return policy.Pi05Backend({"runtime_packages": {}, "python_version": "synthetic-test"})


def test_reset_does_not_reseed_and_restore_is_fresh_process_only(backend, observation):
    initial = backend.export_state()
    assert initial["rng"]["key_data"] == [0, 0]
    backend.predict(policy.encode_observation(observation))
    state = backend.export_state()
    assert state["forward_count"] == 1
    assert backend.reset()["reseeded"] is False
    assert backend.export_state() == state
    with pytest.raises(ValueError, match="fresh"):
        backend.restore_state(initial)


def test_exact_rng_restore_and_identity_validation(backend):
    state = backend.export_state()
    state.update(forward_count=12, rng={"implementation": "threefry2x32", "key_data": [100, 200]})
    bad = {**state, "identity_sha256": "b" * 64}
    with pytest.raises(ValueError, match="Mismatched"):
        backend.restore_state(bad)
    assert backend.restore_state(state) == state


def test_forward_failure_keeps_observable_rng_boundary(backend, observation):
    backend.policy.fail = True
    packet = policy.encode_observation(observation)
    with pytest.raises(RuntimeError, match="Synthetic"):
        backend.predict(packet)
    state = backend.export_state()
    assert state["forward_count"] == 1
    assert state["rng"]["key_data"] == [1, 2]
    packet["observation_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        backend.predict(packet)
    assert backend.export_state() == state


def test_worker_stdio_redirects_native_diagnostics_and_rejects_reseed():
    script = '''
import os
from local_platform.robocasa_execution import policy, io
class Synthetic:
    identity_sha256 = "a" * 64
    metadata = {"synthetic_worker": True, "model_ready": False}
    def __init__(self):
        os.write(1, b"native diagnostic\\n")
        print("python diagnostic")
    def export_state(self):
        return {"schema":"robocasa-pi05-rng.v1", "identity_sha256":self.identity_sha256,
                "policy_sha256":policy.POLICY_SHA256, "forward_count":0,
                "rng":{"implementation":"threefry2x32", "key_data":[0,0]}}
policy.serve(Synthetic)
'''
    packets = [{"protocol": policy.PROTOCOL, "request_id": i, "identity_sha256": "a" * 64,
                "op": op, "payload": payload}
               for i, (op, payload) in enumerate((("hello", {}), ("reset", {"seed": 7}),
                                                  ("export_state", {})), 1)]
    result = subprocess.run([sys.executable, "-c", script], input=b"".join(policy._json(p) + b"\n" for p in packets),
                            capture_output=True, timeout=15, check=True,
                            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    responses = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(responses) == 3
    assert responses[0]["result"]["synthetic_worker"] is True
    assert responses[1]["ok"] is False
    assert "cannot reseed" in responses[1]["error"]
    assert responses[2]["result"]["rng"]["key_data"] == [0, 0]
    assert b"native diagnostic" in result.stderr and b"python diagnostic" in result.stderr


def test_policy_implementation_has_no_training_config_import():
    import ast
    tree = ast.parse(Path(policy.__file__).read_text())
    imports = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module]
    assert not any(name.startswith("openpi.training") for name in imports)
