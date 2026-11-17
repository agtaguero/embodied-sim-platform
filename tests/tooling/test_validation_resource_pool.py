"""Offline diagnostics obey the same discovered resource and child-env contract."""
import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

from scripts.validation.resource_pool import diagnostic_lease, diagnostic_pool


@pytest.fixture
def detected(monkeypatch):
    from local_platform.execution_capacity import gpu, service
    monkeypatch.setattr(service,'available_slots',lambda:4)
    devices=[{'index':index,'uuid':f'GPU-{index+1:08x}-0000-0000-0000-000000000000',
              'pci_bus_id':f'00000000:0{index+1}:00.0','name':'fixture',
              'memory_total_mib':24000,'memory_free_mib':22000} for index in range(2)]
    monkeypatch.setattr(gpu,'discover',lambda:devices)
    return devices


def test_diagnostic_lease_honors_explicit_visible_gpu_and_cpu_budget(tmp_path,detected):
    with diagnostic_lease(tmp_path,'fixture',mode='gpu',gpu='1',cpu_threads=2) as lease:
        environment=lease.child_environment({'OMP_NUM_THREADS':'99'})
        assert lease.gpu_uuid==detected[1]['uuid']
        assert environment['CUDA_VISIBLE_DEVICES']==lease.gpu_uuid
        assert environment['SIM_PLATFORM_CPU_SLOTS']==environment['OMP_NUM_THREADS']=='2'
        assert lease.pass_fds and all(os.fstat(fd) for fd in lease.pass_fds)
    with diagnostic_pool(tmp_path) as capacity:
        assert capacity.snapshot()['active_count']==0


def test_diagnostic_pool_does_not_release_failed_cleanup(tmp_path,detected):
    capacity=lease=None
    try:
        with pytest.raises(RuntimeError,match='ownership is retained'):
            with diagnostic_pool(tmp_path) as capacity:
                lease=capacity.claim('fixture','unfinished',mode='cpu_shared')
        capacity.assert_owner()
        assert capacity.snapshot()['active_count']==1
    finally:
        if lease is not None:
            lease.release()
        if capacity is not None:
            capacity.close()


def test_benchmark_cli_auto_distributes_tasks_and_passes_allocation_to_children(tmp_path,detected,monkeypatch):
    from scripts.validation import validate_benchmark_tasks as script
    tasks=[{'id':f'fixture-{index}','suite':'fixture','max_episode_steps':2} for index in range(2)]
    monkeypatch.setattr(script,'manifest',lambda _: {'source':{},'tasks':tasks})
    monkeypatch.setattr(script,'manifest_digest',lambda _:'fixture-manifest')
    barrier=threading.Barrier(2);environments=[]
    class Owner:
        def __init__(self,path):
            self.path=path
        def __enter__(self):
            return self
        def __exit__(self,*args):
            return False
        def start(self,command,*,cwd,env,stdout,pass_fds):
            assert pass_fds and all(os.fstat(fd) for fd in pass_fds)
            environments.append(env)
            directory=Path(command[command.index('--output-dir')+1])
            spec=json.loads((directory/'spec.json').read_text())
            (directory/'result.json').write_text(json.dumps({
                'provenance':{'task':spec['task_id'],'is_mock':False,'task_manifest_sha256':'fixture-manifest'},
                'episodes':[{'steps':2}]}))
            def wait(timeout):
                barrier.wait(timeout=3)
                return 0
            return SimpleNamespace(wait=wait)
    monkeypatch.setattr(script,'OwnedProcesses',Owner)
    output=tmp_path/'output'
    monkeypatch.setattr(sys,'argv',['validate_benchmark_tasks','--benchmark','maniskill',
        '--python',sys.executable,'--output',str(output),'--cpu-threads','2'])
    assert script.main()==0
    assert len(environments)==2
    assert {env['CUDA_VISIBLE_DEVICES'] for env in environments}=={item['uuid'] for item in detected}
    assert {env['OMP_NUM_THREADS'] for env in environments}=={'2'}
    report=json.loads((output/'report.json').read_text())
    assert report['completed'] and report['passed']==2
    assert {row['resources']['cpu_slots'] for row in report['tasks']}=={2}


@pytest.mark.parametrize('name',['validate_octo_policy_transport','validate_robodojo_policy_transport'])
def test_policy_diagnostics_auto_select_gpu_without_overriding_the_lease(name,tmp_path,detected,monkeypatch):
    import importlib
    module=importlib.import_module('scripts.validation.'+name)
    observed=[]
    def run(*args,**kwargs):
        lease=args[3] if name=='validate_octo_policy_transport' else args[2]
        lease.assert_current()
        observed.append(lease.child_environment())
        return {'status':'fixture'}
    monkeypatch.setattr(module,'_validate',run)
    output=tmp_path/'output'
    if name=='validate_octo_policy_transport':
        result=module.validate(SimpleNamespace(output=output,gpu=None,cpu_threads=2),[])
    else:
        result=module.validate(Path.cwd(),output,cpu_threads=2)
    assert result=={'status':'fixture'}
    assert observed[0]['CUDA_VISIBLE_DEVICES'] in {item['uuid'] for item in detected}
    assert observed[0]['OMP_NUM_THREADS']=='2'


