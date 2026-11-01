"""Control-plane fixtures exercise leases without loading any model or trainer."""
import io
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from local_platform import model_control as model_module
from local_platform import training_job_worker as worker_module
from local_platform.execution_capacity import ExecutionCapacity
from local_platform.model_control import ModelControl, atomic_json, bounded_json, digest
from local_platform.vla import control as vla_module


CONFIG = dict(name="capacity-only training fixture", iterations=1, population=2,
              episodes_per_candidate=1, seed=42, max_wall_seconds=30, max_env_steps=1000)


class FinishedProcess:
    returncode = 0

    def __init__(self):
        self.stdout = io.StringIO("")
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        self.terminated = True


def wait_until(predicate):
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError("execution did not reach the expected boundary")


@pytest.fixture
def registry(tmp_path):
    capacity = ExecutionCapacity(tmp_path, cpu_slots=2).start()
    terminated = []

    def terminate(process):
        process.terminate()
        terminated.append(process)

    models = ModelControl(tmp_path, terminate, capacity)
    try:
        yield models, capacity, terminated
    finally:
        models.stop.set()
        models.pretrained.stop.set()
        models.db.close()
        capacity.close()


def queue_fixture(models, kind, monkeypatch):
    identifier = kind + "-fixture"
    if kind == "training":
        job = dict(CONFIG, id=identifier, status="queued", progress=0, logs=[], error=None, model_id=None,
                   execution_binding={"runtime": {"python": "unit-fixture"}})
        models._save("training_jobs", job)
        monkeypatch.setattr(model_module, "verify_training_binding", lambda _: None)
        monkeypatch.setattr(model_module, "validate_training_artifacts", lambda *_: None)
        return identifier, models.execute, models.cancel
    model = dict(id=identifier, algorithm="pi05-libero", status="VALIDATING", validation_stage="queued",
                 model_kind="vision_language_action", runtime={"python": "unit-fixture"}, error=None,
                 validation=None, manifest_sha256="manifest", weights_sha256="weights",
                 observation_fixture_sha256="observation", fixture_metadata_sha256="metadata")
    models._save("models", model)
    (models.directory / "models" / identifier).mkdir(parents=True)
    monkeypatch.setattr(vla_module, "runtime_identity", lambda _: model["runtime"])
    return identifier, models.pretrained.execute, models.pretrained.cancel


def install_finished_workers(models, monkeypatch, on_validation=None):
    launches = []

    def popen(argv, **kwargs):
        process = FinishedProcess()
        launches.append((argv, kwargs, process))
        if "local_platform.training_job_worker" in argv:
            folder = Path(argv[argv.index("--output-dir") + 1])
            atomic_json(folder / "training.json", {"unit_fixture": True})
            (folder / "weights.safetensors").write_bytes(b"unit transport bytes; not model weights")
        else:
            folder = Path(argv[argv.index("--output") + 1]).parent
            model = models.model(folder.name)
            report = {key: model[key] for key in ("manifest_sha256", "weights_sha256",
                      "observation_fixture_sha256", "fixture_metadata_sha256")}
            report.update(valid=True, model_kind="vision_language_action", execution_horizon=1, prediction_horizon=1)
            atomic_json(folder / "validation.json", report)
        return process

    def validate(argv, **kwargs):
        folder = Path(argv[argv.index("--output") + 1]).parent
        manifest = bounded_json(folder / "manifest.json")
        atomic_json(folder / "validation.json", dict(valid=True, weights_sha256=manifest["weights_sha256"],
                                                     manifest_sha256=digest(manifest)))
        if on_validation:
            on_validation(kwargs)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(model_module.subprocess, "Popen", popen)
    monkeypatch.setattr(model_module.subprocess, "run", validate)
    return launches


