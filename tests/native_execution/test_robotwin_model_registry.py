"""Qualification service fault injection, never real model/native acceptance.

Only temporary databases are used. Synthetic stage reports below deliberately
exercise the controller's evidence verifier after replacing native/ML execution.
"""
import copy
import hashlib
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest
from fastapi import HTTPException


from local_platform.models.control import ModelControl
from local_platform.models import native_registry as qualification
from local_platform.robotwin_execution import io, policy
from local_platform.robotwin_execution import model_registry as registry


class Lease:
    pass_fds = ()

    def __init__(self):
        self.released = []
        self.current = True

    def assert_current(self):
        if not self.current:
            raise RuntimeError("lease fenced")

    def child_environment(self, environment=None):
        return {**(environment or {}), "CUDA_VISIBLE_DEVICES": "GPU-allocated",
                "SIM_PLATFORM_ASSIGNED_GPU": "GPU-allocated", "SIM_PLATFORM_CPU_SLOTS": "2",
                "OMP_NUM_THREADS": "2"}

    def release(self, outcome):
        self.assert_current()
        self.released.append(outcome)


class Capacity:
    owner_pass_fds = ()

    def __init__(self):
        self.claims = []
        self.lease = Lease()

    def snapshot(self):
        return {"cpu_slots": 2, "task_cpu_slots": 1}

    def claim(self, scope, identifier, **kwargs):
        self.claims.append((scope, identifier, kwargs["mode"]))
        if kwargs["cancel"]():
            return None
        return self.lease


@pytest.fixture
def service(tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in registry.PATH_FIELDS}
    paths["native_source"].mkdir()
    for key in ("native_python", "model_python"):
        paths[key].write_text("non-executable isolated runtime fixture")
    weights = tmp_path / "isolated-weights"
    weights.write_bytes(b"not model weights; fault-injection fixture")
    packages = {key: "test-version" for key in policy.RUNTIME_PACKAGES}
    binding = {"schema": "robotwin-pi05-binding.v1", "source_revision": policy.SOURCE_REVISION,
               "config": {"base": "pi05_aloha", "asset_id": "test-native-asset", "adapt_to_pi": False,
                          "use_delta_joint_actions": True}, "python_version": "test-python",
               "runtime_packages": packages, "checkpoint_manifest_sha256": "b" * 64,
               "python": str(paths["model_python"]),
               "python_executable_sha256": registry._sha(paths["model_python"])}
    registry.atomic_json(paths["binding_path"], binding)
    config = {key: str(value) for key, value in paths.items()}
    capacity = Capacity()
    directory = tmp_path / "data"
    directory.mkdir()
    terminated = []
    models = ModelControl(directory, lambda process: terminated.append(process), capacity)
    manager = SimpleNamespace(models=models, compute_lock=capacity,
                              config=lambda: {"robotwin_execution": config})
    instance = registry.RoboTwinModelRegistry(manager)
    instance.test = SimpleNamespace(config=config, binding=binding, paths=paths, weights=weights,
                                    capacity=capacity, calls=[], terminated=terminated)
    runtime = {"python": str(paths["model_python"]), "python_version": "test-python", "versions": packages,
               "executable_sha256": registry._sha(paths["model_python"]), "metadata_files": []}
    monkeypatch.setattr(registry, "_runtime_identity", lambda python: copy.deepcopy(runtime))
    monkeypatch.setattr(registry, "_input_paths", lambda *_: [weights, paths["binding_path"], paths["model_python"]])
    monkeypatch.setattr(policy, "validate_pi05_binding", lambda _: None)
    monkeypatch.setattr(instance, "_run", lambda identifier, command, *rest: stage(instance, identifier, command))
    yield instance
    models.db.close()


