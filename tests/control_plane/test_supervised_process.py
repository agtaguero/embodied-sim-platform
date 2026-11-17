"""Actual Linux descendants and leases; these are CPU lifecycle tests, not GPU acceptance."""
from contextlib import suppress
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest

from local_platform.execution_capacity import ExecutionCapacity, CapacityConflict, CapacityOwnershipError, InheritedLeaseBusy
from local_platform.native.supervised_process import SupervisedProcess, cleanup_receipt
from local_platform.worker_resources import reap_process
from tests.models.test_external_policy_sessions import helper_reaper as helper_reaper

ROOT = Path(__file__).resolve().parents[2]
ENV = {**os.environ, 'PYTHONPATH': str(ROOT), 'PYTHONDONTWRITEBYTECODE': '1'}
NATIVE = """import subprocess,sys,time
from pathlib import Path
helper=subprocess.Popen([sys.executable,'-c',
    'import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)'],
    start_new_session=True,close_fds=True)
Path(sys.argv[1]).write_text(str(helper.pid))
time.sleep(60 if sys.argv[2]=='wait' else .05)
"""


def until(condition, timeout=8):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise AssertionError('CPU supervision check did not complete')
        time.sleep(.02)


@pytest.mark.parametrize('ending', ['exit', 'cancel'])
def test_completion_reaps_detached_close_fds_helper(tmp_path, ending):
    marker = tmp_path / 'helper.pid'
    process = SupervisedProcess([sys.executable, '-c', NATIVE, str(marker), 'wait' if ending == 'cancel' else 'exit'],
        receipt_path=tmp_path / 'cleanup.json', cwd=ROOT, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        until(marker.exists)
        helper = int(marker.read_text())
        if ending == 'cancel':
            assert Path(f'/proc/{helper}').exists()
            reap_process(process)
        else:
            assert process.wait(timeout=8) == 0
        assert not Path(f'/proc/{helper}').exists()
        assert cleanup_receipt(process.supervision, process.pid)['cleanup_complete']
    finally:
        process.stop_and_reap()


def test_cancel_holds_full_lease_until_supervisor_resumes_and_reaps(tmp_path):
    capacity = ExecutionCapacity(tmp_path / 'capacity', cpu_slots=1).start()
    lease = capacity.claim('test', 'held', mode='cpu_shared')
    marker = tmp_path / 'helper.pid'
    process = SupervisedProcess([sys.executable, '-c', NATIVE, str(marker), 'wait'],
        receipt_path=tmp_path / 'cleanup.json', cwd=ROOT, env=ENV,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=lease.pass_fds)
    paused = False
    try:
        until(marker.exists)
        helper = int(marker.read_text())
        os.kill(process.pid, signal.SIGSTOP)
        paused = True
        process.request_stop()
        with pytest.raises(InheritedLeaseBusy):
            lease.release('cancelled')
        snapshot = capacity.snapshot()
        assert snapshot['active'][0]['state'] == 'releasing'
        assert snapshot['memory_used_mib'] == lease.memory_mib
        assert snapshot['ephemeral_storage_used_mib'] == lease.ephemeral_storage_mib
        assert capacity.claim('test', 'must-wait', mode='cpu_shared', timeout=0) is None
        assert Path(f'/proc/{helper}').exists()
        os.kill(process.pid, signal.SIGCONT)
        paused = False
        reap_process(process)
        assert not Path(f'/proc/{helper}').exists()
        lease.release('cancelled')
        assert capacity.snapshot()['active_count'] == 0
        replacement = capacity.claim('test', 'reclaimed', mode='cpu_shared', timeout=0)
        assert replacement is not None
        replacement.release()
    finally:
        if paused:
            os.kill(process.pid, signal.SIGCONT)
        process.stop_and_reap()
        lease.release('cancelled')
        capacity.close()


@pytest.mark.parametrize('kill_supervisor', [False, True])
def test_controller_sigkill_keeps_ownership_until_all_descendants_exit(tmp_path, request, kill_supervisor):
    reap_helper = request.getfixturevalue('helper_reaper')
    controller = """import json,os,sys,time
from pathlib import Path
from local_platform.execution_capacity import ExecutionCapacity
from local_platform.native.supervised_process import SupervisedProcess
root=Path(sys.argv[1])
capacity=ExecutionCapacity(root/'capacity',cpu_slots=1).start()
lease=capacity.claim('test','controller',mode='cpu_shared')
process=SupervisedProcess([sys.executable,'-c',sys.argv[2],str(root/'helper.pid'),'wait'],
 receipt_path=root/'cleanup.json',env=dict(os.environ),stdout=-3,stderr=-3,pass_fds=lease.pass_fds)
(root/'supervisor.json').write_text(json.dumps({'pid':process.pid,'binding':process.supervision}))
time.sleep(60)
"""
    native = ('import os; os.closerange(3,1024)\n' if kill_supervisor else '') + NATIVE
    parent = subprocess.Popen([sys.executable, '-c', controller, str(tmp_path), native], cwd=ROOT, env=ENV,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    pid, paused = None, False
    try:
        until(lambda: (tmp_path / 'supervisor.json').exists() and (tmp_path / 'helper.pid').exists())
        record = json.loads((tmp_path / 'supervisor.json').read_text())
        pid = reap_helper(record['pid'])
        helper = int((tmp_path / 'helper.pid').read_text())
        if kill_supervisor:
            worker = json.loads((tmp_path / 'cleanup.json.worker.json').read_text())['identity']['pid']
            reap_helper(worker)
            reap_helper(helper)
        os.kill(pid, signal.SIGSTOP)
        paused = True
        parent.kill()
        parent.wait(timeout=5)
        if kill_supervisor:
            os.kill(pid, signal.SIGKILL)
            paused = False
            os.waitpid(pid, 0)
            with pytest.raises(CapacityOwnershipError, match='cleanup is unconfirmed'):
                ExecutionCapacity(tmp_path / 'capacity').start()
            assert Path(f'/proc/{worker}').exists() and Path(f'/proc/{helper}').exists()
            return
        with pytest.raises(CapacityOwnershipError):
            ExecutionCapacity(tmp_path / 'capacity').start()
        assert Path(f'/proc/{helper}').exists()
        os.kill(pid, signal.SIGCONT)
        paused = False
        until(lambda: (tmp_path / 'cleanup.json').exists())
        os.waitpid(pid, 0)
        assert cleanup_receipt(record['binding'], pid)['cleanup_complete']
        assert not Path(f'/proc/{helper}').exists()
        recovered = ExecutionCapacity(tmp_path / 'capacity').start()
        try:
            assert recovered.snapshot()['active_count'] == 0
        finally:
            recovered.close()
    finally:
        if paused:
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGCONT)
        if parent.poll() is None:
            parent.kill()
        parent.wait(timeout=5)


def test_missing_receipt_cannot_release_generation_lease_after_all_fds_close(tmp_path, request):
    reap_helper = request.getfixturevalue('helper_reaper')
    from local_platform.generation_control.service import GenerationService
    capacity = ExecutionCapacity(tmp_path / 'capacity', cpu_slots=1).start()
    lease = capacity.claim('generation', 'lost-supervisor', mode='cpu_shared')
    marker = tmp_path / 'worker.pid'
    command = "import os,sys,time; os.closerange(3,1024); open(sys.argv[1],'w').write(str(os.getpid())); time.sleep(60)"
    process = SupervisedProcess([sys.executable, '-c', command, str(marker)],
        receipt_path=tmp_path / 'cleanup.json', cwd=ROOT, env=ENV,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=lease.pass_fds)
    service = GenerationService.__new__(GenerationService)
    service.manager = SimpleNamespace(terminate=reap_process)
    service.lock = threading.RLock()
    service.capacity_leases = {'lost-supervisor': lease}
    service.processes = {'lost-supervisor': process}
    service._release_capacity = lambda identifier, value, outcome: value.release(outcome)
    worker = None
    try:
        until(marker.exists)
        worker = reap_helper(int(marker.read_text()))
        os.kill(process.pid, signal.SIGKILL)
        # Reap only the supervisor; a worker with no allocation FDs still lives.
        subprocess.Popen.wait(process, timeout=5)
        with pytest.raises(FileNotFoundError):
            service._reap_capacity('lost-supervisor', process, lease, 'cancelled')
        assert capacity.snapshot()['active_count'] == 1
        assert service.capacity_leases['lost-supervisor'] is lease
        assert capacity.claim('test', 'must-not-overlap', mode='cpu_shared', timeout=0) is None
        assert Path(f'/proc/{worker}').exists()
        # The shared context-manager exit used by CPU consumers cannot bypass
        # the same proof barrier after an unrelated business/cleanup exception.
        with pytest.raises(CapacityConflict, match='cleanup proof'):
            with lease:
                raise RuntimeError('consumer cleanup failed')
        assert capacity.snapshot()['active_count'] == 1
    finally:
        # Manual failure-path teardown is not a successful supervisor receipt.
        if process.poll() is None:
            os.kill(process.pid, signal.SIGKILL)
            subprocess.Popen.wait(process, timeout=5)
        if worker:
            with suppress(ProcessLookupError):
                os.kill(worker, signal.SIGKILL)
            with suppress(ChildProcessError):
                os.waitpid(worker, 0)
        with pytest.raises(CapacityConflict, match='cleanup proof'):
            lease.release('failed')
        capacity.close()


@pytest.mark.parametrize('failure', ['starting', 'started', 'authorize'])
def test_startup_failure_before_authorization_is_reclaimable(tmp_path, monkeypatch, failure):
    import local_platform.native.supervised_process as module
    capacity = ExecutionCapacity(tmp_path / 'capacity', cpu_slots=1).start()
    lease = capacity.claim('test', 'start-failed', mode='cpu_shared')
    marker = tmp_path / 'must-not-run'
    original_write = os.write

    def fail(*_):
        raise OSError('synthetic startup failure')

    def write(fd, data):
        return fail() if data == b'1' else original_write(fd, data)

    options = {failure: fail} if failure != 'authorize' else {}
    if failure == 'authorize':
        monkeypatch.setattr(module.os, 'write', write)
    try:
        with pytest.raises(OSError, match='synthetic startup failure'):
            SupervisedProcess([sys.executable, '-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).touch()', str(marker)],
                receipt_path=tmp_path / 'cleanup.json', cwd=ROOT, env=ENV,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=lease.pass_fds, **options)
        assert not marker.exists()
        lease.release('failed')
        assert capacity.snapshot()['active_count'] == 0
    finally:
        capacity.close()


@pytest.mark.parametrize('missing', [False, True])
def test_target_start_failure_has_consistent_exit_and_cleanup_receipt(tmp_path, missing):
    command = [str(tmp_path / 'no-executable')] if missing else [sys.executable, '-c', 'raise SystemExit(7)']
    process = SupervisedProcess(command, receipt_path=tmp_path / 'cleanup.json', cwd=ROOT, env=ENV,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert process.wait(timeout=8) == (1 if missing else 7)
        assert cleanup_receipt(process.supervision, process.pid)['returncode'] == process.returncode
    finally:
        process.stop_and_reap()


def test_worker_parent_binding_targets_its_actual_supervisor(tmp_path):
    marker = tmp_path / 'parent.json'
    code = "import os,sys,json; open(sys.argv[1],'w').write(json.dumps([os.getpid(),os.getppid(),int(os.environ['SIM_PLATFORM_ASSET_PARENT_PID'])]))"
    process = SupervisedProcess([sys.executable, '-c', code, str(marker)],
        receipt_path=tmp_path / 'cleanup.json', cwd=ROOT, env=ENV,
        parent_pid_env='SIM_PLATFORM_ASSET_PARENT_PID', stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        assert process.wait(timeout=8) == 0
        assert json.loads(marker.read_text()) == [process.worker_pid, process.pid, process.pid]
    finally:
        process.stop_and_reap()


@pytest.mark.parametrize('restart', [False, True])
def test_temporary_receipts_are_durable_before_release_or_recovery(tmp_path, restart):
    from local_platform.native.processes import OwnedProcesses
    directory = tmp_path / 'capacity'
    capacity = ExecutionCapacity(directory, cpu_slots=1).start()
    lease = capacity.claim('test', 'temporary-receipts', mode='cpu_shared')
    try:
        with tempfile.TemporaryDirectory(dir=tmp_path) as scratch:
            with OwnedProcesses(Path(scratch) / 'processes.json') as owner:
                process = owner.start([sys.executable, '-c', 'pass'], cwd=ROOT, env=ENV,
                                      stdout=subprocess.DEVNULL, pass_fds=lease.pass_fds)
                assert process.wait(timeout=8) == 0
        assert not Path(process.supervision['receipt']).exists()
        # A repeated wait remains valid after the verified receipt was retired.
        process.stop_and_reap()
        if restart:
            capacity.close()
            capacity = ExecutionCapacity(directory).start()
        else:
            lease.release()
        assert capacity.snapshot()['active_count'] == 0
        capacity.close()
        # Recovery itself must durably retire the proof obligation too.
        capacity = ExecutionCapacity(directory).start()
        assert capacity.snapshot()['active_count'] == 0
    finally:
        capacity.close()


@pytest.mark.parametrize('damage', ['empty', 'missing'])
def test_new_lease_missing_journal_cannot_be_mistaken_for_legacy(tmp_path, damage):
    directory = tmp_path / 'capacity'
    capacity = ExecutionCapacity(directory, cpu_slots=1).start()
    lease = capacity.claim('test', 'damaged-journal', mode='cpu_shared')
    path = directory / 'execution-capacity-leases' / (lease.id + '.lock')
    try:
        if damage == 'empty':
            path.write_bytes(b'')
        else:
            path.unlink()
        with pytest.raises(CapacityConflict, match='cleanup proof'):
            lease.release('failed')
    finally:
        capacity.close()
    with pytest.raises(CapacityOwnershipError, match='supervision journal|cleanup is unconfirmed'):
        ExecutionCapacity(directory).start()


@pytest.mark.parametrize('explicit', [False, True])
def test_supervision_preserves_declared_overlay_and_filters_ambient_environment(tmp_path, monkeypatch, explicit):
    monkeypatch.setenv('SIM_PLATFORM_PARENT_AUTH_TOKEN', 'synthetic-secret')
    monkeypatch.setenv('UNRELATED_CONTROLLER_SETTING', 'synthetic-unrelated')
    overlay = tmp_path / 'overlay'
    (overlay / 'local_platform').mkdir(parents=True)
    (overlay / 'local_platform' / '__init__.py').write_text("MARKER = 'declared-overlay'\n")
    output = tmp_path / 'environment.json'
    code = """import json,os,sys
from pathlib import Path
data={key:os.environ.get(key) for key in ('SIM_PLATFORM_PARENT_AUTH_TOKEN','UNRELATED_CONTROLLER_SETTING','CUSTOM_RUNTIME_SETTING','PYTHONPATH')}
if sys.argv[2]=='explicit':
 import local_platform
 data['overlay']=local_platform.MARKER
Path(sys.argv[1]).write_text(json.dumps(data))
"""
    options = {'env': {'PATH': os.environ['PATH'], 'PYTHONPATH': str(overlay),
                       'CUSTOM_RUNTIME_SETTING': 'declared-value'}} if explicit else {}
    process = SupervisedProcess([sys.executable, '-c', code, str(output), 'explicit' if explicit else 'default'],
        receipt_path=tmp_path / 'cleanup.json', cwd=tmp_path, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, **options)
    try:
        assert process.wait(timeout=8) == 0
        result = json.loads(output.read_text())
        assert result['SIM_PLATFORM_PARENT_AUTH_TOKEN'] is None
        assert result['UNRELATED_CONTROLLER_SETTING'] is None
        if explicit:
            assert result['CUSTOM_RUNTIME_SETTING'] == 'declared-value'
            assert result['PYTHONPATH'] == str(overlay)
            assert result['overlay'] == 'declared-overlay'
    finally:
        process.stop_and_reap()


@pytest.mark.parametrize('discard', [True, False])
def test_discarded_receipts_still_let_the_lease_release_from_its_journal(tmp_path, discard):
    capacity = ExecutionCapacity(tmp_path / 'capacity', cpu_slots=1).start()
    lease = capacity.claim('test', 'receipt', mode='cpu_shared')
    receipt = tmp_path / 'cleanup.json'
    try:
        process = SupervisedProcess([sys.executable, '-c', 'pass'], receipt_path=receipt, cwd=ROOT, env=ENV,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=lease.pass_fds, discard_receipt=discard)
        assert process.wait(timeout=8) == 0
        assert receipt.exists() is not discard
        assert Path(str(receipt) + '.worker.json').exists() is not discard
        lease.release()
        assert capacity.snapshot()['active_count'] == 0
    finally:
        lease.release()
        capacity.close()


def test_startup_failure_is_reported_even_when_its_cleanup_is_unconfirmed(tmp_path, monkeypatch):
    from local_platform.native import supervised_process as module

    def refuse(*_):
        raise RuntimeError('Execution lease is already releasing; native startup refused')

    original_wait, created = module.SupervisedProcess.wait, []

    def unconfirmed(self, timeout=None):
        created.append(self)
        raise subprocess.TimeoutExpired('supervisor', timeout)

    monkeypatch.setattr(module, 'register_supervision', refuse)
    monkeypatch.setattr(module.SupervisedProcess, 'wait', unconfirmed)
    with pytest.raises(RuntimeError, match='already releasing') as error:
        SupervisedProcess([sys.executable, '-c', 'pass'], receipt_path=tmp_path / 'cleanup.json',
            cwd=ROOT, env=ENV, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert isinstance(error.value.__context__, subprocess.TimeoutExpired)
    [process] = created
    assert original_wait(process, timeout=10) is not None
