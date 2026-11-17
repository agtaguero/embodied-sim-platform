"""Control-plane fixtures exercise leases without loading checkpoint weights."""
import io
from pathlib import Path
import threading
import time
import pytest
from local_platform.models import control as model_module
from local_platform.execution_capacity import ExecutionCapacity, gpu
from local_platform.models.control import ModelControl
from local_platform.native.serde import atomic_json
from local_platform.vla import control as vla_module

class FinishedProcess:
    returncode = 0

    def __init__(self):
        self.stdout = io.StringIO('')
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
        time.sleep(0.01)
    raise AssertionError('execution did not reach the expected boundary')

@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(gpu, 'discover', lambda: [dict(index=0, uuid='GPU-00000000-0000-0000-0000-000000000001',
                         name='unit GPU', memory_total_mib=24000, memory_free_mib=22000)])
    capacity = ExecutionCapacity(tmp_path, cpu_slots=2).start()
    terminated = []

    def terminate(process):
        process.terminate()
        terminated.append(process)
    models = ModelControl(tmp_path, terminate, capacity)
    try:
        yield (models, capacity, terminated)
    finally:
        models.pretrained.stop.set()
        models.db.close()
        capacity.close()

def queue_fixture(models, algorithm, monkeypatch):
    identifier = algorithm + '-fixture'
    model = dict(id=identifier, algorithm=algorithm, status='VALIDATING', validation_stage='queued', model_kind='vision_language_action', runtime={'python': 'unit-fixture'}, error=None, validation=None, manifest_sha256='manifest', weights_sha256='weights', observation_fixture_sha256='observation', fixture_metadata_sha256='metadata')
    models._save('models', model)
    (models.directory / 'models' / identifier).mkdir(parents=True)
    monkeypatch.setattr(vla_module, 'runtime_identity', lambda _: model['runtime'])
    return (identifier, models.pretrained.execute, models.pretrained.cancel)

def install_finished_workers(models, monkeypatch):
    launches = []

    def popen(argv, **kwargs):
        process = FinishedProcess()
        launches.append((argv, kwargs, process))
        folder = Path(argv[argv.index('--output') + 1]).parent
        model = models.model(folder.name)
        report = {key: model[key] for key in ('manifest_sha256', 'weights_sha256', 'observation_fixture_sha256', 'fixture_metadata_sha256')}
        report.update(valid=True, model_kind='vision_language_action', execution_horizon=1, prediction_horizon=1)
        atomic_json(folder / 'validation.json', report)
        return process
    monkeypatch.setattr(vla_module, 'SupervisedProcess', popen)
    return launches


def test_vla_ready_requires_cleanup_receipt_before_publishing(registry, monkeypatch):
    models, capacity, _ = registry
    identifier, execute, _ = queue_fixture(models, 'pi05-libero', monkeypatch)
    install_finished_workers(models, monkeypatch)

    def missing_receipt(self, timeout=None):
        raise RuntimeError('Cleanup receipt missing')

    monkeypatch.setattr(FinishedProcess, 'wait', missing_receipt)
    with pytest.raises(RuntimeError, match='Cleanup receipt missing'):
        execute(identifier)
    assert models.model(identifier)['status'] == 'REJECTED'
    assert not capacity.snapshot()['active']

@pytest.mark.parametrize('algorithm', ['pi05-libero', 'groot17-libero10', 'oft-libero10'])
def test_waiting_cancellation_never_starts_worker(registry, monkeypatch, algorithm):
    (models, capacity, _) = registry
    (identifier, execute, cancel) = queue_fixture(models, algorithm, monkeypatch)
    blocker = capacity.claim('evaluation', 'active', mode='gpu')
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
        wait_until(lambda : bool(capacity.snapshot()['waiting']))
        cancel(identifier)
        thread.join(timeout=3)
        assert not thread.is_alive()
        assert not errors and (not launches)
        assert not capacity.snapshot()['waiting']
    finally:
        blocker.release('completed')
        thread.join(timeout=3)