def stage(service, identifier, command):
    service.test.calls.append(command)
    folder = service._folder(identifier)
    binding = service.test.binding
    identity = policy.binding_identity(binding)
    if "validate-binding" in command:
        return
    if "capture" in command:
        observation = policy.encode_observation({"profile": io.PROFILE, "state": np.arange(14),
            "instruction": "synthetic test input; no real native acceptance",
            "images": {key: np.zeros((4, 5, 3), dtype=np.uint8) for key in io.CAMERAS.values()}})
        registry.atomic_json(folder / "robotwin-observation.json", observation)
        native = {"schema": "robotwin-native-qualification-input.v1", "observation_sha256": observation["observation_sha256"],
                  "observation_file_sha256": registry._sha(folder / "robotwin-observation.json"),
                  "real_native_observation": True, "seed": 100000, "expert_valid": True,
                  "task_id": "stack_blocks_two", "difficulty": "easy", "cleanup_complete": True,
                  "identity": {"profile": io.PROFILE, "python_version": "test-python",
                               "renderer_environment": registry.renderer_environment(registry.process_environment(service._config())),
                               "source_path": str(service.test.paths["native_source"]),
                               "task_id": "stack_blocks_two", "difficulty": "easy",
                               "protocol_id": "robotwin-easy-hard.v2", "installed_versions": binding["runtime_packages"],
                               "python_executable_sha256": registry._sha(service.test.paths["native_python"])}}
        registry.atomic_json(folder / "robotwin-native.json", native)
    else:
        observation = registry.bounded_json(folder / "robotwin-observation.json")
        actions = np.zeros((50, 14), dtype="<f4")
        report = {"schema": "robotwin-pi05-forward.v1", "identity_sha256": identity,
                  "metadata": {"profile": io.PROFILE, "identity_sha256": identity, "prediction_horizon": 50,
                               "action_width": 14, "model_ready": False, "source_revision": binding["source_revision"],
                               "runtime_packages": binding["runtime_packages"], "python_version": binding["python_version"],
                               "config": binding["config"]},
                  "forward": {"identity_sha256": identity, "index": 1, "real_model_forward": True,
                              "observation_sha256": observation["observation_sha256"],
                              "actions_sha256": hashlib.sha256(actions.tobytes()).hexdigest(),
                              "rng_before": {"implementation": "threefry2x32", "key_data": [0, 0]},
                              "rng_after": {"implementation": "threefry2x32", "key_data": [1, 2]}},
                  "shape": [50, 14], "finite": True, "actions": actions.tolist(),
                  "model_ready": False, "native_control_verified": False}
        registry.atomic_json(folder / "robotwin-forward.json", report)


def ready(service):
    model = service.submit("isolated qualification contract test")
    return service.execute(model["id"])


def test_missing_configuration_stays_blocked_without_process(service, monkeypatch):
    service.manager.config = lambda: {}
    monkeypatch.setattr(qualification, "SupervisedProcess", lambda *a, **k: pytest.fail("GET spawned process"))
    assert service.catalog()["status"] == "BLOCKED"
    model = service.submit()
    assert model["status"] == "BLOCKED"
    assert not service.test.capacity.claims


def test_missing_binding_is_not_installed(service):
    service.test.paths["binding_path"].unlink()
    assert service.catalog()["status"] == "NOT_INSTALLED"
    assert service.submit()["status"] == "BLOCKED"


def test_only_fixed_bilateral_family_is_registered_and_leased(service):
    model = ready(service)
    assert model["status"] == "READY"
    assert model["algorithm"] == "pi05-libero"
    assert model["model_kind"] == "vision_language_action"
    assert model["execution_profile"] == io.PROFILE
    assert service.test.capacity.claims == [("robotwin_model_validation", model["id"], "gpu")]
    assert service.test.capacity.lease.released == ["completed"]
    assert [command[3] for command in service.test.calls] == [
        "local_platform.robotwin_execution.policy", "local_platform.robotwin_execution.model_registry",
        "local_platform.robotwin_execution.policy", "local_platform.robotwin_execution.policy"]
    assert model["native_control_verified"] is False
    proof = registry.bounded_json(model["qualification_path"])
    assert proof["benchmark_score"] is None
    assert service.models.model(model["id"])["manifest_sha256"] == model["manifest_sha256"]
    returned = service.binding(model["id"])
    assert returned["model_id"] == model["id"]
    assert returned["binding"] == service.test.binding
    assert returned["model_python"] == service.test.config["model_python"]