@pytest.mark.parametrize("kind", ["model_validation", "training"])
def test_waiting_cancellation_never_starts_worker(registry, monkeypatch, kind):
    models, capacity, _ = registry
    identifier, execute, cancel = queue_fixture(models, kind, monkeypatch)
    blocker = capacity.claim("evaluation", "active", mode="cpu_shared")
    launches = install_finished_workers(models, monkeypatch)
    errors = []

    def run():
        try:
            execute(identifier)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        wait_until(lambda: bool(capacity.snapshot()["waiting"]))
        cancel(identifier)
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert not errors and not launches
        assert not capacity.snapshot()["waiting"]
        assert not (models.directory / "training" / identifier).exists()
    finally:
        blocker.release("completed")
        thread.join(timeout=3)


@pytest.mark.parametrize("kind", ["model_validation", "training"])
def test_exclusive_worker_inherits_owner_and_holds_lease_through_cleanup(registry, monkeypatch, kind):
    models, capacity, terminated = registry
    identifier, execute, _ = queue_fixture(models, kind, monkeypatch)
    observed = []

    def validate_boundary(kwargs):
        active = capacity.snapshot()["active"]
        assert len(active) == 1 and active[0]["scope"] == "training"
        assert set(capacity.owner_pass_fds).issubset(kwargs["pass_fds"])
        observed.append("registered")

    launches = install_finished_workers(models, monkeypatch, validate_boundary)
    terminate = models.terminate

    def cleanup(process):
        active = capacity.snapshot()["active"]
        assert len(active) == 1 and active[0]["run_id"] == identifier
        assert active[0]["mode"] == "exclusive"
        assert capacity.claim("evaluation", "during-cleanup", mode="cpu_shared", timeout=0) is None
        observed.append("cleanup")
        terminate(process)

    models.terminate = cleanup
    blocker = capacity.claim("evaluation", "active", mode="cpu_shared")
    errors = []

    def run():
        try:
            execute(identifier)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        wait_until(lambda: bool(capacity.snapshot()["waiting"]))
        assert not launches
        blocker.release("completed")
        thread.join(timeout=3)
        assert not thread.is_alive() and not errors
        assert len(launches) == len(terminated) == 1
        assert set(capacity.owner_pass_fds).issubset(launches[0][1]["pass_fds"])
        assert len(launches[0][1]["pass_fds"]) == 2
        if kind == "training":
            assert json.loads(launches[0][1]["env"]["SIM_PLATFORM_EXECUTION_PASS_FDS"]) == list(launches[0][1]["pass_fds"])
            assert models.training(identifier)["status"] == "succeeded"
            assert observed == ["registered", "cleanup"]
        else:
            assert models.model(identifier)["status"] == "READY"
            assert observed == ["cleanup"]
        assert not capacity.snapshot()["active"]
        assert not models.processes and not models.pretrained.processes
    finally:
        blocker.release("completed")
        thread.join(timeout=3)


