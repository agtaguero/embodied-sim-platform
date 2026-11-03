"""IPC boundary tests with explicitly synthetic workers; no model acceptance."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import textwrap
import time

import numpy as np
import pytest

from local_platform.robotwin_execution import io, policy

IDENTITY = "a" * 64


def client(*args, **kwargs):
    return policy.JsonPolicyProcess(*args, allow_synthetic=True, **kwargs)


@pytest.fixture
def observation():
    return {"profile": io.PROFILE, "instruction": "place the left bottle",
            "state": np.arange(14, dtype=np.float32),
            "images": {name: np.full((7, 9, 3), i * 30, dtype=np.uint8)
                       for i, name in enumerate(io.CAMERAS.values())}}


def command(tmp_path, mode="normal"):
    """Fake worker deliberately states that its forwards are synthetic."""
    script = tmp_path / "synthetic_worker.py"
    script.write_text(textwrap.dedent('''
        import hashlib, json, os, sys, time
        import numpy as np
        from local_platform.robotwin_execution import policy, io
        mode = sys.argv[1]
        identity = "a" * 64
        class Fake:
            identity_sha256 = identity
            metadata = {"profile": io.PROFILE, "prediction_horizon": 50, "action_width": 14,
                        "model_ready": False, "synthetic_worker": True}
            def __init__(self):
                print("Python library diagnostic")
                os.write(1, b"Native library diagnostic\\n")
                self.count = 0
                self.key = [0, 0]
            def rng(self):
                return {"implementation": "threefry2x32", "key_data": self.key.copy()}
            def prepare_case(self, payload):
                return {"prepared": True, "metadata": payload}
            def reset(self):
                return {"reset": True, "rng": self.rng(), "reseeded": False}
            def predict(self, payload):
                if mode == "timeout": time.sleep(30)
                if mode == "exit": os._exit(17)
                if mode == "stdout": os.write(3, b"library output\\n")
                obs = policy.decode_observation(payload)
                before = self.rng()
                self.count += 1
                self.key = [self.count, self.count + 10]
                a = np.tile(obs["state"], (50, 1)).astype(np.float32)
                if mode == "seven": a = a[:, :7]
                if mode == "short": a = a[:5]
                if mode == "nonfinite": a[0, 0] = np.nan
                if mode.startswith("nonfinite_"): a[int(mode.split("_")[1]), 0] = np.nan
                if mode == "remote_error" and self.count == 1: raise ValueError("synthetic inference failure")
                evidence = {"index": self.count, "identity_sha256": identity,
                            "observation_sha256": payload["observation_sha256"],
                            "actions_sha256": hashlib.sha256(a.astype("<f4").tobytes()).hexdigest(),
                            "rng_before": before, "rng_after": self.rng(), "real_model_forward": False}
                if mode == "wrong_forward": evidence["index"] += 1
                if mode == "wrong_pixels": evidence["observation_sha256"] = "b" * 64
                return {"actions": a.tolist(), "forward": evidence}
            def export_state(self):
                return {"schema": "robotwin-pi05-rng.v1", "identity_sha256": identity,
                        "policy_sha256": policy.POLICY_SHA256, "forward_count": self.count, "rng": self.rng()}
            def restore_state(self, state):
                self.count = state["forward_count"]
                self.key = state["rng"]["key_data"]
                return self.export_state()
        if mode in {"wrong_id", "wrong_sequence", "oversize", "malformed"}:
            request = json.loads(sys.stdin.readline())
            if mode == "oversize":
                sys.stdout.write("x" * (policy.MAX_PACKET + 1)); sys.stdout.flush(); time.sleep(2)
            elif mode == "malformed": print("unexpected library print")
            else:
                request.update(ok=True, result=Fake.metadata)
                if mode == "wrong_id": request["identity_sha256"] = "b" * 64
                if mode == "wrong_sequence": request["request_id"] += 1
                print(json.dumps(request))
        else:
            policy.serve(Fake)
    '''))
    # The runtime command is explicit and preserves the repository import path.
    root = str(Path(__file__).resolve().parents[1])
    return [sys.executable, "-c", "import runpy,sys;sys.path.insert(0,sys.argv.pop(1));runpy.run_path(sys.argv.pop(1),run_name='__main__')", root, str(script), mode]


def test_lossless_three_camera_and_bilateral_state_roundtrip(observation):
    payload = policy.encode_observation(observation)
    decoded = policy.decode_observation(payload)
    assert decoded["instruction"] == observation["instruction"]
    np.testing.assert_array_equal(decoded["state"], observation["state"])
    for key in io.CAMERAS.values():
        np.testing.assert_array_equal(decoded["images"][key], observation["images"][key])
        assert payload["images"][key]["sha256"] == hashlib.sha256(observation["images"][key].tobytes()).hexdigest()


@pytest.mark.parametrize("field", ["pixels", "state", "instruction", "digest", "shape", "missing_camera"])
def test_corrupt_observation_rejected(observation, field):
    value = policy.encode_observation(observation)
    if field == "pixels": value["images"]["cam_high"]["sha256"] = "0" * 64
    if field == "state": value["state"][13] += 1
    if field == "instruction": value["instruction"] += " changed"
    if field == "digest": value["observation_sha256"] = "0" * 64
    if field == "shape": value["images"]["cam_high"]["shape"] = [99999, 9, 3]
    if field == "missing_camera": value["images"].pop("cam_right_wrist")
    with pytest.raises(ValueError):
        policy.decode_observation(value)


def test_full_chunk_protocol_and_library_print_isolation(tmp_path, observation):
    log = tmp_path / "worker.log"
    with client(command(tmp_path), IDENTITY, stderr_path=log) as worker:
        assert worker.metadata["synthetic_worker"]
        worker.prepare_case(task="move", actual_seed=100000)
        assert worker.reset()["reseeded"] is False
        actions = worker.predict_chunk(observation)
        np.testing.assert_array_equal(actions[0], np.arange(14))
        assert actions.shape == (50, 14)
        assert worker.last_forward["real_model_forward"] is False
        assert worker.last_forward["rng_before"]["key_data"] == [0, 0]
        state = worker.export_state()
        assert state["forward_count"] == 1
        worker.reset()
        assert worker.export_state() == state
        with pytest.raises(ValueError, match="does not reseed"):
            worker.reset(100000)
        with pytest.raises(policy.PolicyError, match="before this process"):
            worker.restore_state(state)
    assert worker.process.poll() is not None
    assert "Python library diagnostic" in log.read_text()
    assert "Native library diagnostic" in log.read_text()


def test_new_process_restores_exact_acknowledged_rng_without_forward_replay(tmp_path, observation):
    with client(command(tmp_path), IDENTITY) as original:
        original.predict_chunk(observation)
        state = original.export_state()
    with client(command(tmp_path), IDENTITY) as resumed:
        assert resumed.restore_state(state) == state
        assert resumed.forward_count == 1
        resumed.predict_chunk(observation)
        assert resumed.last_forward["index"] == 2
        assert resumed.last_forward["rng_before"] == state["rng"]
        assert resumed.last_forward["real_model_forward"] is False


@pytest.mark.parametrize("mode", ["wrong_id", "wrong_sequence", "malformed", "oversize"])
def test_bad_startup_protocol_is_closed(tmp_path, mode):
    with pytest.raises(policy.PolicyError):
        client(command(tmp_path, mode), IDENTITY, startup_timeout=4)


@pytest.mark.parametrize("mode", ["seven", "short", "wrong_forward", "wrong_pixels", "exit"])
def test_invalid_forward_cannot_be_accepted_or_retried(tmp_path, observation, mode):
    worker = client(command(tmp_path, mode), IDENTITY)
    with pytest.raises(policy.PolicyError):
        worker.predict_chunk(observation)
    assert worker.process.poll() is not None
    assert worker.forward_count == 0
    with pytest.raises(policy.PolicyError, match="closed"):
        worker.predict_chunk(observation)


def test_timeout_terminates_child_and_does_not_replay(tmp_path, observation):
    worker = client(command(tmp_path, "timeout"), IDENTITY, timeout=.15)
    start = time.monotonic()
    with pytest.raises(policy.PolicyTimeout):
        worker.predict_chunk(observation)
    assert time.monotonic() - start < 4
    assert worker.process.poll() is not None
    assert worker.forward_count == 0


def test_restore_rejects_other_model_or_unaudited_rng_implementation(tmp_path):
    with client(command(tmp_path), IDENTITY) as worker:
        state = worker.export_state()
        changed = copy.deepcopy(state)
        changed["identity_sha256"] = "b" * 64
        with pytest.raises(ValueError, match="mismatched"):
            worker.restore_state(changed)
        changed = copy.deepcopy(state)
        changed["rng"]["implementation"] = "rbg"
        with pytest.raises(ValueError, match="Unsupported serialized"):
            worker.restore_state(changed)


def test_unfrozen_binding_does_not_import_or_load_model():
    with pytest.raises(ValueError, match="explicit frozen"):
        policy.validate_pi05_binding({"checkpoint_root": "libero"})
    with pytest.raises(ValueError, match="Python executable|source root"):
        policy.validate_pi05_binding({"schema": "robotwin-pi05-binding.v1", "source_root": "relative"})


def test_explicit_remote_infer_error_preserves_rng_and_worker(tmp_path, observation):
    with client(command(tmp_path, "remote_error"), IDENTITY) as worker:
        with pytest.raises(policy.PolicyRemoteError, match="synthetic inference failure") as raised:
            worker.predict_chunk(observation)
        assert worker.process.poll() is None
        assert raised.value.policy_state["forward_count"] == 1
        assert worker.forward_count == 1
        assert worker.export_state() == raised.value.policy_state
        worker.predict_chunk(observation)
        assert worker.last_forward["index"] == 2
        assert worker.last_forward["rng_before"] == raised.value.policy_state["rng"]


@pytest.mark.parametrize("offset,success,outcome,steps,counted", [
    (49, True, "task_result", 1, True), (0, False, "zero_action_error", 0, False),
    (1, False, "rollout_error", 1, True),
])
def test_real_transport_runner_checks_only_consumed_actions(tmp_path, offset, success, outcome, steps, counted):
    from test_robotwin_candidate_runner import Native
    from local_platform.robotwin_execution import runner
    from local_platform.robotwin_execution.ledger import RoboTwinAdmissionLedger

    class CheckedNative(Native):
        def step(self, action):
            assert np.isfinite(action).all(), "Invalid command reached the simulator"
            return super().step(action)

    ledger = RoboTwinAdmissionLedger(tmp_path / "ledger.sqlite3")
    state = ledger.bind(execution_id="ipc", configuration_id="stack_blocks_two:easy", eval_seed=0,
        protocol_sha256="b" * 64, configuration_sha256="c" * 64, model_sha256=IDENTITY,
        runtime_sha256=hashlib.sha256(runner._json(Native.identity)).hexdigest(), max_steps=2)
    native = CheckedNative(success=success)
    with client(command(tmp_path, f"nonfinite_{offset}"), IDENTITY) as worker:
        result = runner.run_candidate(ledger, state["stream_id"], native, worker,
                                      tmp_path / "results", capture=False)
        assert worker.forward_count == 1 and worker.process.poll() is None
    assert result["outcome"] == outcome and result["counted"] is counted
    assert result["success"] is success and native.returned_actions == steps


def test_binary_chunk_preserves_nan_bits_and_rejects_tampered_envelope():
    values = np.zeros((50, 14), dtype="<f4")
    values.view("<u4")[-1, 0] = 0x7FC01234
    packet = policy._pack_action_chunk(values)
    assert b"NaN" not in policy._json(packet)
    assert policy._chunk(packet).tobytes() == values.tobytes()
    for field, value in [("shape", [50, 12]), ("shape", None), ("shape", [50.0, 14]),
                         ("encoding", "float64"), ("data", "A"),
                         ("data", "!" * len(packet["data"]))]:
        with pytest.raises(ValueError):
            policy._chunk({**packet, field: value})


@pytest.mark.parametrize("benchmark,width", [("robotwin", 14), ("robocasa", 12)])
def test_qualification_cli_rejects_even_unused_nonfinite_prediction_tail(tmp_path, monkeypatch, benchmark, width):
    from types import SimpleNamespace
    from local_platform.robocasa_execution import policy as robocasa_policy

    module = policy if benchmark == "robotwin" else robocasa_policy
    binding, observation, report = (tmp_path / name for name in ("binding.json", "observation.json", "report.json"))
    binding.write_text("{}")
    observation.write_text("{}")
    actions = np.zeros((50, width), dtype=np.float32)
    actions[-1, 0] = np.nan
    monkeypatch.setattr(module, "decode_observation", lambda _: None)
    monkeypatch.setattr(module, "Pi05Backend", lambda _: SimpleNamespace(predict=lambda _: {"actions": actions}))
    monkeypatch.setattr(sys, "argv", ["policy", "forward", "--binding", str(binding),
                                    "--observation", str(observation), "--report", str(report)])
    with pytest.raises(ValueError, match="qualification requires an entirely finite"):
        module.main()
    assert not report.exists()


def test_default_client_refuses_synthetic_forward_worker(tmp_path):
    with pytest.raises(policy.PolicyError, match="Synthetic worker"):
        policy.JsonPolicyProcess(command(tmp_path), IDENTITY)


@pytest.fixture
def synthetic_binding(tmp_path, monkeypatch):
    """Tiny fake files exercise inventory guards, never Pi05Backend or model.load."""
    source = tmp_path / "source"
    source_file = source / "src/openpi/policies/policy.py"
    source_file.parent.mkdir(parents=True)
    source_file.write_text("# synthetic source fixture, not an actual model\n")
    digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()
    monkeypatch.setattr(policy, "POLICY_SHA256", digest(source_file))
    def git_output(argv, **kwargs):
        return policy.SOURCE_REVISION if "rev-parse" in argv else "src/openpi/policies/policy.py\n"
    monkeypatch.setattr(policy.subprocess, "check_output", git_output)
    monkeypatch.setattr(policy.subprocess, "run", lambda *a, **k: type("Result", (), {"returncode": 0})())
    root = tmp_path / "model"
    checkpoint = root / policy.CHECKPOINT_PREFIX
    weights = checkpoint / "params/data"
    norm = checkpoint / "assets/explicit_test_asset/norm_stats.json"
    for path in (weights, norm):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic fixture only")
    manifest = root / "installation.json"
    manifest.write_text(json.dumps({"archive_sha256": policy.ARCHIVE_SHA256, "archive_size": 12443100901,
                                    "files": [{"path": str(p.relative_to(root)), "size": p.stat().st_size,
                                               "sha256": digest(p)} for p in (weights, norm)]}))
    tokenizer = tmp_path / "synthetic-tokenizer"
    tokenizer.write_text("fixture only")
    binding = {"schema": "robotwin-pi05-binding.v1", "bridge_sha256": digest(Path(policy.__file__)),
               "python": str(Path(sys.executable).parent.resolve() / Path(sys.executable).name),
               "python_executable_sha256": digest(Path(sys.executable).resolve()),
               "io_sha256": digest(Path(io.__file__)), "source_root": str(source),
               "source_revision": policy.SOURCE_REVISION,
               "source_files_sha256": {"src/openpi/policies/policy.py": digest(source_file)},
               "model_root": str(root), "checkpoint_root": str(checkpoint),
               "checkpoint_manifest_sha256": digest(manifest),
               "config": {"base": "pi05_aloha", "adapt_to_pi": False,
                          "use_delta_joint_actions": True, "asset_id": "explicit_test_asset"},
               "norm_stats_sha256": digest(norm), "tokenizer_path": str(tokenizer),
               "tokenizer_sha256": digest(tokenizer)}
    return binding, weights, norm


def test_changed_checkpoint_weight_fails_before_model_import(synthetic_binding):
    binding, weights, _ = synthetic_binding
    weights.write_text("partial")
    with pytest.raises(ValueError, match="partial or changed"):
        policy.validate_pi05_binding(binding)


def test_norm_asset_is_never_guessed_from_checkpoint(synthetic_binding):
    binding, _, _ = synthetic_binding
    binding["config"]["asset_id"] = "wrong_asset"
    with pytest.raises(ValueError, match="explicit norm asset"):
        policy.validate_pi05_binding(binding)


def test_incomplete_manifest_cannot_hide_extra_parameter_files(synthetic_binding):
    binding, weights, _ = synthetic_binding
    weights.with_name("unregistered").write_text("new weight")
    with pytest.raises(ValueError, match="Complete params"):
        policy.validate_pi05_binding(binding)


def test_io_bridge_change_invalidates_model_binding(synthetic_binding):
    binding, _, _ = synthetic_binding
    binding["io_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="Bilateral IO code"):
        policy.validate_pi05_binding(binding)


def test_unregistered_pytorch_file_cannot_change_orbax_loading(synthetic_binding):
    binding, weights, _ = synthetic_binding
    (weights.parent.parent / "model.safetensors").write_text("substitute")
    with pytest.raises(ValueError, match="PyTorch substitution"):
        policy.validate_pi05_binding(binding)