def test_duplicate_submission_does_not_start_second_validation(service):
    first = service.submit()
    assert service.submit()["id"] == first["id"]
    assert service.queue.qsize() == 1


@pytest.mark.parametrize("mutation", ["weights", "binding", "proof", "evidence", "configuration", "missing"])
def test_ready_read_blocks_drift_without_subprocess_or_full_weight_hash(service, monkeypatch, mutation):
    model = ready(service)
    if mutation == "weights":
        service.test.weights.write_bytes(b"changed")
    elif mutation == "binding":
        service.test.paths["binding_path"].write_text("{}")
    elif mutation == "proof":
        Path(model["qualification_path"]).write_text("{}")
    elif mutation == "evidence":
        (service._folder(model["id"]) / "robotwin-forward.json").write_text("{}")
    elif mutation == "configuration":
        service.test.config["model_python"] += "-changed"
    else:
        service.test.weights.unlink()
    monkeypatch.setattr(registry, "_runtime_identity", lambda *_: pytest.fail("GET probed runtime"))
    monkeypatch.setattr(policy, "validate_pi05_binding", lambda *_: pytest.fail("GET fully hashed weights"))
    monkeypatch.setattr(qualification, "SupervisedProcess", lambda *a, **k: pytest.fail("GET spawned subprocess"))
    current = service.model(model["id"])
    assert current["status"] == "BLOCKED"
    assert current["qualified_status"] == "READY"
    assert service.models.model(model["id"])["status"] == "READY"  # Immutable historical acceptance.
    with pytest.raises(HTTPException) as error:
        service.binding(model["id"])
    assert error.value.status_code == 409


@pytest.mark.parametrize("change", ["identity", "synthetic", "observation", "shape", "digest", "rng", "metadata"])
def test_forged_or_invalid_forward_never_grants_qualification(service, monkeypatch, change):
    def corrupt(identifier, command, *rest):
        stage(service, identifier, command)
        if "forward" not in command:
            return
        path = service._folder(identifier) / "robotwin-forward.json"
        report = registry.bounded_json(path)
        if change == "identity": report["identity_sha256"] = "0" * 64
        if change == "synthetic": report["forward"]["real_model_forward"] = False
        if change == "observation": report["forward"]["observation_sha256"] = "0" * 64
        if change == "shape": report["actions"] = [[0.0] * 7] * 50
        if change == "digest": report["forward"]["actions_sha256"] = "0" * 64
        if change == "rng": report["forward"]["rng_after"] = report["forward"]["rng_before"]
        if change == "metadata": report["metadata"]["runtime_packages"] = {}
        registry.atomic_json(path, report)
    monkeypatch.setattr(service, "_run", corrupt)
    model = service.submit()
    with pytest.raises(ValueError):
        service.execute(model["id"])
    assert service.model(model["id"])["status"] == "BLOCKED"
    assert service.test.capacity.lease.released == ["failed"]
    assert not (service._folder(model["id"]) / "robotwin-qualification.json").exists()


def test_runtime_binary_mismatch_fails_before_native_process(service):
    binding = service.test.binding
    binding["python_executable_sha256"] = "0" * 64
    registry.atomic_json(service.test.paths["binding_path"], binding)
    model = service.submit()
    with pytest.raises(ValueError, match="Python entrypoint"):
        service.execute(model["id"])
    assert not service.test.calls


def test_runtime_change_during_qualification_blocks_ready(service, monkeypatch):
    original = registry._runtime_identity
    calls = []
    def runtime(python):
        result = original(python)
        calls.append(python)
        if len(calls) > 2:
            result["python_version"] = "changed"
        return result
    monkeypatch.setattr(registry, "_runtime_identity", runtime)
    model = service.submit()
    with pytest.raises(ValueError, match="Runtime identity changed"):
        service.execute(model["id"])
    assert service.model(model["id"])["status"] == "BLOCKED"