def test_saved_predicate_cli_reserves_cpu_before_importing_native_audit(tmp_path,detected,monkeypatch):
    from scripts.validation import audit_libero_saved_predicate as module
    def audit(*args,**kwargs):
        assert os.environ['CUDA_VISIBLE_DEVICES']==''
        assert os.environ['OMP_NUM_THREADS']==os.environ['SIM_PLATFORM_CPU_SLOTS']=='2'
        assert os.environ['MUJOCO_GL']=='disable'
        return {'status':'passed','episodes':[],'all_published_episodes_checked':True}
    monkeypatch.setattr(module,'audit',audit)
    report=tmp_path/'report.json'
    monkeypatch.setattr(sys,'argv',['audit_libero_saved_predicate',str(tmp_path/'dataset'),
        '--report',str(report),'--cpu-threads','2'])
    module.main()
    assert json.loads(report.read_text())['status']=='passed'


@pytest.mark.parametrize('cleanup_fails',[False,True])
def test_gpu_diagnostic_reaps_exited_leaders_group_before_releasing_lease(tmp_path,detected,monkeypatch,cleanup_fails):
    from scripts.validation import validate_gpu_execution_capacity as script
    from scripts.setup import runtime_installation
    from local_platform import execution_capacity
    from local_platform.native import processes
    original=execution_capacity.ExecutionCapacity
    capacities=[];cleaned=[];leases=[]
    def capacity(directory):
        value=original(directory)
        capacities.append(value)
        claim=value.claim
        def acquire(*args,**kwargs):
            lease=claim(*args,**kwargs)
            leases.append(lease)
            return lease
        value.claim=acquire
        return value
    monkeypatch.setattr(execution_capacity,'ExecutionCapacity',capacity)
    monkeypatch.setattr(runtime_installation,'installation_environment',lambda _: {})
    class Owner:
        def __init__(self,path):
            pass
        def start(self,command,*,cwd,env,stdout,pass_fds):
            output=Path(command[command.index('--output')+1]);gpu=env['SIM_PLATFORM_ASSIGNED_GPU']
            (output/(gpu+'.ready')).write_text('ready')
            (output/(gpu+'.json')).write_text(json.dumps({'started_ns':1,'ended_ns':2,'actual_gpu_uuid':gpu}))
            # The leader has exited; a native child in its session still needs reaping.
            return SimpleNamespace(poll=lambda:0,wait=lambda **kwargs:0)
        def close(self):
            assert capacities[0].snapshot()['active_count']==1
            cleaned.append(True)
            if cleanup_fails:
                raise RuntimeError('native descendant still lives')
    monkeypatch.setattr(processes,'OwnedProcesses',Owner)
    output=tmp_path/'gpu-diagnostic'
    args=SimpleNamespace(output=output,runtime_root=tmp_path,devices=[0],cpu_threads=1,engine='torch',timeout=10)
    try:
        assert script.coordinate(args)==int(cleanup_fails)
        assert cleaned==[True]
        report=json.loads((output/'report.json').read_text())
        assert report['active_after']==int(cleanup_fails)
        assert capacities[0]._closed is not cleanup_fails
        if cleanup_fails:
            assert report['ownership_retained'] and not report['passed']
            assert 'descendant' in report['cleanup_error']
    finally:
        if not capacities[0]._closed:
            for lease in leases:
                lease.release()
            capacities[0].close()


def test_benchmark_interrupt_cancels_queued_work_and_reaps_running_task(tmp_path,detected,monkeypatch):
    from scripts.validation import validate_benchmark_tasks as script
    tasks=[{'id':f'fixture-{index}','suite':'fixture','max_episode_steps':2} for index in range(5)]
    monkeypatch.setattr(script,'manifest',lambda _: {'source':{},'tasks':tasks})
    monkeypatch.setattr(script,'manifest_digest',lambda _:'fixture-manifest')
    started=threading.Event();launched=[];reaped=[]
    class Owner:
        def __init__(self,path):
            pass
        def __enter__(self):
            return self
        def __exit__(self,*args):
            reaped.append(True)
        def start(self,command,**kwargs):
            launched.append(command)
            started.set()
            def wait(timeout):
                threading.Event().wait(.01)
                raise script.subprocess.TimeoutExpired(command,timeout)
            return SimpleNamespace(wait=wait)
    monkeypatch.setattr(script,'OwnedProcesses',Owner)
    def interrupted(futures):
        assert started.wait(timeout=3)
        raise KeyboardInterrupt('diagnostic cancellation')
    monkeypatch.setattr(script,'as_completed',interrupted)
    output=tmp_path/'cancelled'
    monkeypatch.setattr(sys,'argv',['validate_benchmark_tasks','--benchmark','maniskill',
        '--python',sys.executable,'--output',str(output),'--workers','1'])
    with pytest.raises(KeyboardInterrupt,match='diagnostic cancellation'):
        script.main()
    assert len(launched)==len(reaped)==1
    assert not json.loads((output/'report.json').read_text())['completed']
    with diagnostic_pool(output/'capacity') as capacity:
        assert capacity.snapshot()['active_count']==0