@pytest.mark.parametrize('algorithm', ['pi05-libero', 'groot17-libero10', 'oft-libero10'])
def test_gpu_worker_inherits_owner_and_holds_lease_through_cleanup(registry, monkeypatch, algorithm):
    (models, capacity, terminated) = registry
    (identifier, execute, _) = queue_fixture(models, algorithm, monkeypatch)
    observed = []
    launches = install_finished_workers(models, monkeypatch)
    terminate = models.terminate

    def cleanup(process):
        active = capacity.snapshot()['active']
        assert len(active) == 1 and active[0]['run_id'] == identifier
        assert active[0]['mode'] == 'gpu'
        assert capacity.claim('evaluation', 'during-cleanup', mode='gpu', timeout=0) is None
        observed.append('cleanup')
        terminate(process)
    models.terminate = cleanup
    blocker = capacity.claim('evaluation', 'active', mode='gpu')
    errors = []

    def run():
        try:
            execute(identifier)
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        wait_until(lambda : bool(capacity.snapshot()['waiting']))
        assert not launches
        blocker.release('completed')
        thread.join(timeout=3)
        assert not thread.is_alive() and (not errors)
        assert len(launches) == len(terminated) == 1
        assert set(capacity.owner_pass_fds).issubset(launches[0][1]['pass_fds'])
        assert len(launches[0][1]['pass_fds']) == 2
        assert models.model(identifier)['status'] == 'READY'
        assert observed == ['cleanup']
        assert not capacity.snapshot()['active']
        assert not models.pretrained.processes
    finally:
        blocker.release('completed')
        thread.join(timeout=3)