@pytest.mark.parametrize("kind", ["model_validation", "training"])
def test_lost_fence_cannot_publish_or_overwrite_recovery_and_still_reaps(registry, monkeypatch, kind):
    models, capacity, terminated = registry
    identifier, execute, _ = queue_fixture(models, kind, monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    replacement = None
    old_release_calls = []
    original_release = capacity._release

    def released(lease, outcome):
        old_release_calls.append((lease.run_id, outcome))
        return original_release(lease, outcome)

    monkeypatch.setattr(capacity, "_release", released)
    original_read = model_module.bounded_json

    def lose_owner(path, *args, **kwargs):
        nonlocal replacement
        value = original_read(path, *args, **kwargs)
        # Fence changes after a successful worker report, immediately before
        # publication. A successor's state must not be overwritten as failure.
        if Path(path).name == "validation.json" and replacement is None:
            capacity.close()
            replacement = ExecutionCapacity(models.directory).start()
        return value

    monkeypatch.setattr(model_module, "bounded_json", lose_owner)
    monkeypatch.setattr(vla_module, "bounded_json", lose_owner)
    try:
        with pytest.raises(RuntimeError, match="own execution capacity"):
            execute(identifier)
        assert len(launches) == len(terminated) == 1
        assert old_release_calls == [(identifier, "failed")]
        control = models if kind == "training" else models.pretrained
        assert control.processes[identifier].terminated
        assert identifier in control._pending_execution_cleanup
        if kind == "training":
            assert models.training(identifier)["status"] == "running"
            assert [m["status"] for m in models.list()] == ["VALIDATING"]
        else:
            assert models.model(identifier)["status"] == "VALIDATING"
        assert not replacement.snapshot()["active"]
    finally:
        if replacement:
            replacement.close()


@pytest.mark.parametrize("kind", ["model_validation", "training"])
def test_launch_failure_releases_capacity_and_records_failure(registry, monkeypatch, kind):
    models, capacity, _ = registry
    identifier, execute, _ = queue_fixture(models, kind, monkeypatch)

    def fail(*args, **kwargs):
        raise OSError("fixture launch failed")

    monkeypatch.setattr(model_module.subprocess, "Popen", fail)
    with pytest.raises(OSError, match="fixture launch failed"):
        execute(identifier)
    assert not capacity.snapshot()["active"]
    assert not models.processes and not models.pretrained.processes
    if kind == "training":
        assert models.training(identifier)["status"] == "failed"
    else:
        assert models.model(identifier)["status"] == "REJECTED"


def test_standalone_baseline_registration_claims_validation_capacity(registry, monkeypatch):
    models, capacity, _ = registry
    observed = []

    def boundary(kwargs):
        active = capacity.snapshot()["active"]
        assert len(active) == 1 and active[0]["scope"] == "model_validation"
        assert set(capacity.owner_pass_fds).issubset(kwargs["pass_fds"])
        observed.append(active[0]["run_id"])

    install_finished_workers(models, monkeypatch, boundary)
    model = models.register("unit-only", b"not model weights")
    assert model["status"] == "READY" and observed == [model["id"]]
    assert not capacity.snapshot()["active"]


def test_legacy_thread_lock_still_serializes_direct_validation(tmp_path, monkeypatch):
    lock = threading.Lock()
    models = ModelControl(tmp_path, lambda process: process.terminate(), lock)
    identifier, execute, _ = queue_fixture(models, "model_validation", monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    try:
        execute(identifier)
        assert models.model(identifier)["status"] == "READY"
        assert launches[0][1]["pass_fds"] == ()
        assert lock.acquire(timeout=0)
        lock.release()
    finally:
        models.db.close()


@pytest.mark.parametrize("raw", ["null", "{}", "[true]", "[1]", "[-1]", "[3,3]", "[99999999999999999999999999999]", "not-json"])
def test_legacy_worker_rejects_malformed_inherited_fds(monkeypatch, raw):
    monkeypatch.setenv("SIM_PLATFORM_EXECUTION_PASS_FDS", raw)
    with pytest.raises(ValueError, match="Invalid inherited"):
        worker_module.inherited_execution_fds()


def test_legacy_worker_accepts_absent_metadata_and_rejects_closed_fd(tmp_path, monkeypatch):
    monkeypatch.delenv("SIM_PLATFORM_EXECUTION_PASS_FDS", raising=False)
    assert worker_module.inherited_execution_fds() == ()
    with (tmp_path / "fd").open("w") as stream:
        descriptor = stream.fileno()
        monkeypatch.setenv("SIM_PLATFORM_EXECUTION_PASS_FDS", json.dumps([descriptor]))
        assert worker_module.inherited_execution_fds() == (descriptor,)
    with pytest.raises(ValueError, match="Invalid inherited"):
        worker_module.inherited_execution_fds()


def test_legacy_supervisor_passes_capacity_descriptor_to_both_children(tmp_path, monkeypatch):
    config = dict(CONFIG, id="training-fd-contract")
    atomic_json(tmp_path / "config.json", config)
    atomic_json(tmp_path / "ready-private.json", {"endpoint": "127.0.0.1:10000"})
    capacity = ExecutionCapacity(tmp_path).start()
    lease = capacity.claim("training", config["id"])
    calls = []
    monkeypatch.setenv("SIM_PLATFORM_EXECUTION_PASS_FDS", json.dumps(lease.pass_fds))
    monkeypatch.setattr(worker_module.ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(prctl=lambda *args: 0))
    monkeypatch.setattr(worker_module.sys, "argv", ["worker", "--config", str(tmp_path / "config.json"), "--output-dir", str(tmp_path)])

    def popen(argv, **kwargs):
        calls.append((argv, kwargs))
        return FinishedProcess()

    monkeypatch.setattr(worker_module.subprocess, "Popen", popen)
    try:
        assert worker_module.main() == 0
        assert len(calls) == 2
        assert all(call[1]["pass_fds"] == lease.pass_fds for call in calls)
        assert [call[0][3] for call in calls] == ["local_platform.training_env", "local_platform.trainer"]
    finally:
        lease.release("completed")
        capacity.close()


@pytest.mark.parametrize("kind", ["model_validation", "training"])
def test_dispatch_acquires_once_and_releases_execution_lease(registry, monkeypatch, kind):
    models, capacity, _ = registry
    identifier, _, _ = queue_fixture(models, kind, monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    control = models if kind == "training" else models.pretrained
    control.queue.put(identifier)
    control.queue.put(None)
    thread = threading.Thread(target=control.dispatch)
    thread.start()
    thread.join(timeout=3)
    assert not thread.is_alive()
    assert len(launches) == 1
    assert not capacity.snapshot()["active"]
    assert not capacity.snapshot()["waiting"]


def test_legacy_supervisor_rejects_closed_descriptor_before_child_start(tmp_path, monkeypatch):
    atomic_json(tmp_path / "config.json", dict(CONFIG, id="invalid-fd"))
    with (tmp_path / "closed").open("w") as stream:
        descriptor = stream.fileno()
    monkeypatch.setenv("SIM_PLATFORM_EXECUTION_PASS_FDS", json.dumps([descriptor]))
    monkeypatch.setattr(worker_module.ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(prctl=lambda *args: 0))
    monkeypatch.setattr(worker_module.sys, "argv", ["worker", "--config", str(tmp_path / "config.json"), "--output-dir", str(tmp_path)])
    monkeypatch.setattr(worker_module.subprocess, "Popen", lambda *args, **kwargs: pytest.fail("invalid descriptor launched a child"))
    with pytest.raises(ValueError, match="Invalid inherited"):
        worker_module.main()


@pytest.mark.parametrize("kind", ["model_validation", "training"])
def test_failed_reaping_keeps_capacity_until_shutdown_retry(registry, monkeypatch, kind):
    models, capacity, _ = registry
    identifier, execute, _ = queue_fixture(models, kind, monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    terminate = models.terminate
    attempts = []

    def retryable_terminate(process):
        attempts.append(process)
        if len(attempts) == 1:
            raise RuntimeError("fixture cleanup is not yet complete")
        terminate(process)

    models.terminate = retryable_terminate
    with pytest.raises(RuntimeError, match="cleanup is not yet complete"):
        execute(identifier)
    control = models if kind == "training" else models.pretrained
    assert identifier in control.processes
    assert identifier in control._pending_execution_cleanup
    assert capacity.claim("evaluation", "must-wait", timeout=0) is None
    models.close()
    assert len(launches) == 1 and len(attempts) >= 2
    assert not capacity.snapshot()["active"]
    assert not control.processes and not control._pending_execution_cleanup


def test_preserved_native_baseline_worker_completes_with_inherited_capacity(registry):
    from local_platform.server import Manager

    models, capacity, _ = registry
    models.terminate = Manager.terminate
    job = models.submit_training(dict(CONFIG, iterations=6, population=12, max_env_steps=50000))
    models.execute(job["id"])
    completed = models.training(job["id"])
    assert completed["status"] == "succeeded"
    assert models.model(completed["model_id"])["status"] == "READY"
    assert not capacity.snapshot()["active"]
    assert not models.processes and not models._pending_execution_cleanup
