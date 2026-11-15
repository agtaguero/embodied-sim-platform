"""Strict full response IPC and concurrent HTTP tests; only mock catalog children."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from local_platform.generation_control import display
from local_platform.generation_control.api import mount_generation_api
from local_platform.generation_control.service import GenerationService
from tests.generation.test_generation_display_process import (context, command, load, worker,
    wait_file, capture_processes, SUCCESS)
from tests.generation.test_generation_display import value


def raw_value(name='raw'):
    result=value(name)
    result['schema_version']='generation-catalog.v1'
    result['items'][0]['execution']={'source':{'array':[1,2,3]},'identity':{'sha256':'exact'}}
    result['items'][0]['validation_evidence']={'report':'saved-report','audit':{'passed':True}}
    result['extra_top_level']={'preserved':True}
    return result


def test_strict_child_preserves_complete_raw_response_and_separate_budget(monkeypatch):
    original=raw_value();original['items'][0]['execution']['blob']='x'*5000
    loader=display.CatalogProcessLoader(strict=True,timeout_seconds=2)
    body="sys.stdout.write(json.dumps({'protocol':r['protocol'],'key':r['key'],'catalog':"+repr(original)+"}))"
    command(monkeypatch,loader,body)
    monkeypatch.setattr(display,'MAX_BYTES',1024)
    processes=capture_processes(monkeypatch)
    try:assert load(loader)==original
    finally:loader.close()
    assert len(processes)==1 and processes[0].returncode==0


@pytest.mark.parametrize('mode',['public-protocol','shape','oversized'])
def test_strict_rejects_wrong_protocol_shape_and_oversize(monkeypatch,mode):
    loader=display.CatalogProcessLoader(strict=True,timeout_seconds=2)
    body=SUCCESS
    if mode=='public-protocol':body=body.replace("r['protocol']",repr(display.SCAN_PROTOCOL))
    if mode=='shape':body=body.replace("'items':[{'id':'child','available':True}]","'items':{}")
    if mode=='oversized':
        monkeypatch.setattr(display,'MAX_STRICT_SCAN_BYTES',64)
    command(monkeypatch,loader,body)
    try:
        with pytest.raises(ValueError):load(loader)
    finally:loader.close()


def test_strict_worker_is_fresh_and_does_not_project(monkeypatch):
    ctx=context();original=raw_value();calls=[]
    monkeypatch.setattr(display,'display_context',lambda cfg,data:deepcopy(ctx))
    monkeypatch.setattr(display,'_native_catalog_loader',lambda cfg,**kw:calls.append((deepcopy(cfg),kw)) or deepcopy(original))
    request=dict(protocol=display.STRICT_SCAN_PROTOCOL,key=display.digest(ctx),context=ctx)
    code,out,err=worker(monkeypatch,display.encoded(request))
    assert code==0 and not err
    assert json.loads(out)==dict(protocol=display.STRICT_SCAN_PROTOCOL,key=display.digest(ctx),catalog=original)
    assert calls==[(ctx['config'],{'refresh':True,'data_root':ctx['data_root']})]


class ControlledLoader:
    def __init__(self):
        self.entered=threading.Event();self.release=threading.Event()
        self.calls=0;self.error=None;self.closed=False
    def load(self,ctx,key):
        assert key==display.digest(ctx)
        self.calls+=1;number=self.calls;self.entered.set()
        assert self.release.wait(3),'test did not release mock loader'
        if self.closed:raise RuntimeError('mock cancelled')
        if self.error:raise self.error
        return raw_value(str(number))
    def stop(self):self.closed=True;self.release.set()
    def close(self):self.stop()


def joined(reader):
    # A deterministic follower-registration event, not a sleep-based race test.
    original=reader._condition.wait_for;event=threading.Event()
    def wait(predicate,*args,**kwargs):event.set();return original(predicate,*args,**kwargs)
    reader._condition.wait_for=wait
    return event


def test_only_overlapping_reads_share_and_all_callers_get_deep_copies():
    loader=ControlledLoader();reader=display.StrictCatalogReads(loader,context);waiting=joined(reader)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(reader.read);assert loader.entered.wait(1)
        second=pool.submit(reader.read);assert waiting.wait(1)
        loader.release.set();a,b=first.result(2),second.result(2)
    assert loader.calls==1 and a==b
    a['items'][0]['execution']['source']['array'].append(99)
    assert b['items'][0]['execution']['source']['array']==[1,2,3]
    assert reader.read()['items'][0]['id']=='2' and loader.calls==2
    reader.close()


def test_failed_flight_wakes_all_waiters_and_next_read_retries():
    loader=ControlledLoader();reader=display.StrictCatalogReads(loader,context);waiting=joined(reader)
    failure=ValueError('first scan failed');loader.error=failure
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(reader.read);assert loader.entered.wait(1)
        second=pool.submit(reader.read);assert waiting.wait(1)
        loader.release.set()
        for f in (first,second):
            with pytest.raises(ValueError,match='first scan failed') as exc:f.result(2)
            assert exc.value is failure
    loader.error=None
    assert reader.read()['items'][0]['id']=='2' and loader.calls==2
    reader.close()


@pytest.mark.parametrize('mode',['config','invalidate','aba'])
def test_current_context_and_invalidation_reject_old_flight(mode):
    loader=ControlledLoader();ctx=context();reader=display.StrictCatalogReads(loader,lambda:deepcopy(ctx));waiting=joined(reader)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(reader.read);assert loader.entered.wait(1)
        second=pool.submit(reader.read);assert waiting.wait(1)
        if mode in ('config','aba'):ctx['config']['setting']='new'
        if mode in ('invalidate','aba'):reader.invalidate()
        if mode=='aba':ctx['config'].pop('setting')
        if mode=='config':
            with pytest.raises(RuntimeError,match='configuration changed'):reader.read()
            assert loader.calls==1
        loader.release.set()
        for f in (first,second):
            with pytest.raises(RuntimeError,match='configuration changed'):f.result(2)
    assert reader.read()['items'][0]['id']=='2'
    reader.close()


def test_close_wakes_joiners_and_cancels_owner_without_new_reads():
    loader=ControlledLoader();reader=display.StrictCatalogReads(loader,context);waiting=joined(reader)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(reader.read);assert loader.entered.wait(1)
        second=pool.submit(reader.read);assert waiting.wait(1)
        reader.close()
        for f in (first,second):
            with pytest.raises(RuntimeError,match='closed'):f.result(2)
    with pytest.raises(RuntimeError,match='closed'):reader.read()
    assert loader.calls==1


def service(tmp_path,monkeypatch):
    ctx=context()
    monkeypatch.setattr(display,'display_context',lambda config,directory:deepcopy(ctx))
    manager=SimpleNamespace(directory=tmp_path,config=lambda:deepcopy(ctx['config']),terminate=lambda p:None)
    return display.DisplayGenerationService(manager,lambda:pytest.fail('Parent full catalog called'),
        recipe_resolver=lambda recipe_id:dict(id=recipe_id,execution={'strict-selected':True}),
        display_loader=display._native_catalog_loader)


def test_display_invalidate_notifies_strict_reader_and_selected_is_unchanged(tmp_path,monkeypatch):
    s=service(tmp_path,monkeypatch);fake=ControlledLoader();s._strict_reads._loader=fake
    with ThreadPoolExecutor(1) as pool:
        f=pool.submit(s.catalog);assert fake.entered.wait(1)
        s.display.invalidate();fake.release.set()
        with pytest.raises(RuntimeError,match='configuration changed'):f.result(2)
    assert s._current_recipe('selected')==dict(id='selected',execution={'strict-selected':True})
    assert type(s).create_plan is GenerationService.create_plan
    assert type(s).submit is GenerationService.submit
    s.close()


def test_http_background_and_jobs_remain_responsive_during_strict_gil_child(tmp_path,monkeypatch):
    s=service(tmp_path,monkeypatch);ready=tmp_path/'strict-ready'
    original=raw_value('child')
    strict_body=(f"import ctypes\nopen({str(ready)!r},'w').write('ready')\n"
                 "ctypes.PyDLL(None).sleep(2)\n"
                 "sys.stdout.write(json.dumps({'protocol':r['protocol'],'key':r['key'],'catalog':"+repr(original)+"}))")
    command(monkeypatch,s._strict_reads._loader,strict_body)
    command(monkeypatch,s.display._loader,SUCCESS)
    processes=capture_processes(monkeypatch)
    app=FastAPI();mount_generation_api(app,s)
    try:
        with TestClient(app) as client,ThreadPoolExecutor(1) as pool:
            pending=pool.submit(client.get,'/api/generation-recipes');wait_file(ready)
            start=time.monotonic()
            first=client.get('/api/generation-recipes?background=true')
            assert first.status_code==200 and time.monotonic()-start<.5
            assert client.get('/api/generations').json()=={'items':[]}
            deadline=time.monotonic()+1
            while time.monotonic()<deadline:
                snap=client.get('/api/generation-recipes?background=true').json()
                if snap['catalog_status']['state']=='ready':break
                time.sleep(.01)
            assert snap['catalog_status']['state']=='ready' and 'execution' not in snap['items'][0]
            assert not pending.done()
            response=pending.result(3)
            assert response.status_code==200 and response.json()==original
        assert len(processes)==2 and all(p.returncode==0 for p in processes)
    finally:s.close()


def test_close_stops_both_channels_before_cleanup_and_always_closes_base(tmp_path,monkeypatch):
    s=service(tmp_path,monkeypatch);calls=[]
    def display_close():
        assert s.display._closed and s._strict_reads._closed
        assert s.display._loader._closed and s._strict_reads._loader._closed
        calls.append('display');raise RuntimeError('display cleanup failed')
    monkeypatch.setattr(s.display,'close',display_close)
    original=s._strict_reads.close
    monkeypatch.setattr(s._strict_reads,'close',lambda:calls.append('strict') or original())
    monkeypatch.setattr(GenerationService,'close',lambda self:calls.append('base'))
    with pytest.raises(RuntimeError,match='display cleanup failed'):s.close()
    assert calls==['display','strict','base']


def test_public_channel_rejects_strict_protocol(monkeypatch):
    loader=display.CatalogProcessLoader(timeout_seconds=2)
    command(monkeypatch,loader,SUCCESS.replace("r['protocol']",repr(display.STRICT_SCAN_PROTOCOL)))
    try:
        with pytest.raises(ValueError,match='binding'):load(loader)
    finally:loader.close()


def test_close_reaps_both_actual_children_and_wakes_strict_waiter(tmp_path,monkeypatch):
    s=service(tmp_path,monkeypatch);ready=tmp_path/'strict-ready';background=tmp_path/'display-ready'
    command(monkeypatch,s._strict_reads._loader,f"open({str(ready)!r},'w').write('ready');time.sleep(60)")
    command(monkeypatch,s.display._loader,f"open({str(background)!r},'w').write('ready');time.sleep(60)")
    processes=capture_processes(monkeypatch);waiting=joined(s._strict_reads)
    with ThreadPoolExecutor(2) as pool:
        first=pool.submit(s.catalog);wait_file(ready)
        second=pool.submit(s.catalog);assert waiting.wait(1)
        assert s.catalog_snapshot()['catalog_status']['refreshing'];wait_file(background)
        s.close()
        for future in (first,second):
            with pytest.raises(RuntimeError,match='closed'):future.result(2)
    assert len(processes)==2 and all(p.returncode is not None for p in processes)
    assert s.catalog_snapshot()['catalog_status']['state']=='error'


def test_strict_error_never_falls_back_to_display_memory_or_disk(tmp_path,monkeypatch):
    s=service(tmp_path,monkeypatch)
    monkeypatch.setattr(s.display,'read',lambda **kw:pytest.fail('Strict requested display snapshot'))
    monkeypatch.setattr(s.display._store,'read',lambda *a:pytest.fail('Strict requested persisted snapshot'))
    command(monkeypatch,s._strict_reads._loader,"sys.stderr.write('strict failed');sys.exit(8)")
    try:
        with pytest.raises(RuntimeError,match='strict failed'):s.catalog()
    finally:s.close()


@pytest.mark.parametrize('operation',['close','invalidate'])
def test_close_or_invalidate_during_final_context_read_rejects_result(operation):
    entered=threading.Event();release=threading.Event();calls=[]
    def current_context():
        calls.append(True)
        if len(calls)==3:
            entered.set()
            assert release.wait(2)
        return context()
    loader=ControlledLoader();loader.release.set()
    reader=display.StrictCatalogReads(loader,current_context)
    try:
        with ThreadPoolExecutor(1) as pool:
            pending=pool.submit(reader.read)
            assert entered.wait(1)
            getattr(reader,operation)()
            release.set()
            with pytest.raises(RuntimeError,match='closed|configuration changed'):
                pending.result(2)
    finally:
        release.set();reader.close()