@pytest.mark.parametrize('algorithm', ['pi05-libero', 'groot17-libero10', 'oft-libero10'])
def test_lost_fence_cannot_publish_or_overwrite_recovery_and_still_reaps(registry, monkeypatch, algorithm):
    (models, capacity, terminated) = registry
    (identifier, execute, _) = queue_fixture(models, algorithm, monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    replacement = None
    old_release_calls = []
    original_release = capacity._release

    def released(lease, outcome):
        old_release_calls.append((lease.run_id, outcome))
        return original_release(lease, outcome)
    monkeypatch.setattr(capacity, '_release', released)
    original_read = model_module.bounded_json

    def lose_owner(path, *args, **kwargs):
        nonlocal replacement
        value = original_read(path, *args, **kwargs)
        if Path(path).name == 'validation.json' and replacement is None:
            capacity.close()
            replacement = ExecutionCapacity(models.directory).start()
        return value
    monkeypatch.setattr(model_module, 'bounded_json', lose_owner)
    monkeypatch.setattr(vla_module, 'bounded_json', lose_owner)
    try:
        with pytest.raises(RuntimeError, match='own execution capacity'):
            execute(identifier)
        assert len(launches) == len(terminated) == 1
        assert old_release_calls == [(identifier, 'failed')]
        control = models.pretrained
        assert control.processes[identifier].terminated
        assert identifier in control._pending_execution_cleanup
        assert models.model(identifier)['status'] == 'VALIDATING'
        assert not replacement.snapshot()['active']
    finally:
        if replacement:
            replacement.close()

@pytest.mark.parametrize('algorithm', ['pi05-libero', 'groot17-libero10', 'oft-libero10'])
def test_launch_failure_releases_capacity_and_records_failure(registry, monkeypatch, algorithm):
    (models, capacity, _) = registry
    (identifier, execute, _) = queue_fixture(models, algorithm, monkeypatch)

    def fail(*args, **kwargs):
        raise OSError('fixture launch failed')
    monkeypatch.setattr(vla_module, 'SupervisedProcess', fail)
    with pytest.raises(OSError, match='fixture launch failed'):
        execute(identifier)
    assert not capacity.snapshot()['active']
    assert not models.pretrained.processes
    assert models.model(identifier)['status'] == 'REJECTED'

def test_thread_lock_cannot_bypass_execution_capacity(tmp_path, monkeypatch):
    lock = threading.Lock()
    models = ModelControl(tmp_path, lambda process: process.terminate(), lock)
    (identifier, execute, _) = queue_fixture(models, 'pi05-libero', monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    try:
        with pytest.raises(AttributeError, match='claim'):
            execute(identifier)
        assert launches == []
        assert models.model(identifier)['status'] == 'REJECTED'
        assert lock.acquire(timeout=0)
        lock.release()
    finally:
        models.db.close()

@pytest.mark.parametrize('algorithm', ['pi05-libero', 'groot17-libero10', 'oft-libero10'])
def test_dispatch_acquires_once_and_releases_execution_lease(registry, monkeypatch, algorithm):
    (models, capacity, _) = registry
    (identifier, _, _) = queue_fixture(models, algorithm, monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    control = models.pretrained
    control.start()
    try:
        control.queue.put(identifier)
        wait_until(lambda: models.model(identifier)['status'] == 'READY')
    finally:
        control.close()
    assert not control.thread.is_alive()
    assert len(launches) == 1
    assert not capacity.snapshot()['active']
    assert not capacity.snapshot()['waiting']

@pytest.mark.parametrize('algorithm', ['pi05-libero', 'groot17-libero10', 'oft-libero10'])
def test_failed_reaping_keeps_capacity_until_shutdown_retry(registry, monkeypatch, algorithm):
    (models, capacity, _) = registry
    (identifier, execute, _) = queue_fixture(models, algorithm, monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    terminate = models.terminate
    attempts = []

    def retryable_terminate(process):
        attempts.append(process)
        if len(attempts) == 1:
            raise RuntimeError('fixture cleanup is not yet complete')
        terminate(process)
    models.terminate = retryable_terminate
    with pytest.raises(RuntimeError, match='cleanup is not yet complete'):
        execute(identifier)
    control = models.pretrained
    assert identifier in control.processes
    assert identifier in control._pending_execution_cleanup
    assert capacity.claim('evaluation', 'must-wait', timeout=0) is None
    models.close()
    assert len(launches) == 1 and len(attempts) >= 2
    assert not capacity.snapshot()['active']
    assert not control.processes and (not control._pending_execution_cleanup)


@pytest.mark.parametrize("algorithm", ["pi05-libero", "groot17-libero10", "oft-libero10"])
@pytest.mark.parametrize("boundary", ["before_publication", "after_publication"])
def test_validation_cancellation_and_ready_publication_share_barrier(registry, monkeypatch, algorithm, boundary):
    models, capacity, _ = registry
    identifier, execute, cancel = queue_fixture(models, algorithm, monkeypatch)
    install_finished_workers(models, monkeypatch)
    original = vla_module.bounded_json

    def at_report(path, *args, **kwargs):
        report = original(path, *args, **kwargs)
        if Path(path).name == "validation.json" and boundary == "before_publication":
            assert cancel(identifier)["status"] == "REJECTED"
        return report

    monkeypatch.setattr(vla_module, "bounded_json", at_report)
    execute(identifier)
    expected = "REJECTED" if boundary == "before_publication" else "READY"
    assert models.model(identifier)["status"] == expected
    assert cancel(identifier)["status"] == expected
    assert not capacity.snapshot()["active"]
    assert not models.pretrained.processes


@pytest.mark.parametrize("algorithm", ["pi05-libero", "groot17-libero10", "oft-libero10"])
@pytest.mark.parametrize("boundary", ["before_launch", "before_publication"])
def test_changed_validation_runtime_cannot_publish(registry, monkeypatch, algorithm, boundary):
    models, capacity, _ = registry
    identifier, execute, _ = queue_fixture(models, algorithm, monkeypatch)
    launches = install_finished_workers(models, monkeypatch)
    runtime = models.model(identifier)["runtime"]
    calls = []

    def identity(_):
        calls.append(True)
        return {"python": "changed"} if boundary == "before_launch" or len(calls) > 1 else runtime

    monkeypatch.setattr(vla_module, "runtime_identity", identity)
    with pytest.raises(RuntimeError, match="改变"):
        execute(identifier)
    assert len(launches) == (0 if boundary == "before_launch" else 1)
    assert models.model(identifier)["status"] == "REJECTED"
    assert not capacity.snapshot()["active"]
    assert not models.pretrained.processes


@pytest.mark.parametrize("algorithm", ["pi05-libero", "groot17-libero10", "oft-libero10"])
@pytest.mark.parametrize("field,value", [
    ("manifest_sha256", "changed"), ("weights_sha256", "changed"),
    ("observation_fixture_sha256", "changed"), ("fixture_metadata_sha256", "changed"),
    ("execution_horizon", 2), ("valid", False), ("model_kind", "removed-model"),
])
def test_forward_report_must_match_frozen_identity(registry, monkeypatch, algorithm, field, value):
    models, capacity, _ = registry
    identifier, execute, _ = queue_fixture(models, algorithm, monkeypatch)
    install_finished_workers(models, monkeypatch)
    original = vla_module.bounded_json

    def corrupt_report(path, *args, **kwargs):
        report = original(path, *args, **kwargs)
        if Path(path).name == "validation.json":
            report[field] = value
        return report

    monkeypatch.setattr(vla_module, "bounded_json", corrupt_report)
    with pytest.raises(RuntimeError, match="冻结模型身份"):
        execute(identifier)
    assert models.model(identifier)["status"] == "REJECTED"
    assert not capacity.snapshot()["active"]
    assert not models.pretrained.processes
