"""Bounded real subprocess display transport; no simulator/catalog scan runs."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import signal
import sys
import time
from types import SimpleNamespace

import pytest

from local_platform.generation_control import display
from local_platform.generation_control.service import GenerationService
from tests.generation.test_generation_display import settled, value


def context():
    return {'schema':display.SCHEMA, 'config':{'runtimes':{'sample':{'python':'relative/python','source_path':''}}},
            'runtime_root':'/normalized/runtime', 'data_root':'/not-created/data', 'code_sha256':'unit'}


PREFIX = 'import json,sys,os,time,signal\nr=json.loads(sys.stdin.buffer.read())\n'
SUCCESS = "sys.stdout.write(json.dumps({'protocol':r['protocol'],'key':r['key'],'catalog':{'schema_version':'generation-catalog.v1','items':[{'id':'child','available':True}],'coverage':[]}}))\n"


def command(monkeypatch, loader, body):
    monkeypatch.setattr(loader, '_command', lambda:[sys.executable,'-B','-c',PREFIX+body])


def load(loader):
    c=context();return loader.load(c,display.digest(c))


def wait_file(path):
    end=time.monotonic()+3
    while time.monotonic()<end:
        if path.exists():return
        time.sleep(.005)
    raise AssertionError('Dummy child never became ready')


def assert_not_running(pid):
    path=Path('/proc')/str(pid)/'stat'
    if path.exists():
        # A killed grandchild may briefly await host init's reap. No live child
        # is accepted; the directly owned Popen itself must be reaped below.
        assert path.read_text().split(') ',1)[1].split()[0]=='Z'


def capture_processes(monkeypatch):
    original=display.subprocess.Popen;processes=[]
    def popen(*args,**kwargs):
        p=original(*args,**kwargs);processes.append(p);return p
    monkeypatch.setattr(display.subprocess,'Popen',popen)
    return processes


def test_real_child_success_is_public_bound_and_reaped(tmp_path, monkeypatch):
    loader=display.CatalogProcessLoader(timeout_seconds=2)
    command(monkeypatch,loader,SUCCESS)
    processes=capture_processes(monkeypatch)
    assert load(loader)=={'schema_version':'generation-catalog.v1','items':[{'id':'child','available':True}],'coverage':[]}
    assert len(processes)==1 and processes[0].returncode==0
    loader.close()
    with pytest.raises(RuntimeError,match='closed'):load(loader)
    assert len(processes)==1


@pytest.mark.parametrize('mode', ['exit','invalid','wrongkey','private','duplicate','nan','stdout','stderr'])
def test_failed_or_unbounded_child_never_returns_catalog(tmp_path,monkeypatch,mode):
    body={
        'exit':"sys.stderr.write('unit failure');sys.exit(7)",
        'invalid':"print('not-json')",
        'wrongkey':SUCCESS.replace("r['key']","'wrong'"),
        'private':SUCCESS.replace("'available':True","'available':True,'execution':{'secret':'no'}"),
        'duplicate':"print('{\"protocol\":\"x\",\"protocol\":\"y\"}')",
        'nan':"print('{\"value\":NaN}')",
        'stdout':"os.write(1,b'x'*1000000);time.sleep(5)",
        'stderr':"os.write(2,b'x'*1000000);time.sleep(5)",
    }[mode]
    loader=display.CatalogProcessLoader(timeout_seconds=1)
    command(monkeypatch,loader,body)
    monkeypatch.setattr(display,'MAX_BYTES',1024)
    monkeypatch.setattr(display,'MAX_SCAN_STDERR',512)
    processes=capture_processes(monkeypatch)
    with pytest.raises((ValueError,RuntimeError)):load(loader)
    assert len(processes)==1 and processes[0].returncode is not None
    loader.close()


def test_timeout_terminates_and_reaps_term_ignoring_child(monkeypatch):
    loader=display.CatalogProcessLoader(timeout_seconds=.15)
    command(monkeypatch,loader,'signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)')
    monkeypatch.setattr(display,'SCAN_TERMINATE_SECONDS',.1)
    processes=capture_processes(monkeypatch)
    start=time.monotonic()
    with pytest.raises(TimeoutError):load(loader)
    assert time.monotonic()-start<2
    assert processes[0].returncode==-signal.SIGKILL
    loader.close()


@pytest.mark.parametrize('leader_success',[True,False])
def test_success_or_close_kills_metadata_grandchild_group(tmp_path,monkeypatch,leader_success):
    child_pid=tmp_path/'grandchild.pid';ready=tmp_path/'ready'
    body=("import subprocess\n"
          "p=subprocess.Popen([sys.executable,'-c','import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);time.sleep(60)'])\n"
          f"open({str(child_pid)!r},'w').write(str(p.pid))\n"
          f"open({str(ready)!r},'w').write('ready')\n" + (SUCCESS if leader_success else 'time.sleep(60)'))
    loader=display.CatalogProcessLoader(timeout_seconds=3);command(monkeypatch,loader,body)
    processes=capture_processes(monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(load,loader);wait_file(ready)
        if leader_success:assert future.result(timeout=3)['items'][0]['id']=='child'
        else:
            loader.close()
            with pytest.raises(RuntimeError,match='cancelled'):future.result(timeout=3)
    assert processes[0].returncode is not None
    assert_not_running(int(child_pid.read_text()))
    loader.close()


def test_loader_singleflight_and_concurrent_close_cannot_restart(tmp_path,monkeypatch):
    ready=tmp_path/'ready'
    loader=display.CatalogProcessLoader(timeout_seconds=3)
    command(monkeypatch,loader,f"open({str(ready)!r},'w').write('ready');time.sleep(60)")
    processes=capture_processes(monkeypatch)
    with ThreadPoolExecutor(4) as pool:
        future=pool.submit(load,loader);wait_file(ready)
        with pytest.raises(RuntimeError,match='already running'):load(loader)
        closes=[pool.submit(loader.close) for _ in range(2)]
        for f in closes:f.result(timeout=3)
        with pytest.raises(RuntimeError,match='cancelled'):future.result(timeout=3)
    with pytest.raises(RuntimeError,match='closed'):load(loader)
    assert len(processes)==1 and processes[0].returncode is not None


def test_request_limit_and_key_mismatch_never_spawn(monkeypatch):
    loader=display.CatalogProcessLoader()
    monkeypatch.setattr(display.subprocess,'Popen',lambda *a,**k:pytest.fail('Unexpected child'))
    c=context()
    with pytest.raises(ValueError,match='key'):loader.load(c,'wrong')
    c['config']['large']='x'*display.MAX_SCAN_INPUT
    with pytest.raises(ValueError,match='byte budget'):loader.load(c,display.digest(c))
    loader.close()


def test_input_pipe_not_consumed_is_deadline_bounded(monkeypatch):
    loader=display.CatalogProcessLoader(timeout_seconds=.15)
    monkeypatch.setattr(loader,'_command',lambda:[sys.executable,'-B','-c','import time;time.sleep(60)'])
    c=context();c['config']['large']='x'*40000
    processes=capture_processes(monkeypatch)
    with pytest.raises(TimeoutError):loader.load(c,display.digest(c))
    assert processes[0].returncode is not None


@pytest.mark.parametrize('root_value',[None,'relative/runtime','/absolute/symlink-runtime'])
def test_child_preserves_raw_runtime_environment_config_and_parent_cwd(tmp_path,monkeypatch,root_value):
    monkeypatch.chdir(tmp_path)
    if root_value is None:monkeypatch.delenv('SIM_PLATFORM_RUNTIME_ROOT',raising=False)
    else:monkeypatch.setenv('SIM_PLATFORM_RUNTIME_ROOT',root_value)
    monkeypatch.setenv('PYTHONOPTIMIZE','2')
    loader=display.CatalogProcessLoader(timeout_seconds=2)
    body=(f"assert os.getcwd()=={str(tmp_path)!r}\n"
          f"assert os.environ.get('SIM_PLATFORM_RUNTIME_ROOT')=={root_value!r}\n"
          "assert os.environ['PYTHONDONTWRITEBYTECODE']=='1' and 'PYTHONOPTIMIZE' not in os.environ\n"
          "assert r['context']['config']['runtimes']['sample']=={'python':'relative/python','source_path':''}\n"+SUCCESS)
    command(monkeypatch,loader,body)
    assert load(loader)['items'][0]['id']=='child';loader.close()


def worker(monkeypatch, request):
    out,err=io.BytesIO(),io.StringIO()
    monkeypatch.setattr(display.sys,'stdin',SimpleNamespace(buffer=io.BytesIO(request)))
    monkeypatch.setattr(display.sys,'stdout',SimpleNamespace(buffer=out))
    monkeypatch.setattr(display.sys,'stderr',err)
    code=display._catalog_worker()
    return code,out.getvalue(),err.getvalue()


def test_worker_exact_context_refresh_and_public_projection_only(monkeypatch):
    c=context();calls=[]
    def catalog(config,**kw):calls.append((deepcopy(config),kw));return value('worker')
    monkeypatch.setattr(display,'_native_catalog_loader',catalog)
    monkeypatch.setattr(display,'display_context',lambda cfg,data:c if cfg==c['config'] and data==c['data_root'] else {})
    code,out,err=worker(monkeypatch,display.encoded({'protocol':display.SCAN_PROTOCOL,'key':display.digest(c),'context':c}))
    assert code==0 and not err and calls==[(c['config'],{'refresh':True,'data_root':c['data_root'],'parallel_display':True})]
    assert json.loads(out)=={'protocol':display.SCAN_PROTOCOL,'key':display.digest(c),'catalog':display.projection(value('worker'))}
    assert b'execution' not in out and b'large-index' not in out
    assert not Path(c['data_root']).exists()


@pytest.mark.parametrize('mode',['oversized','badprotocol','key','context-before','context-after'])
def test_worker_rejects_invalid_or_changed_context(monkeypatch,mode):
    c=context();calls=[];contexts=[deepcopy(c),deepcopy(c)]
    if mode=='context-before':contexts[0]['data_root']='/other'
    if mode=='context-after':contexts[1]['data_root']='/other'
    def current(*args):return contexts.pop(0)
    monkeypatch.setattr(display,'display_context',current)
    monkeypatch.setattr(display,'_native_catalog_loader',lambda *a,**k:calls.append(True) or value())
    req={'protocol':display.SCAN_PROTOCOL,'key':display.digest(c),'context':c}
    if mode=='badprotocol':req['protocol']='other'
    if mode=='key':req['key']='wrong'
    raw=b'x'*(display.MAX_SCAN_INPUT+1) if mode=='oversized' else display.encoded(req)
    code,out,err=worker(monkeypatch,raw)
    assert code==1 and not out and err
    assert len(calls)==(1 if mode=='context-after' else 0)


def test_fixed_absolute_entry_and_only_native_function_object_is_isolated(tmp_path,monkeypatch, execution_capacity):
    loader=display.CatalogProcessLoader()
    assert loader._command()==[sys.executable,'-B',str(Path(display.__file__).resolve()),'--catalog-worker']
    manager=SimpleNamespace(directory=tmp_path,config=lambda:{},compute_lock=execution_capacity,terminate=lambda p:None)
    def custom(config):return value()
    custom.__name__='get_catalog'
    a=display.DisplayGenerationService(manager,lambda:value(),display_loader=custom)
    b=display.DisplayGenerationService(manager,lambda:value(),display_loader=display._native_catalog_loader)
    assert a.display._loader is custom and isinstance(b.display._loader,display.CatalogProcessLoader)
    assert display.DisplayGenerationService.create_plan is GenerationService.create_plan
    assert display.DisplayGenerationService.submit is GenerationService.submit
    assert a.catalog()==value()
    assert b._strict_reads is not None and a._strict_reads is None
    a.close();b.close();loader.close()


def test_real_catalog_entry_loads_its_checkout_without_pythonpath(tmp_path, monkeypatch):
    from local_platform.generation.catalog import recipe_definitions
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('PYTHONPATH', raising=False)
    monkeypatch.setenv('SIM_PLATFORM_RUNTIME_ROOT', str(tmp_path / 'empty-install'))
    ctx = display.display_context({}, tmp_path / 'data')
    loader = display.CatalogProcessLoader()
    try:
        result = loader.load(ctx, display.digest(ctx), recipe_indices=[0])
    finally:
        loader.close()
    assert [row['id'] for row in result['items']] == [recipe_definitions()[0][0]['id']]
    assert not result['items'][0]['available']


def test_real_child_holding_gil_does_not_stall_parent_cached_reads(tmp_path,monkeypatch):
    from datetime import datetime, timezone

    ctx = context()
    directory = tmp_path / "cache"
    display.DisplayStore(directory).write(display.digest(ctx), display.projection(value("old")),
                                          datetime.now(timezone.utc).isoformat())
    ready, release = tmp_path / "ready", tmp_path / "release"
    os.mkfifo(release)
    scan_timeout = 15
    loader = display.CatalogProcessLoader(timeout_seconds=scan_timeout)
    # PyDLL holds the child's GIL during read(2). Release it only once the
    # parent has served every cached read, independent of scheduler latency.
    command(monkeypatch, loader, f"""