def test_input_change_during_qualification_blocks_ready(service, monkeypatch):
    def mutate(identifier, command, *rest):
        stage(service, identifier, command)
        if "forward" in command:
            service.test.weights.write_bytes(b"concurrent input edit")
    monkeypatch.setattr(service, "_run", mutate)
    model = service.submit()
    with pytest.raises(ValueError, match="inputs changed"):
        service.execute(model["id"])
    assert service.test.capacity.lease.released == ["failed"]


def test_cancelled_queue_does_not_claim_gpu(service):
    model = service.submit()
    assert service.cancel(model["id"])["validation_stage"] == "cancelled"
    service.execute(model["id"])
    assert service.test.capacity.claims == []


def test_restart_never_replays_interrupted_validation(service):
    model = service.submit()
    service.start()
    service.close()
    assert service.model(model["id"])["status"] == "BLOCKED"
    assert service.model(model["id"])["validation_stage"] == "interrupted"
    assert service.test.calls == []


def test_native_capture_failure_cannot_reach_model_forward(service, monkeypatch):
    def fail(identifier, command, *rest):
        raise RuntimeError("native GPU process failed")
    monkeypatch.setattr(service, "_run", fail)
    model = service.submit()
    with pytest.raises(RuntimeError, match="native GPU"):
        service.execute(model["id"])
    assert service.model(model["id"])["status"] == "BLOCKED"
    assert service.test.capacity.lease.released == ["failed"]


def test_public_submit_has_no_report_or_command_input(service):
    with pytest.raises(TypeError):
        service.submit(command=["injected"])
    with pytest.raises(TypeError):
        service.submit(report={"real_model_forward": True})


def test_native_source_can_use_server_runtime_setting(service):
    config = dict(service.test.config)
    robotwin_asset_fixtures_source = config.pop("native_source")
    service.manager.config = lambda: {"robotwin_execution": config, "runtimes": {"robotwin": {"source": robotwin_asset_fixtures_source}}}
    assert service._config()["native_source"] == robotwin_asset_fixtures_source


def test_capture_rejects_more_than_three_native_candidates(tmp_path, monkeypatch, robotwin_asset_fixtures_source):
    monkeypatch.setattr("local_platform.native.allocated_resources.configure_worker", lambda renderer: None)
    from local_platform.robotwin_execution import native
    seeds, closed = [], []
    class InvalidNative:
        def __init__(self, *args): pass
        def expert(self, seed, slot):
            seeds.append(seed)
            return {"plan_success": False, "check_success": False, "error": None, "cleanup_error": None}
        def close(self): closed.append(True)
    monkeypatch.setattr(native, "NativeRoboTwin", InvalidNative)
    with pytest.raises(ValueError, match="three-candidate"):
        registry._capture(robotwin_asset_fixtures_source, tmp_path / "observation.json", tmp_path / "report.json")
    assert seeds == [100000, 100001, 100002]
    assert closed == [True]
    assert not (tmp_path / "report.json").exists()


def test_native_runtime_provenance_mismatch_blocks_forward(service, monkeypatch):
    def corrupt(identifier, command, *rest):
        stage(service, identifier, command)
        if "capture" in command:
            path = service._folder(identifier) / "robotwin-native.json"
            value = registry.bounded_json(path)
            value["identity"]["source_path"] += "-other"
            registry.atomic_json(path, value)
    monkeypatch.setattr(service, "_run", corrupt)
    model = service.submit()
    with pytest.raises(ValueError, match="native observation provenance"):
        service.execute(model["id"])
    assert not any("forward" in cmd for cmd in service.test.calls)


