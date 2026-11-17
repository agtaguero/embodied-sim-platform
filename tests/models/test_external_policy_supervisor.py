"""Crash-safe supervisor ownership: bounded CPU-only child trees and receipts."""
import copy
import fcntl
import os
from pathlib import Path
import subprocess
import signal
import sys
import uuid

import pytest

from local_platform.external_policy.host import ControlFailure, SessionHost
from local_platform.external_policy import ExternalControlClient, ExternalControlError
from local_platform.external_policy.processes import RECEIPT_SCHEMA, SUPERVISION_SCHEMA, cleanup_binding
from local_platform.external_policy.protocol import digest, private_directory, read_private, session_request, write_private
from tests.models.test_external_policy_sessions import AUTH_ENV, ROOT, config_for, host_config, process_running, until
from tests.models.test_external_policy_sessions import helper_reaper as helper_reaper


def pending_record(phase='start_authorized'):
    request = session_request(config_for('http://127.0.0.1:1'))
    return {'id': uuid.uuid4().hex, 'state': 'STARTING', 'request': request,
            'request_sha256': digest(request), 'host_epoch': uuid.uuid4().hex, 'ready': None,
            'supervision': {'schema': SUPERVISION_SCHEMA, 'nonce': uuid.uuid4().hex, 'phase': phase}}


@pytest.mark.parametrize('fault', ['missing', 'corrupt', 'nonce', 'host_epoch', 'session_id', 'request_sha256'])
def test_authorized_recovery_requires_exact_receipt_across_repeated_restarts(tmp_path, monkeypatch, fault):
    monkeypatch.setenv(AUTH_ENV, 'private-supervisor-test-access-token')
    directory = private_directory(tmp_path / 'host')
    record = pending_record()
    write_private(directory / ('session-' + record['id'] + '.json'), record)
    receipt_path = directory / (record['id'] + '.cleanup.json')
    receipt = {'schema': RECEIPT_SCHEMA, 'identity': cleanup_binding(record), 'cleanup_complete': True}
    # The supervisor got as far as its worker config, so a worker may exist:
    # only its exact receipt can confirm cleanup.
    write_private(directory / (record['id'] + '.worker-config.json'), {'session_id': record['id']})
    if fault not in {'missing', 'corrupt'}:
        wrong = copy.deepcopy(receipt)
        wrong['identity'][fault] = 'wrong-binding'
        write_private(receipt_path, wrong)
    elif fault == 'corrupt':
        receipt_path.write_text('{')
        receipt_path.chmod(0o600)
    for _ in range(2):
        host = SessionHost(host_config(directory))
        try:
            assert host.query(record['id'])['closing'] is True
            assert host.create(record['id'], record['request'])['state'] == 'STARTING'
            with pytest.raises(ControlFailure) as error:
                host.delete(record['id'])
            assert error.value.status == 503
            with pytest.raises(RuntimeError, match='cleanup has not been confirmed'):
                host.close()
            assert not host.guard.closed
        finally:
            # This fixture has never spawned a child; emulate process exit
            # without manufacturing a cleanup receipt for the next host.
            host.stopped.set()
            host.sweeper.join(timeout=3)
            host.guard.close()
    write_private(receipt_path, receipt)
    host = SessionHost(host_config(directory))
    assert host.query(record['id'])['state'] == 'FAILED'
    host.close()


def test_prepared_recovery_needs_a_free_inherited_start_lock(tmp_path, monkeypatch):
    monkeypatch.setenv(AUTH_ENV, 'private-supervisor-test-access-token')
    directory = private_directory(tmp_path / 'host')
    record = pending_record('prepared')
    write_private(directory / ('session-' + record['id'] + '.json'), record)
    with (directory / (record['id'] + '.supervisor.lock')).open('a+') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        host = SessionHost(host_config(directory))
        assert host.query(record['id'])['state'] == 'STARTING'
        assert host.query(record['id'])['closing'] is True
    assert host.query(record['id'])['state'] == 'FAILED'
    host.close()


@pytest.mark.parametrize('after_write', [False, True])
def test_authorization_write_failure_never_releases_start_gate(tmp_path, monkeypatch, after_write):
    monkeypatch.setenv(AUTH_ENV, 'private-supervisor-test-access-token')
    monkeypatch.setenv('PYTHONPATH', str(ROOT))
    marker = tmp_path / 'adapter-started.json'
    host = SessionHost(host_config(tmp_path / 'host', environment_report=str(marker)))
    original = host._save

    def failed_authorization(record):
        if record.get('supervision', {}).get('phase') == 'start_authorized':
            if after_write:
                original(record)
            raise OSError('injected authorization persistence failure')
        original(record)

    monkeypatch.setattr(host, '_save', failed_authorization)
    identifier = uuid.uuid4().hex
    try:
        host.create(identifier, session_request(config_for('http://127.0.0.1:1')))
        until(lambda: host.query(identifier)['state'] == 'FAILED')
        assert not marker.exists() and not host.processes
    finally:
        monkeypatch.setattr(host, '_save', original)
        host.close()


