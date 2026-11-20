"""Real transport children test capture capacity; no simulator assets are loaded."""
import json
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from local_platform.execution_capacity import CapacityConflict, CapacityOwnershipError, ExecutionCapacity
from local_platform.generation import capture as module
from local_platform.generation.capture import CaptureService
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.runs.manager import Manager
from local_platform.native.supervised_process import SupervisedProcess


REAL_POPEN = subprocess.Popen
TRANSPORT = '''
import json, os, sys
fds = json.loads(os.environ['CAPTURE_TEST_FDS'])
for fd in fds:
    os.fstat(fd)
print(json.dumps({'ok': True, 'steps': 0, 'inherited_fds': fds}), flush=True)
for line in sys.stdin:
    operation = json.loads(line)['operation']
    if operation == 'finish':
        print(json.dumps({'ok': True, 'episode_path': None, 'quality': {'accepted': False}}), flush=True)
        break
    print(json.dumps({'ok': True, 'steps': 0}), flush=True)
'''


def wait_until(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(.02)
    raise AssertionError("capture did not reach expected boundary")


def in_thread(function):
    result, errors = [], []

    def call():
        try:
            result.append(function())
        except BaseException as exc:
            errors.append(exc)

    thread = threading.Thread(target=call)
    thread.start()
    thread.join(timeout=8)
    assert not thread.is_alive()
    if errors:
        raise errors[0]
    return result[0]


@pytest.fixture
def capture(tmp_path, monkeypatch):
    capacity = ExecutionCapacity(tmp_path, cpu_slots=2).start()
    capacity.configure(2, [])
    manager = SimpleNamespace(directory=tmp_path, compute_lock=capacity, terminate=Manager.terminate)
    recipe = {"id": "unit-capture-capacity", "task_id": "transport-only", "available": True,
              "backend_id": "mujoco", "resource_mode": "cpu_shared", "execution": {"python": sys.executable}}
    service = CaptureService(manager, None, catalog=lambda: {"items": [recipe]})
    calls = []

    def popen(argv, **kwargs):
        assert "local_platform.generation.capture_worker" in argv
        calls.append(kwargs)
        environment = dict(kwargs["env"], CAPTURE_TEST_FDS=json.dumps(kwargs["pass_fds"]))
        return SupervisedProcess([sys.executable, "-u", "-c", TRANSPORT], **{**kwargs, "env": environment})

    monkeypatch.setattr(module, "SupervisedProcess", popen)
    try:
        yield service, capacity, calls
    finally:
        service.stop.set()
        manager.terminate = Manager.terminate
        for record in service.sessions.values():
            if record.get("process") is not None:
                Manager.terminate(record["process"])
        try:
            service.close()
        except CapacityOwnershipError:
            pass  # The stale-owner fixture deliberately leaves local tracking.
        capacity.close()


def create(service):
    return service.create({"recipe_id": "unit-capture-capacity"})


@pytest.mark.parametrize("operation,status", [("finish", "rejected"), ("cancel", "cancelled")])
def test_create_and_end_on_different_threads_release_exact_lease(capture, operation, status):
    service, capacity, calls = capture
    session = in_thread(lambda: create(service))
    record = service.sessions[session["id"]]
    active = capacity.snapshot()["active"]
    assert len(active) == 1
    assert (active[0]["scope"], active[0]["run_id"], active[0]["mode"]) == ("capture", session["id"], "cpu_shared")
    assert len(calls[0]["pass_fds"]) == 2
    assert tuple(session["inherited_fds"]) == calls[0]["pass_fds"]
    assert set(capacity.owner_pass_fds).issubset(calls[0]["pass_fds"])
    result = service.command(session["id"], session["token"], operation)
    assert result["status"] == status
    assert not record["owned"] and record["execution_lease"] is None
    assert record["process"].poll() is not None
    assert not capacity.snapshot()["active"]
    saved = (record["directory"] / "session.json").read_bytes()
    # A second end cannot release an unrelated successor or rewrite the result.
    successor = capacity.claim("evaluation", "successor", timeout=0)
    in_thread(lambda: service._end(record, "failed", "late_end"))
    assert successor.assert_current()
    assert (record["directory"] / "session.json").read_bytes() == saved
    successor.release("completed")


def test_watchdog_expiry_releases_cross_thread_capture(capture):
    service, capacity, _ = capture
    session = in_thread(lambda: create(service))
    record = service.sessions[session["id"]]
    record["last_contact"] -= 9
    service.start()
    wait_until(lambda: not record["owned"])
    assert record["summary"]["status"] == "expired"
    assert record["process"].poll() is not None
    assert not capacity.snapshot()["active"]


def test_capture_rejects_busy_capacity_without_spawn(capture):
    service, capacity, calls = capture
    blocker = capacity.claim("evaluation", "cpu-active", mode="cpu_shared", cpu_slots=2)
    try:
        with pytest.raises(module.HTTPException) as caught:
            in_thread(lambda: create(service))
        assert caught.value.status_code == 409
        assert not calls and not service.sessions
        assert len(capacity.snapshot()["active"]) == 1
    finally:
        blocker.release("completed")


def test_independent_cpu_capture_sessions_share_the_pool_and_inherit_threads(capture):
    service, capacity, calls = capture
    capacity.configure(execution_cpu_slots=1, task_cpu_slots=2)
    first = create(service)
    second = create(service)
    assert capacity.snapshot()["cpu_used"] == 2
    assert {row["run_id"] for row in capacity.snapshot()["active"]} == {first["id"], second["id"]}
    for call in calls:
        assert call["env"]["CUDA_VISIBLE_DEVICES"] == ""
        assert call["env"]["OMP_NUM_THREADS"] == call["env"]["SIM_PLATFORM_CPU_THREADS"] == "1"
    with pytest.raises(module.HTTPException) as caught:
        create(service)
    assert caught.value.status_code == 409
    service.command(first["id"], first["token"], "cancel")
    assert capacity.snapshot()["cpu_used"] == 1
    service.command(second["id"], second["token"], "cancel")


def test_live_inherited_child_keeps_capacity_reserved_until_end_retry(capture):
    service, capacity, _ = capture
    session = in_thread(lambda: create(service))
    record = service.sessions[session["id"]]
    holder = REAL_POPEN([sys.executable, "-c", "import time; time.sleep(30)"],
                        pass_fds=record["execution_lease"].pass_fds, start_new_session=True)
    try:
        with pytest.raises(CapacityConflict, match="inherited worker"):
            service.command(session["id"], session["token"], "cancel")
        assert holder.poll() is None and record["process"].poll() is not None
        assert record["owned"] and record["summary"]["status"] == "running"
        assert record["execution_lease"] is not None
        assert capacity.snapshot()["active"][0]["state"] == "releasing"
        assert capacity.claim("evaluation", "cannot-overlap", timeout=0) is None
        Manager.terminate(holder)
        result = in_thread(lambda: service.command(session["id"], session["token"], "cancel"))
        assert result["status"] == "cancelled" and not record["owned"]
        assert not capacity.snapshot()["active"]
    finally:
        Manager.terminate(holder)


def test_cleanup_failure_preserves_tracking_and_close_retries(capture):
    service, capacity, _ = capture
    session = in_thread(lambda: create(service))
    record = service.sessions[session["id"]]
    original = service.manager.terminate

    def failed(process):
        raise RuntimeError("fixture reaping failed")

    service.manager.terminate = failed
    with pytest.raises(RuntimeError, match="reaping failed"):
        service.command(session["id"], session["token"], "cancel")
    assert record["owned"] and record["process"].poll() is None
    assert record["summary"]["status"] == "running"
    assert capacity.claim("evaluation", "cannot-overlap", timeout=0) is None
    service.manager.terminate = original
    in_thread(service.close)
    assert not record["owned"] and record["summary"]["status"] == "cancelled"
    assert not capacity.snapshot()["active"]


def test_cancel_reaps_detached_helper_that_closed_all_lease_fds(capture, monkeypatch):
    from pathlib import Path
    service, capacity, _ = capture
    marker = service.root / 'detached.pid'
    child = ("import os,signal,time;from pathlib import Path;"
             "signal.signal(signal.SIGTERM,signal.SIG_IGN);"
             f"Path({str(marker)!r}).write_text(str(os.getpid()));time.sleep(60)")
    prefix = (f"import subprocess,sys;subprocess.Popen([sys.executable,'-c',{child!r}],"
              "close_fds=True,start_new_session=True,stdout=subprocess.DEVNULL)\n")
    monkeypatch.setattr(sys.modules[__name__], 'TRANSPORT', prefix + TRANSPORT)
    session = create(service)
    wait_until(marker.exists)
    record = service.sessions[session['id']]
    assert service.command(session['id'], session['token'], 'cancel')['status'] == 'cancelled'
    assert not Path('/proc/' + marker.read_text()).exists()
    assert not record['owned'] and not capacity.snapshot()['active']
    assert read_json(Path(record['process'].supervision['receipt']))['cleanup_complete'] is True


def test_spawn_error_after_start_still_reaps_recorded_process(capture, monkeypatch):
    service, capacity, _ = capture
    spawn = module.SupervisedProcess

    def fail_after_start(*args, **kwargs):
        spawn(*args, **kwargs)
        raise RuntimeError('controlled post-spawn failure')

    monkeypatch.setattr(module, 'SupervisedProcess', fail_after_start)
    with pytest.raises(RuntimeError, match='post-spawn failure'):
        create(service)
    record, = service.sessions.values()
    assert record['process'] is not None and record['process'].poll() is not None
    assert not record['owned'] and record['summary']['status'] == 'failed'
    assert not capacity.snapshot()['active']


def test_watchdog_survives_reaping_failure_and_retries(capture):
    service, capacity, _ = capture
    session = in_thread(lambda: create(service))
    record = service.sessions[session["id"]]
    original = service.manager.terminate
    attempts = []

    def fail_once(process):
        attempts.append(process)
        if len(attempts) == 1:
            raise RuntimeError("retryable watchdog reaping")
        original(process)

    service.manager.terminate = fail_once
    record["last_contact"] -= 9
    service.start()
    wait_until(lambda: not record["owned"])
    assert len(attempts) >= 2 and service.thread.is_alive()
    assert record["summary"]["status"] == "expired"
    assert not capacity.snapshot()["active"]


def test_stale_owner_cannot_publish_end_or_release_successor(capture):
    service, capacity, _ = capture
    session = in_thread(lambda: create(service))
    record = service.sessions[session["id"]]
    saved = (record["directory"] / "session.json").read_bytes()
    Manager.terminate(record["process"])
    capacity.close()
    replacement = ExecutionCapacity(service.manager.directory).start()
    successor = replacement.claim("capture", session["id"])
    try:
        with pytest.raises(CapacityOwnershipError):
            service._publish(record, "must-not-be-read")
        for _ in range(2):
            with pytest.raises(CapacityOwnershipError):
                in_thread(lambda: service.command(session["id"], session["token"], "cancel"))
            assert record["owned"] and record["execution_lease"] is not None
            assert (record["directory"] / "session.json").read_bytes() == saved
            assert successor.assert_current()
    finally:
        successor.release("completed")
        replacement.close()


def test_capture_recovery_waits_for_capacity_owner(tmp_path):
    identifier = "cap-" + "a" * 32
    folder = tmp_path / "capture" / identifier
    folder.mkdir(parents=True)
    atomic_json(folder / "session.json", {"id": identifier, "status": "running"})
    output = folder / "output"
    output.mkdir()
    (output / "partial.npz").write_bytes(b"completed fixture for recovery")
    before = (folder / "session.json").read_bytes()
    capacity = ExecutionCapacity(tmp_path)
    manager = SimpleNamespace(directory=tmp_path, compute_lock=capacity)
    service = CaptureService(manager, None, catalog=lambda: {"items": []})
    try:
        assert (folder / "session.json").read_bytes() == before and output.exists()
        with pytest.raises(CapacityOwnershipError):
            service.start()
        assert (folder / "session.json").read_bytes() == before and output.exists()
        capacity.start()
        service.start()
        assert read_json(folder / "session.json")["status"] == "interrupted"
        assert not output.exists()
    finally:
        service.close()
        capacity.close()


def test_spawn_failure_releases_capture_capacity(capture, monkeypatch):
    service, capacity, _ = capture

    def fail(*args, **kwargs):
        raise OSError("fixture launch failed")

    monkeypatch.setattr(module, "SupervisedProcess", fail)
    with pytest.raises(OSError, match="fixture launch failed"):
        in_thread(lambda: create(service))
    record = next(iter(service.sessions.values()))
    assert record["summary"]["status"] == "failed" and not record["owned"]
    assert not capacity.snapshot()["active"]


def test_capture_uses_execution_budget_and_carries_all_resource_quantities(capture):
    service, capacity, calls = capture
    capacity.configure(execution_cpu_slots=2, task_cpu_slots=1)
    session = create(service)
    assert capacity.snapshot()['cpu_used'] == 2
    assert calls[0]['env']['SIM_PLATFORM_CPU_THREADS'] == '2'
    for name in ('SIM_PLATFORM_MEMORY_MIB', 'SIM_PLATFORM_EPHEMERAL_STORAGE_MIB'):
        assert int(calls[0]['env'][name]) > 0
    assert calls[0]['env']['SIM_PLATFORM_GPU_MEMORY_MIB'] == '0'
    service.command(session['id'], session['token'], 'cancel')


def test_slow_second_start_accepts_first_sessions_heartbeat(capture, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    service, capacity, _ = capture
    capacity.configure(execution_cpu_slots=1, task_cpu_slots=2)
    first = create(service)
    waiting, release = threading.Event(), threading.Event()
    receive = service._receive

    def wait_for_first_frame(record, *args, **kwargs):
        if record["summary"]["status"] == "starting":
            waiting.set()
            assert release.wait(5)
        return receive(record, *args, **kwargs)

    monkeypatch.setattr(service, "_receive", wait_for_first_frame)
    with ThreadPoolExecutor(max_workers=2) as pool:
        second = pool.submit(create, service)
        try:
            assert waiting.wait(3)
            heartbeat = pool.submit(service.command, first["id"], first["token"], "heartbeat")
            assert heartbeat.result(timeout=2)["status"] == "running"
        finally:
            release.set()
        assert second.result(timeout=3)["status"] == "running"


@pytest.mark.parametrize('operation', ['step', 'heartbeat'])
@pytest.mark.parametrize('at_final_check', [False, True], ids=['awaiting-reply', 'committing-reply'])
def test_cancel_cannot_resurrect_a_worker_reply(capture, monkeypatch, operation, at_final_check):
    from concurrent.futures import ThreadPoolExecutor
    service, _, _ = capture
    session = create(service)
    identifier, token = session['id'], session['token']
    record = service.sessions[identifier]
    arrived, blocked, resume = threading.Event(), threading.Event(), threading.Event()
    receive, check = service._receive, service._assert_current
    steps = int(operation == 'step')

    def pause():
        blocked.set()
        assert resume.wait(5)

    def worker_reply(record, **kwargs):
        result = receive(record, **kwargs)
        arrived.set()
        if not at_final_check:
            pause()
        return dict(result, steps=steps, frame_jpeg='fixture-live-frame')

    def final_check(record):
        check(record)
        if arrived.is_set() and at_final_check:
            pause()

    monkeypatch.setattr(service, '_receive', worker_reply)
    monkeypatch.setattr(service, '_assert_current', final_check)
    packet = {'sequence': 1, 'deadman': True, 'velocity_m_s': [.05, 0., 0.]} if steps else None
    with ThreadPoolExecutor(max_workers=1) as pool:
        inflight = pool.submit(service.command, identifier, token, operation, packet)
        guard = service._end_guard(record)
        try:
            assert blocked.wait(5)
            # If the reply hasn't claimed the terminal guard yet, cancel first.
            # Otherwise let the command return and cancel immediately afterward.
            if guard.acquire(blocking=False):
                try:
                    service.command(identifier, token, 'cancel')
                finally:
                    guard.release()
                    resume.set()
            else:
                resume.set()
                service.command(identifier, token, 'cancel')
            if at_final_check:
                assert inflight.result(timeout=5)['status'] == 'running'
            else:
                with pytest.raises(module.HTTPException):
                    inflight.result(timeout=5)
        finally:
            resume.set()
    cached = service.get(identifier, token)
    persisted = read_json(record['directory'] / 'session.json')
    assert persisted['status'] == cached['status'] == 'cancelled'
    assert persisted['steps'] == cached['steps'] == (steps if at_final_check else 0)
    assert 'frame_jpeg' not in cached