def test_fenced_execution_cannot_publish_ready(service, monkeypatch):
    def fence(identifier, command, *rest):
        stage(service, identifier, command)
        if "forward" in command:
            service.test.capacity.lease.current = False
    monkeypatch.setattr(service, "_run", fence)
    model = service.submit()
    with pytest.raises(RuntimeError, match="fenced"):
        service.execute(model["id"])
    assert service.models.model(model["id"])["status"] != "READY"
    assert model["id"] in service._pending_execution_cleanup
    service.test.capacity.lease.current = True
    service.close()


def test_controlled_process_inherits_capacity_descriptors_and_is_reaped(service, tmp_path, monkeypatch):
    captured = {}
    class Process:
        returncode = 0
        stdout = None
        def poll(self): return 0
    def popen(command, **kwargs):
        captured.update(command=command, **kwargs)
        return Process()
    monkeypatch.setattr(qualification, "SupervisedProcess", popen)
    service.compute_lock.owner_pass_fds = (17,)
    service.test.capacity.lease.pass_fds = (19,)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1,2")
    environment = registry.process_environment({})
    with (tmp_path / "process.log").open("w") as log:
        registry.RoboTwinModelRegistry._run(service, "a" * 16, [sys.executable, "fixed-cli"],
            service.test.capacity.lease, float("inf"), lambda: False, log, environment)
    assert captured["pass_fds"] == (17, 19)
    assert captured["start_new_session"] is True
    assert captured["env"]["HF_HUB_OFFLINE"] == "1"
    assert captured["env"]["PYTHONPATH"] == str(registry.ROOT)
    assert captured["env"]["CUDA_VISIBLE_DEVICES"] == "GPU-allocated"
    assert captured["env"]["OMP_NUM_THREADS"] == "2"
    assert len(service.test.terminated) == 1
    assert not service.processes


def test_qualification_stage_reaps_detached_helper_before_returning(tmp_path, execution_capacity):
    import threading
    import time
    from local_platform.worker_resources import reap_process

    directory = tmp_path / 'qualification-models'
    identifier = 'a' * 16
    folder = directory / 'models' / identifier
    folder.mkdir(parents=True)
    models = SimpleNamespace(directory=directory, lock=threading.RLock(), terminate=reap_process)
    manager = SimpleNamespace(models=models, compute_lock=execution_capacity)
    controller = qualification.NativeModelRegistry(manager)
    marker = folder / 'helper.pid'
    command = [sys.executable, '-c',
        "import subprocess,sys; from pathlib import Path; "
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)'], "
        "start_new_session=True,close_fds=True); Path(sys.argv[1]).write_text(str(p.pid))", str(marker)]
    with execution_capacity.claim('qualification-test', identifier, mode='cpu_shared') as lease:
        with (folder / 'worker.log').open('w') as log:
            controller._run(identifier, command, lease, time.monotonic() + 10, lambda: False, log)
        assert marker.is_file()
        assert not Path('/proc/' + marker.read_text()).exists()
        assert not controller.processes
        assert execution_capacity.snapshot()['active_count'] == 1
    assert execution_capacity.snapshot()['active_count'] == 0


def test_timed_out_process_remains_owned_until_finally_reaps(service, tmp_path, monkeypatch):
    class Process:
        returncode = None
        stdout = None
        def poll(self): return None
    process = Process()
    monkeypatch.setattr(qualification, "SupervisedProcess", lambda *a, **k: process)
    with (tmp_path / "process.log").open("w") as log:
        with pytest.raises(RuntimeError, match="wall-clock"):
            registry.RoboTwinModelRegistry._run(service, "a" * 16, [sys.executable, "fixed-cli"],
                service.test.capacity.lease, 0, lambda: False, log)
    assert service.processes["a" * 16] is process
    assert service.test.capacity.lease.released == []
    # execute() owns this finally path; exercise the same shared reaper here.
    from local_platform.native.leases import reap_execution as _reap_execution
    _reap_execution(service.models, service.processes, service._pending_execution_cleanup,
                    "a" * 16, process, service.test.capacity.lease, "failed")
    assert service.test.terminated == [process]
    assert service.test.capacity.lease.released == ["failed"]