@pytest.mark.parametrize('timeout',[False,True])
def test_media_decoder_inherits_cpu_budget_and_reaps_before_release(tmp_path,detected,monkeypatch,timeout):
    from scripts.validation import readback_robodojo_invocation as reader
    cleaned=[]
    with pytest.raises(RuntimeError,match='CPU resource lease'):
        reader.decode_video(tmp_path/'video.mp4','ffmpeg')
    class Owner:
        def __init__(self,path):
            pass
        def __enter__(self):
            return self
        def __exit__(self,*args):
            lease.assert_current()
            cleaned.append(True)
        def start(self,command,*,cwd,env,stdout,pass_fds):
            assert pass_fds==lease.pass_fds
            assert env['SIM_PLATFORM_CPU_SLOTS']==env['OMP_NUM_THREADS']=='3'
            assert env['CUDA_VISIBLE_DEVICES']==''
            for flag in ('-threads','-filter_threads','-filter_complex_threads'):
                assert command[command.index(flag)+1]=='3'
            stdout.write(b'Stream #0:0 Video: h264, 640x480\nframe=10\nprogress=end\n')
            def wait(**kwargs):
                if timeout:
                    raise reader.subprocess.TimeoutExpired(command,120)
                return 0
            return SimpleNamespace(wait=wait)
    monkeypatch.setattr(reader,'OwnedProcesses',Owner)
    with reader.readback_resources(tmp_path/'resources',cpu_threads=3) as lease:
        if timeout:
            with pytest.raises(reader.subprocess.TimeoutExpired):
                reader.decode_video(tmp_path/'video.mp4','ffmpeg')
        else:
            assert reader.decode_video(tmp_path/'video.mp4','ffmpeg')=={'frames':10,'dimensions':[640,480]}
        lease.assert_current()
    assert cleaned==[True]
    with diagnostic_pool(tmp_path/'resources/capacity') as capacity:
        assert capacity.snapshot()['active_count']==0


@pytest.mark.parametrize('name',['readback_robodojo_invocation','readback_native_sequence'])
def test_media_readback_cli_borrows_one_lease_for_audit_and_publication(name,tmp_path,detected,monkeypatch):
    import importlib
    from scripts.validation import readback_robodojo_invocation as shared
    module=importlib.import_module('scripts.validation.'+name)
    def audit(*args,**kwargs):
        lease,_=shared._READBACK_RESOURCES.get()
        lease.assert_current()
        assert lease.cpu_slots==2
        return {'status':'fixture','videos':[]}
    monkeypatch.setattr(module,'audit',audit)
    output=tmp_path/'report.json'
    module.main(['--result',str(tmp_path/'result.json'),'--execution-id','fixture','--expected-cases','1',
                 '--ffmpeg','ffmpeg','--output',str(output),'--cpu-threads','2'])
    assert json.loads(output.read_text())['status']=='fixture'
    assert shared._READBACK_RESOURCES.get() is None


@pytest.mark.parametrize('failed',[False,True])
def test_libero_acceptance_binds_decoder_context_and_releases_on_error(tmp_path,detected,monkeypatch,failed):
    from scripts.validation import run_libero_vla_acceptance as script
    from scripts.validation import readback_native_sequence as reader
    from scripts.validation import readback_robodojo_invocation as shared
    final={'results_complete':True,'default_score_complete':True,'streams':[
        {'run_id':'fixture','suite':'libero_goal','requested_cases':500}]}
    manager=SimpleNamespace(directory=tmp_path,execution_leases={},
                            compute_lock=SimpleNamespace(snapshot=lambda:{'active_count':0}))
    service=SimpleNamespace(get=lambda _:final)
    report={'passed':False,'full_default_budget':True,'execution_id':'fixture'}
    def audit(*args,**kwargs):
        lease,_=shared._READBACK_RESOURCES.get()
        lease.assert_current()
        assert lease.gpu_uuid is None and kwargs['expected_cases']==500
        if failed:
            raise ValueError('incomplete recording')
        return {'cases':500,'decoded_frames':1000}
    monkeypatch.setattr(reader,'audit',audit)
    if failed:
        with pytest.raises(ValueError,match='incomplete recording'):
            script.complete_readback(manager,service,report,tmp_path)
        assert not report['passed']
    else:
        script.complete_readback(manager,service,report,tmp_path)
        assert report['passed'] and report['cleanup_confirmed']
        assert json.loads((tmp_path/'readback-libero_goal.json').read_text())['cases']==500
    assert shared._READBACK_RESOURCES.get() is None
    with diagnostic_pool(tmp_path/'readback-resources-libero_goal/capacity') as capacity:
        assert capacity.snapshot()['active_count']==0