def test_lost_supervisor_stays_pending_across_host_restarts(request, tmp_path, monkeypatch):
    track_helper = request.getfixturevalue('helper_reaper')
    monkeypatch.setenv(AUTH_ENV, 'private-supervisor-test-access-token')
    monkeypatch.setenv('PYTHONPATH', str(ROOT))
    marker = tmp_path / 'helper.pid'
    config_path, ready_path = tmp_path / 'host.json', tmp_path / 'host-ready.json'
    config = host_config(tmp_path / 'state', helper_pid_file=str(marker), helper_new_session=True)
    processes = []

    def start():
        write_private(config_path, config)
        ready_path.unlink(missing_ok=True)
        process = subprocess.Popen([sys.executable, '-m', 'local_platform.external_policy.host',
            '--config', str(config_path), '--ready-file', str(ready_path)], cwd=ROOT,
            env=dict(os.environ), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        processes.append(process)
        until(ready_path.exists)
        ready = read_private(ready_path)
        config['port'] = int(ready['endpoint'].rsplit(':', 1)[1])
        return process, ExternalControlClient(ready['endpoint'], AUTH_ENV), ready['endpoint']

    try:
        process, control, endpoint = start()
        identifier = uuid.uuid4().hex
        request = session_request(config_for(endpoint))
        request['lease_seconds'] = 30
        control.create(identifier, request)
        until(lambda: control.query(identifier)['state'] == 'READY')
        journal = read_private(tmp_path / 'state' / ('session-' + identifier + '.json'))
        supervisor = track_helper(journal['ready']['supervisor_pid'])
        worker = track_helper(journal['ready']['pid'])
        helper = track_helper(int(marker.read_text()))
        os.kill(supervisor, signal.SIGKILL)
        until(lambda: control.query(identifier).get('closing'))
        until(lambda: not process_running(worker))
        assert Path('/proc', str(helper)).exists()
        for _ in range(2):
            process.kill()
            process.wait(timeout=3)
            process, control, _ = start()
            assert control.query(identifier)['state'] == 'STARTING'
            assert control.create(identifier, request)['closing'] is True
            with pytest.raises(ExternalControlError) as error:
                control.close(identifier)
            assert error.value.status == 503
        assert not (tmp_path / 'state' / (identifier + '.cleanup.json')).exists()
        assert Path('/proc', str(helper)).exists()
    finally:
        for process in processes:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=3)


TREE_DRIVER = r'''
import ctypes,json,os,signal,subprocess,sys,time
from pathlib import Path
from local_platform.external_policy.processes import WorkerTree, unreaped_exit
assert ctypes.CDLL(None).prctl(36,1,0,0,0)==0
signal.signal(signal.SIGCHLD,signal.SIG_DFL)
mode, marker=sys.argv[1],Path(sys.argv[2])
if mode=='threaded':
 code="""import ctypes,os,sys,threading,time
from pathlib import Path
threading.Thread(target=lambda: time.sleep(60)).start()
Path(sys.argv[1]).write_text(str(os.getpid()))
ctypes.CDLL(None).pthread_exit(None)
"""
else:
 helper="import os,signal,sys,time; from pathlib import Path; signal.signal(signal.SIGTERM,signal.SIG_IGN); Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
 code="import subprocess,sys,time; subprocess.Popen([sys.executable,'-c',sys.argv[2],sys.argv[1]],start_new_session=True); time.sleep(60)"
child=subprocess.Popen([sys.executable,'-c',code,str(marker),*([helper] if mode!='threaded' else [])],
 env=dict(os.environ),start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
tree=WorkerTree(child)
killpg,kill=os.killpg,os.kill
try:
 deadline=time.monotonic()+5
 while not marker.exists():
  assert time.monotonic()<deadline
  time.sleep(.01)
 helper_pid=int(marker.read_text())
 if mode=='threaded':
  while Path('/proc',str(child.pid),'stat').read_text().split()[2]!='Z':
   assert time.monotonic()<deadline
   time.sleep(.01)
  assert unreaped_exit(child) is None
  os.killpg=lambda *_:None
  os.kill=lambda *_:None
  try: tree.close(timeout=.05)
  except TimeoutError: pass
  else: raise AssertionError('Live native threads were reported reaped')
  assert child.returncode is None
 elif mode=='kill_failure':
  def denied(*_): raise PermissionError('injected kill failure')
  os.killpg=denied
  try: tree.close()
  except PermissionError: pass
  else: raise AssertionError('Failed kill was reported complete')
  assert not tree.group_killed and child.returncode is None
 os.killpg,os.kill=killpg,kill
 tree.close()
 assert child.returncode is not None
 try: os.waitpid(-1,os.WNOHANG)
 except ChildProcessError: pass
 else: raise AssertionError('Receipt before ECHILD')
 assert not Path('/proc',str(helper_pid)).exists()
 print(json.dumps({'mode':mode,'cleanup_complete':True,'no_children':True}))
finally:
 os.killpg,os.kill=killpg,kill
 tree.close()
'''


@pytest.mark.parametrize('mode', ['escaped_helper', 'kill_failure', 'threaded'])
def test_subreaper_requires_kernel_child_exit_before_cleanup_receipt(tmp_path, mode):
    result = subprocess.run([sys.executable, '-c', TREE_DRIVER, mode, str(tmp_path / 'helper.pid')],
        cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT)}, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    assert '"no_children": true' in result.stdout