import ctypes
fd = os.open({str(release)!r}, os.O_RDONLY)
with open({str(ready)!r}, 'w') as marker:
    marker.write('ready')
assert ctypes.PyDLL(None).read(fd, ctypes.create_string_buffer(1), 1) == 1
os.close(fd)
""" + SUCCESS)
    cache = display.DurableCatalogDisplay(loader, lambda: ctx, directory)
    with open(release, "r+b", buffering=0) as gate:
        try:
            cache.read(refresh=True)
            wait_file(ready)
            with ThreadPoolExecutor(4) as pool:
                started = time.monotonic()
                reads = [pool.submit(cache.read, refresh=True) for _ in range(12)]
                try:
                    assert all(f.result(timeout=.5)["items"][0]["id"] == "old" for f in reads)
                    assert time.monotonic() - started < .5
                finally:
                    gate.write(b"1")
            assert settled(cache, timeout=scan_timeout)["items"][0]["id"] == "child"
        finally:
            cache.close()


def test_close_or_invalidate_cannot_publish_child_result(tmp_path,monkeypatch):
    ready=tmp_path/'ready';ctx=context()
    loader=display.CatalogProcessLoader(timeout_seconds=3)
    command(monkeypatch,loader,f"open({str(ready)!r},'w').write('ready');time.sleep(.15)\n"+SUCCESS)
    cache=display.DurableCatalogDisplay(loader,lambda:ctx,tmp_path/'cache')
    cache.read(refresh=True);wait_file(ready);cache.invalidate();cache.close()
    assert cache.read()['catalog_status']['state']=='error'
    assert not (tmp_path/'cache/last-success.json').exists()


def test_no_group_signal_after_unexpected_external_reap(monkeypatch):
    process=SimpleNamespace(returncode=None,pid=123456789)
    monkeypatch.setattr(display,'_unreaped_exit',lambda p:(_ for _ in ()).throw(ChildProcessError('already reaped')))
    monkeypatch.setattr(display.os,'killpg',lambda *args:pytest.fail('Stale PID used for signalling'))
    with pytest.raises(ChildProcessError):display._terminate_scan(process)


def test_process_lookup_during_signal_still_reaps(monkeypatch):
    calls=[]
    process=SimpleNamespace(returncode=None,pid=123456789,wait=lambda **kw:calls.append('wait'))
    monkeypatch.setattr(display,'_unreaped_exit',lambda p:0)
    monkeypatch.setattr(display,'_scan_group_alive',lambda p:False)
    def missing(*args):calls.append('signal');raise ProcessLookupError()
    monkeypatch.setattr(display.os,'killpg',missing)
    display._terminate_scan(process)
    assert calls==['signal','signal','wait']


def test_generation_service_close_runs_even_if_display_cleanup_fails(tmp_path,monkeypatch, execution_capacity):
    manager=SimpleNamespace(directory=tmp_path,config=lambda:{},compute_lock=execution_capacity,terminate=lambda p:None)
    service=display.DisplayGenerationService(manager,lambda:value(),display_loader=lambda cfg:value())
    closed=[]
    monkeypatch.setattr(service.display,'close',lambda:(_ for _ in ()).throw(RuntimeError('cleanup failed')))
    monkeypatch.setattr(GenerationService,'close',lambda self:closed.append(self))
    with pytest.raises(RuntimeError,match='cleanup failed'):service.close()
    assert closed==[service]


def test_cleanup_observation_error_closes_loader_and_reaps_leader(monkeypatch):
    loader=display.CatalogProcessLoader(timeout_seconds=2);command(monkeypatch,loader,SUCCESS)
    processes=capture_processes(monkeypatch)
    monkeypatch.setattr(display,'_scan_group_alive',lambda p:(_ for _ in ()).throw(PermissionError('cannot observe')))
    with pytest.raises(PermissionError):load(loader)
    assert processes[0].returncode==0
    with pytest.raises(RuntimeError,match='closed'):load(loader)
    with pytest.raises(RuntimeError,match='cannot observe'):loader.close()


@pytest.mark.parametrize('strict', [False, True])
def test_display_scans_yield_cpu_while_strict_scans_keep_priority(monkeypatch, strict):
    loader = display.CatalogProcessLoader(timeout_seconds=2, strict=strict)
    command(monkeypatch, loader, "time.sleep(.3)\n" + SUCCESS)
    processes = capture_processes(monkeypatch)
    calls = []
    original = display.os.setpriority

    def record(which, pid, value):
        calls.append(display.os.getpriority(display.os.PRIO_PROCESS, pid))
        original(which, pid, value)
        calls.append(display.os.getpriority(display.os.PRIO_PROCESS, pid))
    monkeypatch.setattr(display.os, 'setpriority', record)
    try:
        load(loader)
    except ValueError:
        assert strict  # This child answers the display protocol only.
    own = display.os.getpriority(display.os.PRIO_PROCESS, 0)
    assert len(processes) == 1
    assert calls == ([] if strict else [own, min(19, own + display.DISPLAY_SCAN_NICENESS)])
    loader.close()