def test_cancel_ready_model_preserves_qualification(service):
    accepted = ready(service)
    cancelled = service.cancel(accepted["id"])
    assert cancelled == accepted
    assert service.model(accepted["id"])["status"] == "READY"


@pytest.mark.parametrize("other", [
    {"algorithm": "pi05-libero", "execution_profile": "libero-raw-two-camera-v1"},
    {"algorithm": "groot17-libero10", "execution_profile": io.PROFILE},
])
def test_registry_filters_algorithm_and_profile_for_catalog_submit_recovery_and_close(service, other):
    model = service.submit()
    foreign = dict(other, id="e" * 16, status="VALIDATING", model_kind="vision_language_action")
    service.models._save("models", foreign)  # Newest row shares only half the identity.
    assert service.catalog()["id"] == model["id"]
    assert service.submit()["id"] == model["id"]
    with pytest.raises(HTTPException) as failure:
        service.cancel(foreign["id"])
    assert failure.value.status_code == 409
    service.start()
    service.close()
    assert service.model(model["id"])["validation_stage"] == "interrupted"
    assert service.models.model(foreign["id"]) == foreign
    assert not service.test.calls


def test_failed_descendant_cleanup_keeps_qualification_lease_until_close_retry(service, monkeypatch):
    model = service.submit()
    process = SimpleNamespace(stdout=None)
    cleanup_complete = False

    def fail_stage(identifier, command, *args):
        service.processes[identifier] = process
        raise RuntimeError("synthetic forward failure")

    def terminate(child):
        assert child is process
        assert service.test.capacity.lease.released == []
        if not cleanup_complete:
            raise RuntimeError("synthetic descendant remains active")

    monkeypatch.setattr(service, "_run", fail_stage)
    monkeypatch.setattr(service.models, "terminate", terminate)
    with pytest.raises(RuntimeError, match="descendant remains active"):
        service.execute(model["id"])
    assert service.model(model["id"])["status"] == "BLOCKED"
    assert service.processes[model["id"]] is process
    assert model["id"] in service._pending_execution_cleanup
    with pytest.raises(RuntimeError, match="descendant remains active"):
        service.close()
    assert service.test.capacity.lease.released == []
    cleanup_complete = True
    service.close()
    assert service.test.capacity.lease.released == ["failed"]
    assert not service.processes and not service._pending_execution_cleanup


def test_allocated_gpu_is_shared_across_stages_but_not_frozen(service, monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1,2")
    environments = []

    def run(identifier, command, lease, deadline, cancelled, log, environment):
        environments.append(environment["CUDA_VISIBLE_DEVICES"])
        stage(service, identifier, command)

    monkeypatch.setattr(service, "_run", run)
    model = ready(service)
    assert model["status"] == "READY"
    assert environments == ["GPU-allocated"] * 4
    assert "cuda_device" not in service.binding(model["id"])
    request = registry.bounded_json(service._folder(model["id"]) / "robotwin-request.json")
    assert "cuda_device" not in request["config"]
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "GPU-another-host")
    assert service.model(model["id"])["status"] == "READY"


@pytest.mark.parametrize("device", [-1, 0, True, "0", "0,1", None])
def test_invalid_gpu_setting_never_queues_qualification(service, device):
    service.test.config["cuda_device"] = device
    model = service.submit()
    assert model["status"] == "BLOCKED"
    assert "cuda_device" in model["error"]
    assert service.queue.empty()


@pytest.mark.parametrize('field', ['LD_LIBRARY_PATH'])
def test_renderer_environment_drift_revokes_current_qualification(service, monkeypatch, field):
    model = ready(service)
    monkeypatch.setenv(field, 'changed-after-qualification')
    current = service.model(model['id'])
    assert current['status'] == 'BLOCKED'
    assert 'renderer environment changed' in current['error']
    assert service.models.model(model['id'])['status'] == 'READY'
