"""Linux fake subprocess/lease tests; no GPU or model/native acceptance."""
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import textwrap
import time

import pytest

from local_platform import native_processes as worker


def wait_for(predicate, timeout=8):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            raise AssertionError("Synthetic process test exceeded its wait bound")
        time.sleep(.02)


@pytest.mark.parametrize("gap", [False, True])
def test_killed_outer_worker_stops_child_and_preserves_lease_until_exit(tmp_path, gap):
    child = tmp_path / "synthetic_model.py"
    child.write_text(textwrap.dedent('''
        import argparse
        from pathlib import Path
        from local_platform.robotwin_execution import policy, io
        parser = argparse.ArgumentParser()
        parser.add_argument('--marker')
        parser.add_argument('--parent-pid', type=int)
        parser.add_argument('--startup-gate-fd', type=int)
        args = parser.parse_args()
        policy.await_startup_gate(args.startup_gate_fd, args.parent_pid)
        Path(args.marker).write_text('synthetic backend initialized; no model loaded')
        class Fake:
            identity_sha256 = 'a' * 64
            metadata = {'profile':io.PROFILE,'prediction_horizon':50,'action_width':14,'synthetic_worker':True}
        policy.serve(Fake)
    '''))
    outer = tmp_path / "synthetic_outer.py"
    outer.write_text(textwrap.dedent('''
        import fcntl, json, os, sys, time
        from pathlib import Path
        from local_platform.robotwin_execution import policy
        root = Path(sys.argv[1])
        gap = sys.argv[2] == 'True'
        lease = (root / 'capacity.lock').open('a+b')
        fcntl.flock(lease.fileno(), fcntl.LOCK_EX)
        gates = []
        def starting(gate):
            gates.append(gate)
            (root / 'processes.json').write_text(json.dumps({'schema':'robotwin-owned-processes.v1',
                'processes':[], 'pending_gates':gates}))
        def started(identity):
            (root / 'before-registry.json').write_text(json.dumps(identity))
            if gap:
                time.sleep(60)  # Parent can die before durable process registration.
            (root / 'processes.json').write_text(json.dumps({'schema':'robotwin-owned-processes.v1',
                'processes':[identity], 'pending_gates':gates}))
        with policy.JsonPolicyProcess([sys.executable, '-u', str(root / 'synthetic_model.py'),
             '--marker', str(root / 'model-initialized')], 'a'*64, pass_fds=(lease.fileno(),),
             process_started=started, process_starting=starting, bind_parent=True, allow_synthetic=True):
            (root / 'ready').write_text('ready')
            time.sleep(60)
    '''))
    project = str(Path(__file__).resolve().parents[1])
    env = dict(os.environ, PYTHONPATH=project, PYTHONDONTWRITEBYTECODE="1")
    process = subprocess.Popen([sys.executable, str(outer), str(tmp_path), str(gap)],
                               env=env, start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    identity = None
    try:
        wait_for(lambda: (tmp_path / ("before-registry.json" if gap else "ready")).exists())
        identity = json.loads((tmp_path / "before-registry.json").read_text())
        with (tmp_path / "capacity.lock").open("a+b") as probe:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.kill(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
            result = worker.reap_owned_processes(tmp_path / "processes.json")
            wait_for(lambda: not worker._live_group(identity))
            fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert result["reaped"] and result["registered"]
        assert (tmp_path / "model-initialized").exists() is not gap
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)
        if identity and worker._live_group(identity):
            os.killpg(identity["pgrp"], signal.SIGKILL)
        process.stdout.close()
        process.stderr.close()


def test_supervisor_reaps_group_descendant_after_leader_exit(tmp_path):
    pid_file = tmp_path / "child.pid"
    script = "import os,time,sys; p=os.fork(); open(sys.argv[1],'w').write(str(p)) if p else time.sleep(60); time.sleep(.2) if p else None"
    process = subprocess.Popen([sys.executable, "-c", script, str(pid_file)], start_new_session=True)
    identity = worker.process_identity(process.pid)
    path = tmp_path / "processes.json"
    path.write_text(json.dumps({"schema": "robotwin-owned-processes.v1", "processes": [identity]}))
    try:
        wait_for(pid_file.exists)
        process.wait(timeout=5)
        assert worker._live_group(identity)
        assert worker.reap_owned_processes(path)["reaped"]
        assert not worker._live_group(identity)
    finally:
        if worker._live_group(identity):
            os.killpg(identity["pgrp"], signal.SIGKILL)
        process.wait(timeout=5)


def test_reaper_refuses_reused_process_identity(tmp_path):
    identity = worker.process_identity(os.getpid())
    identity["start_ticks"] -= 1
    with pytest.raises(RuntimeError, match="reused"):
        worker._live_group(identity)
