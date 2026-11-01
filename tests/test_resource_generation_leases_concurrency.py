"""Real flock/subprocess lifetime tests; no native Panda execution evidence."""
from array import array
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from queue import Queue
import socket
import subprocess
import sys
import threading

from fastapi import HTTPException
import pytest

from local_platform.asset_inspection.service import STAGING_OWNER, encoded
from local_platform.resource_generation.leases import ResourceInputLeases
from test_resource_generation_bindings import plan, setup


def report(bindings, job_id):
    with bindings.repo.lock:
        row = bindings.repo.db.execute("SELECT document FROM asset_inspections WHERE id=?", ("rgin-" + job_id,)).fetchone()
    return json.loads(row[0])


def pinned(bindings, job_id):
    with bindings.repo.lock:
        return bindings.repo.db.execute("SELECT 1 FROM resource_external_references WHERE owner_kind=? AND owner_id=?",
            ("asset_inspection", "rgin-" + job_id)).fetchone() is not None


def recover(setup):
    service, _, _, _, _, tasks, *_ = setup
    return ResourceInputLeases(tasks, service.manager.directory)


def waiting_worker(pass_fds):
    return subprocess.Popen([sys.executable, "-c",
        "import sys; print('ready', flush=True); sys.stdin.buffer.read(1)"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=pass_fds)


def stop_worker(worker):
    if worker.poll() is None:
        worker.terminate()
    worker.communicate(timeout=10)


def test_two_threads_and_workers_hold_distinct_inputs_and_exit_independently(setup):
    _, bindings, *_ = setup
    p = plan(setup)
    barrier, ready = threading.Barrier(3), Queue()
    releases = {name: threading.Event() for name in ("gen-parallel-a", "gen-parallel-b")}
    failures = Queue()

    def execute(job_id):
        worker = None
        try:
            barrier.wait(timeout=10)
            with bindings.leases.prepare(p, job_id) as lease:
                worker = waiting_worker(lease["pass_fds"])
                assert worker.stdout.readline() == b"ready\n"
                ready.put((job_id, lease, worker.pid))
                assert releases[job_id].wait(timeout=15)
                worker.communicate(b"x", timeout=10)
                assert worker.returncode == 0
        except BaseException as exc:
            failures.put(exc)
        finally:
            if worker is not None:
                stop_worker(worker)

    threads = {name: threading.Thread(target=execute, args=(name,)) for name in releases}
    try:
        for thread in threads.values():
            thread.start()
        barrier.wait(timeout=10)
        live = {name: (lease, pid) for name, lease, pid in (ready.get(timeout=10), ready.get(timeout=10))}
        first, second = (live[name][0] for name in releases)
        assert first["directory"] != second["directory"]
        assert first["pass_fds"] != second["pass_fds"]
        locks = []
        for name, (lease, pid) in live.items():
            fd = lease["pass_fds"][0]
            locks.append(os.readlink(f"/proc/{pid}/fd/{fd}"))
            assert locks[-1].endswith(ResourceInputLeases._lock_name(name))
            inherited_locks = {path.resolve().name for path in Path(f"/proc/{pid}/fd").iterdir()
                if path.resolve().name.startswith("job-")}
            assert inherited_locks == {ResourceInputLeases._lock_name(name)}
            for item in p["resource_binding"]["files"]:
                target = Path(lease["directory"]) / item["path"]
                assert hashlib.sha256(target.read_bytes()).hexdigest() == item["sha256"]
                assert not target.stat().st_mode & 0o222
        assert len(set(locks)) == 2
        recover(setup)
        assert all(report(bindings, name)["status"] == "running" for name in releases)
        releases["gen-parallel-a"].set()
        threads["gen-parallel-a"].join(timeout=10)
        assert not threads["gen-parallel-a"].is_alive()
        assert not Path(first["directory"]).parent.exists()
        assert Path(second["directory"]).exists()
        assert not pinned(bindings, "gen-parallel-a")
        assert pinned(bindings, "gen-parallel-b")
    finally:
        for event in releases.values():
            event.set()
        for thread in threads.values():
            thread.join(timeout=20)
    assert failures.empty(), list(failures.queue)
    assert not Path(second["directory"]).parent.exists()
    assert not pinned(bindings, "gen-parallel-b")


def test_live_child_blocks_cleanup_after_parent_context_exits(setup):
    _, bindings, *_ = setup
    p, worker = plan(setup), None
    try:
        with pytest.raises(HTTPException, match="无法安全清理"):
            with bindings.leases.prepare(p, "gen-unreaped") as lease:
                worker = waiting_worker(lease["pass_fds"])
                assert worker.stdout.readline() == b"ready\n"
        directory = Path(lease["directory"])
        assert directory.exists() and pinned(bindings, "gen-unreaped")
        recover(setup)
        assert directory.exists()
        with bindings.leases.prepare(p, "gen-unrelated") as independent:
            assert Path(independent["directory"]).exists()
            assert directory.exists()
    finally:
        if worker is not None:
            stop_worker(worker)
    recover(setup)
    assert not directory.parent.exists()
    assert not pinned(bindings, "gen-unreaped")
    assert report(bindings, "gen-unreaped")["staging_cleanup"]["status"] == "completed"


def test_server_crash_retains_inherited_worker_lock_until_worker_exits(setup, tmp_path):
    _, bindings, *_ = setup
    p = plan(setup)
    plan_path = tmp_path / "crash-plan.json"
    plan_path.write_bytes(encoded(p))
    channel, remote = socket.socketpair()
    script = """
import array, json, os, socket, sys
from pathlib import Path
from local_platform.resources import ResourceService
from local_platform.resource_files.service import ResourceFileService
from local_platform.composed_tasks.service import ComposedTaskService
from local_platform.resource_generation.leases import ResourceInputLeases
root = Path(sys.argv[1])
resources = ResourceService(root)
files = ResourceFileService(resources, root)
tasks = ComposedTaskService(files, root)
channel = socket.socket(fileno=int(sys.argv[3]))
with ResourceInputLeases(tasks, root).prepare(json.loads(Path(sys.argv[2]).read_text()), 'gen-crash') as lease:
    channel.sendmsg([lease['directory'].encode()], [(socket.SOL_SOCKET, socket.SCM_RIGHTS, array.array('i', lease['pass_fds']))])
    channel.recv(1)
    os._exit(0)
"""
    server = subprocess.Popen([sys.executable, "-c", script, str(tmp_path), str(plan_path), str(remote.fileno())],
        pass_fds=(remote.fileno(),), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    remote.close()
    worker, transferred_fd = None, None
    try:
        channel.settimeout(10)
        data, controls, _, _ = channel.recvmsg(4096, socket.CMSG_SPACE(array("i").itemsize))
        descriptors = array("i")
        descriptors.frombytes(controls[0][2])
        assert len(descriptors) == 1
        transferred_fd = descriptors[0]
        directory = Path(data.decode())
        # Transfer only this job's open description to a subprocess we can reap.
        # The owning server then dies without executing its context's cleanup.
        worker = waiting_worker((transferred_fd,))
        assert worker.stdout.readline() == b"ready\n"
        os.close(transferred_fd)
        transferred_fd = None
        channel.sendall(b"x")
        _, error = server.communicate(timeout=10)
        assert server.returncode == 0, error.decode()
        recover(setup)
        assert report(bindings, "gen-crash")["status"] == "running"
        assert directory.exists() and pinned(bindings, "gen-crash")
        with bindings.leases.prepare(p, "gen-after-crash"):
            assert directory.exists()
    finally:
        channel.close()
        if transferred_fd is not None:
            os.close(transferred_fd)
        if server.poll() is None:
            server.kill()
        server.communicate(timeout=10)
        if worker is not None:
            stop_worker(worker)
    recover(setup)
    assert not directory.parent.exists()
    assert report(bindings, "gen-crash")["status"] == "interrupted"
    assert not pinned(bindings, "gen-crash")


def test_duplicate_job_id_is_rejected_during_and_after_lease(setup):
    _, bindings, *_ = setup
    p = plan(setup)
    with bindings.leases.prepare(p, "gen-duplicate") as lease:
        for leases in (bindings.leases, recover(setup)):
            with pytest.raises(HTTPException, match="不可重复进入"):
                with leases.prepare(p, "gen-duplicate"):
                    pytest.fail("duplicate job entered")
        assert Path(lease["directory"]).exists()
    with pytest.raises(HTTPException, match="不可重复进入"):
        with bindings.leases.prepare(p, "gen-duplicate"):
            pytest.fail("completed job ID reused")


def test_management_gate_alone_cannot_cleanup_live_job(setup):
    _, bindings, *_ = setup
    with bindings.leases.prepare(plan(setup), "gen-no-cleanup-bypass") as lease:
        with bindings.leases._gate():
            with pytest.raises(RuntimeError, match="independently acquired lock"):
                bindings.leases._cleanup_staging(report(bindings, "gen-no-cleanup-bypass"))
        assert Path(lease["directory"]).exists()


@pytest.mark.parametrize("job_id", ["../outside", "/absolute", "a/b", ".", "", "a" * 129])
def test_job_id_cannot_escape_input_root(setup, job_id):
    with pytest.raises(HTTPException, match="单一路径"):
        with setup[1].leases.prepare(plan(setup), job_id):
            pytest.fail("unsafe job ID entered")


@pytest.mark.parametrize("path", ["../outside", "/absolute", "a/../../outside", "a//b", "a/./b", "a\\b"])
def test_binding_path_cannot_escape_input_root(setup, path):
    p = deepcopy(plan(setup))
    p["resource_binding"]["files"][0]["path"] = path
    with pytest.raises(HTTPException, match="越出暂存目录"):
        with setup[1].leases.prepare(p, "gen-invalid-file"):
            pytest.fail("unsafe input path entered")


def test_changed_owner_is_retained_without_blocking_other_job(setup):
    _, bindings, *_ = setup
    p = plan(setup)
    with pytest.raises(HTTPException, match="无法安全清理"):
        with bindings.leases.prepare(p, "gen-changed-owner") as lease:
            marker = Path(lease["directory"]).parent / STAGING_OWNER
            original = marker.read_bytes()
            marker.write_text("{}")
    assert marker.exists() and pinned(bindings, "gen-changed-owner")
    with bindings.leases.prepare(p, "gen-healthy"):
        assert marker.exists()
    assert report(bindings, "gen-changed-owner")["staging_cleanup"]["status"] == "retained"
    marker.write_bytes(original)
    recover(setup)
    assert not marker.parent.exists()
    assert not pinned(bindings, "gen-changed-owner")


def test_changed_lock_identity_cannot_authorize_recovery(setup):
    _, bindings, *_ = setup
    p = plan(setup)
    worker = None
    try:
        with pytest.raises(HTTPException):
            with bindings.leases.prepare(p, "gen-changed-lock") as lease:
                worker = waiting_worker(lease["pass_fds"])
                assert worker.stdout.readline() == b"ready\n"
        saved = report(bindings, "gen-changed-lock")
        changed = deepcopy(saved)
        changed["input_lease"]["inode"] += 1
        with bindings.repo.transaction():
            bindings.repo.db.execute("UPDATE asset_inspections SET document=? WHERE id=?", (encoded(changed).decode(), changed["id"]))
        recover(setup)
        current = report(bindings, "gen-changed-lock")
        assert "lock identity changed" in current["staging_cleanup"]["diagnosis"]
        assert Path(lease["directory"]).exists() and pinned(bindings, "gen-changed-lock")
    finally:
        if worker is not None:
            stop_worker(worker)
    with bindings.repo.transaction():
        bindings.repo.db.execute("UPDATE asset_inspections SET document=? WHERE id=?", (encoded(saved).decode(), saved["id"]))
    recover(setup)
    assert not Path(lease["directory"]).parent.exists()
