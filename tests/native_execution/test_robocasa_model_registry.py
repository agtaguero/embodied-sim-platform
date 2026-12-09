"""Qualification fault injection in temporary stores, never model acceptance."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException

from local_platform.models.control import ModelControl
from local_platform.robocasa_execution import io, policy
from local_platform.robocasa_execution import model_registry as registry
from tests.native_execution.test_robotwin_model_registry import Capacity

REAL_INPUT_PATHS = registry._input_paths


@pytest.fixture
def service(tmp_path, monkeypatch):
    source, model, native_source = (tmp_path / name for name in ("source", "weights", "native"))
    for path in (source, model, native_source):
        path.mkdir()
    weights = model / "weights.fixture"
    weights.write_bytes(b"not model weights: isolated qualification unit test")
    tokenizer = tmp_path / "tokenizer"
    tokenizer.write_bytes(b"fixture")
    executable = str(Path(sys.executable).resolve())
    packages = {key: "test-version" for key in policy.RUNTIME_PACKAGES}
    binding = {"schema": "robocasa-pi05-binding.v1", "profile": io.PROFILE,
               "source_revision": policy.SOURCE_REVISION, "checkpoint_revision": policy.CHECKPOINT_REVISION,
               "config": dict(policy.MODEL_CONFIG), "use_quantile_norm": False,
               "python_version": "test-python", "runtime_packages": packages,
               "checkpoint_manifest_sha256": "a" * 64, "python": executable,
               "python_executable_sha256": registry._sha(executable), "source_root": str(source),
               "model_root": str(model), "tokenizer_path": str(tokenizer)}
    binding_path = tmp_path / "binding.json"
    registry.atomic_json(binding_path, binding)
    config = {"binding_path": str(binding_path), "model_python": executable, "native_python": executable,
              "native_source": str(native_source), "validation_timeout": 30}
    capacity = Capacity()
    directory = tmp_path / "data"
    directory.mkdir()
    terminated = []
    models = ModelControl(directory, lambda process: terminated.append(process), capacity)
    manager = SimpleNamespace(models=models, compute_lock=capacity, config=lambda: {"robocasa_execution": config})
    instance = registry.RoboCasaModelRegistry(manager)
    instance.test = SimpleNamespace(config=config, binding=binding, weights=weights, capacity=capacity,
                                    calls=[], terminated=terminated)
    runtime = {"python": executable, "python_version": "test-python", "versions": packages,
               "executable_sha256": registry._sha(executable), "metadata_files": []}
    monkeypatch.setattr(registry, "_runtime_identity", lambda _: deepcopy(runtime))
    monkeypatch.setattr(registry, "_input_paths", lambda *_: [weights, binding_path, executable])
    monkeypatch.setattr(instance, "_run", lambda identifier, command, *rest: stage(instance, identifier, command))
    yield instance
    models.db.close()


def initial_evidence(identity, observation):
    state = np.arange(4, dtype="<f8")
    return {"schema": "robocasa-episode-boundary.v1", "identity_sha256": registry.digest(identity),
            "seed": 7, "reset_count": 2, "constructor_reset_count": 1, "episode_reset_count": 1,
            "steps": 0, "native_timestep": 0, "initialize_numpy": True, "reset_seed_argument": None,
            "constructor_rng_before": {"fixture": 1}, "constructor_rng_after_initialization": {"fixture": 2},
            "rng_before_reset": {"fixture": 3},
            "initial_observation": io.summary(policy.decode_observation(observation)),
            "xml": "<mujoco/>", "xml_sha256": policy._digest(b"<mujoco/>"),
            "ep_meta": {}, "ep_meta_sha256": registry.digest({}), "rng": {"fixture": 1},
            "rng_sha256": registry.digest({"fixture": 1}), "sim_state": state.tolist(),
            "sim_state_dtype": "float64_le", "sim_state_sha256": policy._digest(state.tobytes())}


def stage(service, identifier, command, *, mutate_native=None, mutate_forward=None):
    service.test.calls.append(command)
    folder, binding = service._folder(identifier), service.test.binding
    identity_sha = policy.binding_identity(binding)
    if "validate-binding" in command:
        return
    if "capture" in command:
        observation = policy.encode_observation({"profile": io.PROFILE, "state": np.arange(16),
            "instruction": "synthetic contract test, not native acceptance",
            "images": {key: np.zeros((256, 256, 3), dtype=np.uint8) for key in io.CAMERAS}})
        registry.atomic_json(folder / "robocasa-observation.json", observation)
        identity = {"schema": "robocasa-native-identity.v1", "profile": io.PROFILE,
                    "task_id": registry.TASK, "split": registry.SPLIT,
                    "horizon": next(item["max_steps"] for item in registry.get_protocol("robocasa-target50-pretrain.v2")["configurations"]
                                    if item["task_id"] == registry.TASK),
                    "action_dim": 12, "state_dim": 16, "camera_names": list(io.CAMERAS),
                    "native_contract": {"robot": "PandaOmron", "controller": "HybridMobileBase", "action_dim": 12},
                    "platform_source_sha256": {name: registry._sha(Path(registry.__file__).with_name(name))
                                               for name in ("native.py", "io.py")},
                    "source": {"path": service.test.config["native_source"]},
                    "python": binding["python"], "python_version": "test-python",
                    "python_executable_sha256": binding["python_executable_sha256"],
                    "installed_distributions": binding["runtime_packages"],
                    "renderer_environment": registry.renderer_environment(registry._environment())}
        native = {"schema": "robocasa-native-qualification-input.v1", "task_id": registry.TASK,
                  "split": registry.SPLIT, "seed": 7, "slot_index": 0,
                  "real_native_observation": True, "cleanup_complete": True, "identity": identity,
                  "initial": initial_evidence(identity, observation), "observation_sha256": observation["observation_sha256"],
                  "observation_file_sha256": registry._sha(folder / "robocasa-observation.json")}
        if mutate_native:
            mutate_native(native)
        registry.atomic_json(folder / "robocasa-native.json", native)
        return
    observation = registry.bounded_json(folder / "robocasa-observation.json")
    actions = np.zeros((50, 12), dtype="<f8")
    report = {"schema": "robocasa-pi05-forward.v1", "identity_sha256": identity_sha,
              "shape": [50, 12], "finite": True, "actions": actions.tolist(),
              "model_ready": False, "native_control_verified": False,
              "metadata": {"profile": io.PROFILE, "prediction_horizon": 50, "execution_horizon": 5, "action_width": 12,
                  "action_dtype": "float64",
                  "model_ready": False, "real_model": True, "source_revision": binding["source_revision"],
                  "checkpoint_revision": binding["checkpoint_revision"], "config": binding["config"],
                  "normalization": "mean_std_32d", "identity_sha256": identity_sha,
                  "runtime_packages": binding["runtime_packages"], "python_version": binding["python_version"],
                  "rng_semantics": "initial_key_0; infer_split_once; episode_reset_does_not_reseed"},
              "forward": {"index": 1, "identity_sha256": identity_sha, "real_model_forward": True,
                  "observation_sha256": observation["observation_sha256"], "actions_sha256": policy._digest(actions.tobytes()),
                  "rng_before": {"implementation": "threefry2x32", "key_data": [0, 0]},
                  "rng_after": {"implementation": "threefry2x32", "key_data": [1, 2]}}}
    if mutate_forward:
        mutate_forward(report)
    registry.atomic_json(folder / "robocasa-forward.json", report)


def ready(service):
    model = service.submit("isolated qualification contract test")
    return service.execute(model["id"])


def test_fixed_fresh_native_and_forward_stages_own_gpu_lease(service):
    model = ready(service)
    assert model["status"] == "READY" and model["model_ready"] is True
    assert model["benchmark_id"] == "robocasa" and model["execution_profile"] == io.PROFILE
    assert model["native_control_verified"] is False
    assert service.test.capacity.claims == [("robocasa_model_validation", model["id"], "gpu")]
    assert service.test.capacity.lease.released == ["completed"]
    assert [call[3] for call in service.test.calls] == [
        "local_platform.robocasa_execution.policy", "local_platform.robocasa_execution.model_registry",
        "local_platform.robocasa_execution.policy", "local_platform.robocasa_execution.policy"]
    assert all("--parent-pid" in call for call in service.test.calls)
    proof = registry.bounded_json(model["qualification_path"])
    assert proof["benchmark_score"] is None and proof["native_control_verified"] is False
    assert proof["qualification_case"] == {"task_id": "CloseToasterOvenDoor", "split": "pretrain", "seed": 7, "slot_index": 0}
    assert service.binding(model["id"])["binding"] == service.test.binding
    with pytest.raises(ValueError, match="overwriting"):
        registry.atomic_json(Path(model["qualification_path"]), proof)


@pytest.mark.parametrize("raw_platform", [None, ""])
def test_default_egl_identity_qualifies_without_rewriting_request_environment(service, monkeypatch, raw_platform):
    monkeypatch.delenv("MUJOCO_GL", raising=False)
    if raw_platform is None:
        monkeypatch.delenv("PYOPENGL_PLATFORM", raising=False)
    else:
        monkeypatch.setenv("PYOPENGL_PLATFORM", raw_platform)
    before = dict(os.environ)
    model = ready(service)
    assert model["status"] == "READY"
    folder = service._folder(model["id"])
    request = registry.bounded_json(folder / "robocasa-request.json")
    evidence = registry.bounded_json(folder / "robocasa-native.json")
    assert request["environment"]["MUJOCO_GL"] == "egl"
    assert request["environment"]["PYOPENGL_PLATFORM"] == raw_platform
    assert evidence["identity"]["renderer_environment"]["MUJOCO_GL"] == "egl"
    assert evidence["identity"]["renderer_environment"]["PYOPENGL_PLATFORM"] == "egl"
    assert dict(os.environ) == before


@pytest.mark.parametrize("explicit_platform", ["osmesa", "glx", "unknown"])
def test_explicit_renderer_conflict_cannot_be_hidden_by_default_egl_evidence(service, monkeypatch, explicit_platform):
    monkeypatch.setenv("MUJOCO_GL", "egl")
    monkeypatch.setenv("PYOPENGL_PLATFORM", explicit_platform)

    def forged_default(report):
        report["identity"]["renderer_environment"]["PYOPENGL_PLATFORM"] = "egl"
        report["initial"]["identity_sha256"] = registry.digest(report["identity"])

    monkeypatch.setattr(service, "_run", lambda identifier, command, *rest:
                        stage(service, identifier, command, mutate_native=forged_default))
    model = service.submit()
    with pytest.raises(ValueError, match="provenance mismatch"):
        service.execute(model["id"])
    assert service.model(model["id"])["status"] == "BLOCKED"
    assert len(service.test.calls) == 2  # Native evidence rejected before forward.
    request = registry.bounded_json(service._folder(model["id"]) / "robocasa-request.json")
    assert request["environment"]["PYOPENGL_PLATFORM"] == explicit_platform


def test_missing_installation_and_duplicate_queue_are_safe(service):
    first = service.submit()
    assert service.submit()["id"] == first["id"] and service.queue.qsize() == 1
    assert service.cancel(first["id"])["status"] == "BLOCKED"
    service.execute(first["id"])
    assert not service.test.capacity.claims
    Path(service.test.config["binding_path"]).unlink()
    assert service.submit()["status"] == "BLOCKED"
    assert not service.test.calls


@pytest.mark.parametrize("change", ["weights", "binding", "proof", "evidence", "environment", "configuration"])
def test_ready_reads_block_drift_and_preserve_history_without_loading_model(service, monkeypatch, change):
    model = ready(service)
    if change == "weights": service.test.weights.write_bytes(b"changed")
    elif change == "binding": Path(service.test.config["binding_path"]).write_text("{}")
    elif change == "proof": Path(model["qualification_path"]).write_text("{}")
    elif change == "evidence": (service._folder(model["id"]) / "robocasa-forward.json").write_text("{}")
    elif change == "environment": monkeypatch.setenv("LIBGL_ALWAYS_SOFTWARE", "changed-renderer")
    else: service.test.config["validation_timeout"] = 31
    monkeypatch.setattr(registry, "_runtime_identity", lambda *_: pytest.fail("GET probed runtime"))
    monkeypatch.setattr(policy, "validate_pi05_binding", lambda *_: pytest.fail("GET loaded/hashed model"))
    current = service.model(model["id"])
    assert current["status"] == "BLOCKED" and current["qualified_status"] == "READY"
    assert service.models._get("models", model["id"])["status"] == "READY"
    with pytest.raises(HTTPException) as error:
        service.binding(model["id"])
    assert error.value.status_code == 409


@pytest.mark.parametrize("mutate", [
    lambda r: r.update(shape=[50, 14]), lambda r: r.update(actions=[[0] * 12]),
    lambda r: r["metadata"].update(execution_horizon=50), lambda r: r["metadata"].update(real_model=False),
    lambda r: r["metadata"].update(action_dtype="float32"), lambda r: r["metadata"].pop("action_dtype"),
    lambda r: r["metadata"].update(checkpoint_revision="changed"), lambda r: r["metadata"].update(config={}),
    lambda r: r["metadata"].update(normalization="quantile"), lambda r: r["metadata"].update(runtime_packages={}),
    lambda r: r["forward"].update(real_model_forward=False), lambda r: r["forward"].update(index=True),
    lambda r: r["forward"].update(observation_sha256="0" * 64), lambda r: r["forward"].update(actions_sha256="0" * 64),
    lambda r: r["forward"].update(rng_after=r["forward"]["rng_before"]),
    lambda r: r["forward"]["rng_before"].update(key_data=[1, 2]),
    lambda r: r.update(native_control_verified=True),
])
def test_invalid_real_forward_evidence_never_qualifies(service, monkeypatch, mutate):
    monkeypatch.setattr(service, "_run", lambda identifier, command, *rest:
                        stage(service, identifier, command, mutate_forward=mutate))
    model = service.submit()
    with pytest.raises(ValueError):
        service.execute(model["id"])
    assert service.model(model["id"])["status"] == "BLOCKED"
    assert service.test.capacity.lease.released == ["failed"]
    assert not (service._folder(model["id"]) / "robocasa-qualification.json").exists()


@pytest.mark.parametrize("mutate", [lambda r: r.update(cleanup_complete=False), lambda r: r.update(seed=8),
    lambda r: r.update(task_id="other"), lambda r: r["identity"].update(python_version="other"),
    lambda r: r["initial"].update(constructor_reset_count=0), lambda r: r["initial"].update(episode_reset_count=2),
    lambda r: r["initial"].update(steps=1), lambda r: r["initial"].update(initialize_numpy=False),
    lambda r: r["initial"].update(reset_seed_argument=7), lambda r: r["initial"].update(xml_sha256="0" * 64),
    lambda r: r["initial"].update(sim_state_sha256="0" * 64), lambda r: r["initial"].update(initial_observation={}),
    lambda r: r["initial"].pop("constructor_rng_before"), lambda r: r["identity"].update(horizon=1),
    lambda r: r["identity"].update(renderer_environment={}), lambda r: r["identity"].update(camera_names=[])])
def test_invalid_native_boundary_stops_before_model_forward(service, monkeypatch, mutate):
    monkeypatch.setattr(service, "_run", lambda identifier, command, *rest:
                        stage(service, identifier, command, mutate_native=mutate))
    model = service.submit()
    with pytest.raises(ValueError):
        service.execute(model["id"])
    assert len(service.test.calls) == 2
    assert service.model(model["id"])["status"] == "BLOCKED"


def test_input_change_during_forward_blocks_ready(service, monkeypatch):
    def run(identifier, command, *rest):
        stage(service, identifier, command)
        if "forward" in command:
            service.test.weights.write_bytes(b"changed during forward")
    monkeypatch.setattr(service, "_run", run)
    model = service.submit()
    with pytest.raises(ValueError, match="inputs changed"):
        service.execute(model["id"])


def test_restart_blocks_inflight_and_keeps_accepted_proofs_and_foreign_profiles(service):
    accepted = ready(service)
    inflight = service.submit()
    foreign = {"id": "e" * 16, "algorithm": "pi05-libero", "execution_profile": "robotwin-aloha-agilex-joint.v1",
               "status": "VALIDATING", "model_kind": "vision_language_action"}
    service.models._save("models", foreign)
    service.start()
    service.close()
    assert service.model(inflight["id"])["validation_stage"] == "interrupted"
    assert service.model(accepted["id"])["status"] == "READY"
    assert service.models._get("models", foreign["id"])["status"] == "VALIDATING"


def test_cancel_ready_preserves_qualification(service):
    model = ready(service)
    assert service.cancel(model["id"]) == model


def test_failed_cleanup_retains_lease_until_explicit_close_retry(service, monkeypatch):
    model, process = service.submit(), SimpleNamespace(stdout=None)
    cleaned = False

    def fail(identifier, *args):
        service.processes[identifier] = process
        raise RuntimeError("stage failed")

    def terminate(value):
        assert value is process and service.test.capacity.lease.released == []
        if not cleaned:
            raise RuntimeError("descendant still alive")

    monkeypatch.setattr(service, "_run", fail)
    monkeypatch.setattr(service.models, "terminate", terminate)
    with pytest.raises(RuntimeError, match="descendant still alive"):
        service.execute(model["id"])
    assert service.test.capacity.lease.released == []
    cleaned = True
    service.close()
    assert service.test.capacity.lease.released == ["failed"]


def test_capture_closes_before_writing_and_never_publishes_failed_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    from local_platform.robocasa_execution import native as native_module
    source = tmp_path / "source"
    source.mkdir()
    output, report = tmp_path / "observation.json", tmp_path / "native.json"
    events = []
    raw = {name: np.zeros(size, dtype=np.float32) for name, size in io.STATE_FIELDS}
    raw.update({name: np.zeros((256, 256, 3), dtype=np.uint8) for name in io.CAMERAS})
    raw[io.INSTRUCTION] = "isolated fixture"

    class Native:
        identity = {"fixture": True}

        def __init__(self, root, task, split, **kwargs):
            assert root == source and (task, split) == (registry.TASK, "pretrain")
            assert kwargs == {"seed": 7, "initialize_numpy": True}

        def reset(self):
            events.append("reset")
            return raw, {"fixture": True}

        def close(self):
            assert not output.exists() and not report.exists()
            events.append("close")

    monkeypatch.setattr(native_module, "NativeRoboCasa", Native)
    registry._capture(source, output, report)
    assert events == ["reset", "close"] and registry.bounded_json(report)["cleanup_complete"] is True
    with pytest.raises(ValueError, match="Fresh"):
        registry._capture(source, output, report)
    output.unlink()
    report.unlink()
    monkeypatch.setattr(Native, "close", lambda _: (_ for _ in ()).throw(RuntimeError("cleanup failed")))
    with pytest.raises(RuntimeError, match="cleanup failed"):
        registry._capture(source, output, report)
    assert not output.exists() and not report.exists()


@pytest.mark.parametrize("value", [True, 29, 3601, 30.0])
def test_timeout_is_strict_and_bounded(service, value):
    service.test.config["validation_timeout"] = value
    assert service.submit()["status"] == "BLOCKED"


def test_inventory_detects_new_package_metadata_without_runtime_probe(service, tmp_path):
    site = tmp_path / "site-packages"
    first = site / "first.dist-info"
    first.mkdir(parents=True)
    metadata = first / "METADATA"
    metadata.write_text("Name: first\nVersion: 1\n")
    runtimes = {"model": {"metadata_files": [str(metadata)]}}
    paths = REAL_INPUT_PATHS(service.test.binding, service.test.config, runtimes)
    second = site / "second.dist-info"
    second.mkdir()
    added = second / "METADATA"
    added.write_text("Name: second\nVersion: 1\n")
    assert str(added) not in paths
    assert str(added) in REAL_INPUT_PATHS(service.test.binding, service.test.config, runtimes)
    assert str(Path(registry.__file__)) in paths


@pytest.mark.parametrize("change", ["changed_path", "added_path", "venv_config"])
def test_ready_blocks_python_bootstrap_drift_without_runtime_probe(service, tmp_path, monkeypatch, change):
    prefix = tmp_path / "overlay"
    site = prefix / "lib/python3.11/site-packages"
    site.mkdir(parents=True)
    (prefix / "bin").mkdir()
    python = prefix / "bin/python"
    python.symlink_to(Path(sys.executable).resolve())
    bootstrap = site / "base.pth"
    bootstrap.write_text("/frozen/base/site-packages\n")
    config = prefix / "pyvenv.cfg"
    config.write_text("include-system-site-packages = false\n")
    service.test.config["model_python"] = str(python)
    service.test.config["native_python"] = str(python)
    service.test.binding["python"] = str(python)
    Path(service.test.config["binding_path"]).write_text(json.dumps(service.test.binding))
    metadata = registry._runtime_identity
    monkeypatch.setattr(registry, "_runtime_identity", lambda executable: {
        **metadata(executable), "python": str(executable)})
    monkeypatch.setattr(registry, "_input_paths", REAL_INPUT_PATHS)
    model = ready(service)
    assert model["status"] == "READY"
    if change == "changed_path":
        bootstrap.write_text("/different/base/site-packages\n")
    elif change == "added_path":
        (site / "injected.pth").write_text("/another/site-packages\n")
    else:
        config.write_text("include-system-site-packages = true\n")
    monkeypatch.setattr(registry, "_runtime_identity", lambda *_: pytest.fail("GET probed runtime"))
    current = service.model(model["id"])
    assert current["status"] == "BLOCKED" and current["qualified_status"] == "READY"
    assert service.models._get("models", model["id"])["status"] == "READY"


def test_venv_python_symlink_is_preserved_and_resolved_binary_checked(service, tmp_path):
    alias = tmp_path / "python"
    alias.symlink_to(Path(sys.executable).resolve())
    config = dict(service.test.config, model_python=str(alias))
    binding = dict(service.test.binding, python=str(alias))
    registry._binding(binding, config)
    changed = tmp_path / "changed-python"
    changed.write_bytes(b"different executable bytes")
    changed.chmod(0o755)
    alias.unlink()
    alias.symlink_to(changed)
    with pytest.raises(ValueError, match="Python binding"):
        registry._binding(binding, config)


@pytest.mark.parametrize("value", [None, "", "osmesa"])
def test_effective_renderer_matches_native_setdefault(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("MUJOCO_GL", raising=False)
    else:
        monkeypatch.setenv("MUJOCO_GL", value)
    assert registry._environment()["MUJOCO_GL"] == ("egl" if value is None else value)


def test_qualification_module_import_and_capture_cli_require_parent_lifetime():
    subprocess.run([sys.executable, "-c", "import sys; import local_platform.robocasa_execution.model_registry; "
                    "assert not {'jax','torch','robocasa','robosuite','mujoco','gymnasium','sapien'} & set(sys.modules)"],
                   check=True, timeout=15)
    run = subprocess.run([sys.executable, "-m", "local_platform.robocasa_execution.model_registry", "capture",
                          "--source", "/tmp", "--output", "/tmp/unwritten.json", "--report", "/tmp/unwritten-report.json"],
                         capture_output=True, text=True, timeout=15)
    assert run.returncode == 2 and "--parent-pid" in run.stderr

def test_portable_inputs_are_frozen_against_the_current_project(service, tmp_path, monkeypatch):
    from local_platform.installation_paths import NATIVE_BINDING_PATHS, installation_fields, runtime_settings_paths
    monkeypatch.setattr(registry, "ROOT", tmp_path)
    binding = service.test.binding
    portable = installation_fields(binding, NATIVE_BINDING_PATHS, tmp_path, portable=True)
    source = tmp_path / "portable-binding.json"
    registry.atomic_json(source, portable)
    config = {**service.test.config, "binding_path": str(source)}
    settings = runtime_settings_paths({"robocasa_execution": config}, tmp_path, portable=True)
    service.manager.config = lambda: settings
    monkeypatch.chdir(tmp_path.parent)
    row = service.submit()
    assert row["status"] == "VALIDATING"
    assert registry.bounded_json(Path(row["binding_path"])) == binding
    assert registry.bounded_json(source)["model_root"] == "weights"
