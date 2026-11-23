from pathlib import Path
import threading

import pytest

from local_platform.generation_control import libero_registry_validation as batch
from local_platform.data_assets.dataset import atomic_json, read_json
from local_platform.native.content import digest


class ServiceLedger:
    """Only process launching is absent; durable plan/job recovery inputs are real files."""
    def __init__(self,root,request,jobs=()):
        self.root=root; (root/'plans').mkdir(parents=True)
        self.request=request; self.jobs=list(jobs); self.created=0;self.submitted=0;self.retried=[]
        self.plan_value={'id':'gplan-test','request':request,'status':'READY'}
    def create_plan(self,request,key):
        self.created+=1;atomic_json(self.root/'plans/gplan-test.json',self.plan_value);return self.plan_value
    def _verify_plan(self,plan):
        assert plan==self.plan_value
    def list_jobs(self):
        return {'items':self.jobs}
    def submit(self,plan_id,key):
        self.submitted+=1;return {'id':'gen-one','status':'queued'}
    def retry(self,job_id,key):
        self.retried.append(job_id);return {'id':'gen-resumed','status':'queued','retry_of':job_id}


def test_recovery_uses_written_plan_and_job_even_when_idempotency_key_was_not_written(tmp_path):
    request={'recipe_id':'selected'};job={'id':'gen-one','plan_id':'gplan-test','status':'succeeded','retry_of':None}
    service=ServiceLedger(tmp_path,request,[job]);atomic_json(service.root/'plans/gplan-test.json',service.plan_value)
    plan,result=batch.recover_plan_and_job(service,request,'formal',resume_interrupted=True,max_attempts=2)
    assert result==job and service.created==service.submitted==0 and not service.retried


def test_interrupted_recovery_is_explicit_and_bounded_and_never_retries_completed_failure(tmp_path):
    request={'recipe_id':'selected'};job={'id':'gen-one','plan_id':'gplan-test','status':'interrupted','retry_of':None}
    service=ServiceLedger(tmp_path,request,[job]);atomic_json(service.root/'plans/gplan-test.json',service.plan_value)
    _,result=batch.recover_plan_and_job(service,request,'formal',resume_interrupted=False,max_attempts=2)
    assert result==job and not service.retried
    _,result=batch.recover_plan_and_job(service,request,'formal',resume_interrupted=True,max_attempts=2)
    assert service.retried==['gen-one'] and result['retry_of']=='gen-one'
    service.jobs.append({'id':'gen-two','plan_id':'gplan-test','status':'interrupted','retry_of':'gen-one'})
    with pytest.raises(ValueError,match='attempt budget'):
        batch.recover_plan_and_job(service,request,'formal',resume_interrupted=True,max_attempts=2)
    service.jobs[-1]['status']='partial'
    _,result=batch.recover_plan_and_job(service,request,'formal',resume_interrupted=True,max_attempts=2)
    assert result['status']=='partial' and service.retried==['gen-one']


def test_ambiguous_or_changed_phase_plan_and_disconnected_job_chain_are_refused(tmp_path):
    service=ServiceLedger(tmp_path,{'recipe_id':'selected'})
    atomic_json(service.root/'plans/other.json',{'request':{'recipe_id':'different'}})
    with pytest.raises(ValueError,match='ambiguous or changed'):
        batch.recover_plan_and_job(service,service.request,'formal',resume_interrupted=True,max_attempts=2)
    atomic_json(service.root/'plans/other.json',service.plan_value)
    service.jobs=[{'id':'a','plan_id':'gplan-test','status':'interrupted'},
                  {'id':'b','plan_id':'gplan-test','status':'interrupted','retry_of':'missing'}]
    with pytest.raises(ValueError,match='disconnected'):
        batch.recover_plan_and_job(service,service.request,'formal',resume_interrupted=True,max_attempts=2)


def test_orphan_detection_is_scoped_to_exact_validation_tree_and_blocks_before_service_start(tmp_path,monkeypatch):
    proc=tmp_path/'proc';proc.mkdir();directory=tmp_path/'validation'
    for pid,path in [(11,directory/'generation/outputs/job'),(12,tmp_path/'unrelated'),(13,tmp_path/'validation-extra')]:
        entry=proc/str(pid);entry.mkdir()
        (entry/'cmdline').write_bytes(('python\0worker.py\0--spec\0'+str(path/'spec.json')+'\0--output-dir\0'+str(path)+'\0').encode())
    assert batch.orphan_workers(directory,proc=proc)==[11]
    monkeypatch.setattr(batch,'orphan_workers',lambda _: [11])
    with pytest.raises(ValueError,match='orphan worker'):
        batch.run_phase({'source_id':'source'},'formal',directory,resume_interrupted=True,max_attempts=2,
                        stop=threading.Event(),capacity=None)
    assert not list(directory.glob('**/generation'))


def test_supervisor_interruption_preserves_service_interrupted_lifecycle_not_user_cancel(tmp_path,monkeypatch,execution_capacity):
    from local_platform.generation_control import service as service_module
    job={'id':'gen-one','status':'running'}
    class Lifecycle:
        def __init__(self,manager,*args):
            assert manager.compute_lock is execution_capacity
        def start(self):pass
        def cancel(self,_):job['status']='cancelled'
        def close(self):
            if job['status'] not in service_module.TERMINAL:job['status']='interrupted'
    monkeypatch.setattr(service_module,'GenerationService',Lifecycle)
    monkeypatch.setattr(batch,'orphan_workers',lambda _:[])
    monkeypatch.setattr(batch,'recover_plan_and_job',lambda *a,**k:({'id':'gplan-one'},job))
    stop=threading.Event();stop.set()
    row={'source_id':'source','requests':{'formal':{'max_wall_seconds':2400}}}
    with pytest.raises(InterruptedError,match='supervisor interrupted'):
        batch.run_phase(row,'formal',tmp_path,resume_interrupted=True,max_attempts=2,stop=stop,
                        capacity=execution_capacity)
    assert job['status']=='interrupted'


@pytest.fixture
def batch_plan(tmp_path,monkeypatch):
    from local_platform.generation import catalog
    # The CLI supervisor changes this process-wide value; restore it at teardown.
    monkeypatch.setenv('SIM_PLATFORM_RUNTIME_ROOT', str(tmp_path))
    source_id='libero-official-goal-001'
    identity={'episodes':[{'steps':15,'key':f'demo_{i}'} for i in range(50)]}
    recipe={'id':'fixture-source','official_source_id':source_id,'provider':batch.PROVIDER,'available':False,
            'reason':batch.EVIDENCE_REASON,'identity_sha256':'recipe-sha','execution':{'official_source':identity}}
    monkeypatch.setattr(catalog,'get_catalog',lambda *a,**k:{'items':[recipe]})
    monkeypatch.setattr(batch,'source_identity',lambda *a,**k:identity)
    monkeypatch.setattr(batch,'validation_identity',lambda:'validation-sha')
    plan=batch.make_plan([source_id],tmp_path,tmp_path/'run',minimum_free_bytes=0,other_reserved_bytes=0,pending_source_bytes=0)
    return plan,recipe


def test_plan_freezes_two_phases_current_source_and_all_retained_output_attempts(batch_plan):
    plan,recipe=batch_plan;row=plan['sources'][0]
    assert row['requests']['small']['target_episodes']==2 and row['requests']['formal']['target_episodes']==10
    assert plan['acceptance_policy']=='generation-positive-success.v1'
    assert row['requests']['formal']['max_candidates']==50 and row['requests']['formal']['max_steps']==15
    assert row['identity_sha256']==recipe['identity_sha256']
    assert plan['limits']['reserved_execution_seconds']==6480
    assert plan['limits']['output_reserved_bytes']==6*(640+32)*1024**2
    assert plan['limits']['workers'] is None


def test_plan_only_bypasses_evidence_not_source_runtime_or_asset_failure(batch_plan):
    _,recipe=batch_plan
    recipe['reason']='source missing'
    with pytest.raises(ValueError,match='admission failed'):
        batch.selected_recipe(recipe['official_source_id'],catalog={'items':[recipe]})


def test_batch_requires_small_success_before_formal_and_only_emits_review_evidence(batch_plan,monkeypatch):
    plan,_=batch_plan;calls=[]
    def phase(row,name,*a,**k):
        calls.append(name)
        return {'status':'failed','accepted_episodes':0}
    monkeypatch.setattr(batch,'run_phase',phase)
    state=batch.apply_plan(plan)
    assert calls==['small'] and state['status']=='partial'
    assert read_json(Path(plan['directory'])/'evidence-for-review.json')['recipes']=={}


def test_failed_current_recheck_never_reuses_prior_passed_evidence(batch_plan,monkeypatch):
    plan,_=batch_plan;row=plan['sources'][0];directory=Path(plan['directory']);directory.mkdir()
    atomic_json(directory/'state.json',{'plan_sha256':plan['sha256'],'sources':{row['source_id']:{'current_status':'passed','formal':{'status':'passed'}}}})
    monkeypatch.setattr(batch,'run_phase',lambda *a,**k:(_ for _ in ()).throw(ValueError('changed current identity')))
    state=batch.apply_plan(plan)
    assert state['status']=='partial' and state['sources'][row['source_id']]['formal']['status']=='passed'
    assert 'changed current identity' in state['sources'][row['source_id']]['error']
    assert read_json(directory/'evidence-for-review.json')['recipes']=={}


@pytest.mark.parametrize('workers,expected', [(None,2),(1,1)])
def test_batch_sources_share_one_pool_and_auto_or_explicit_parallelism(batch_plan,monkeypatch,workers,expected):
    from copy import deepcopy
    from types import SimpleNamespace
    import time
    from local_platform.execution_capacity import ExecutionCapacity
    plan,_=batch_plan
    extra=deepcopy(plan['sources'][0]);extra['source_id']='another-source'
    plan['sources'].append(extra)
    plan['limits']['workers']=workers
    for key in ('reserved_execution_seconds','output_reserved_bytes'):
        plan['limits'][key]*=2
    plan['sha256']=digest({k:v for k,v in plan.items() if k!='sha256'})
    monkeypatch.setattr(batch,'definition',lambda _: {})
    monkeypatch.setattr(batch.shutil,'disk_usage',lambda _:SimpleNamespace(free=10**12))
    capacities=[];active=0;maximum=0;lock=threading.Lock();barrier=threading.Barrier(2)
    def capacity(directory):
        value=ExecutionCapacity(directory,cpu_slots=2)
        capacities.append(value)
        return value
    monkeypatch.setattr(batch,'ExecutionCapacity',capacity)
    def phase(row,name,*args,capacity,**kwargs):
        nonlocal active,maximum
        assert capacity is capacities[0] and name=='small'
        with capacity.claim('validation_fixture',row['source_id'],mode='cpu_shared') as lease:
            assert lease.cpu_slots==1
            with lock:
                active+=1;maximum=max(maximum,active)
            if expected==2:
                barrier.wait(timeout=3)
                assert capacity.snapshot()['active_count']==2
                barrier.wait(timeout=3)
            else:
                time.sleep(.03)
            with lock:
                active-=1
        return {'status':'failed','accepted_episodes':0}
    monkeypatch.setattr(batch,'run_phase',phase)
    assert batch.apply_plan(plan)['status']=='partial'
    assert len(capacities)==1 and maximum==expected and capacities[0]._closed
    assert not list(Path(plan['directory']).glob('*/execution-capacity.sqlite3'))


def test_formal_shortfall_is_admitted_without_relabelling_target_or_phase(batch_plan, monkeypatch):
    from local_platform.generation.acceptance import admission_evidence_fields
    plan, _ = batch_plan
    calls = []
    def phase(row, name, *a, **k):
        calls.append(name)
        if name == 'small':
            return {'status': 'passed', 'accepted_episodes': 2}
        admission = admission_evidence_fields(6, shortfall_reason='candidate_budget')
        return {**{key:value for key,value in admission.items() if key != 'status'},
            'status': 'partial', 'admission_status': admission['status'],
            'identity_sha256': row['identity_sha256'], 'accepted_episodes': 6,
            'generation_id': 'old-job', 'plan_sha256': 'old-plan', 'dataset_sha256': 'partial-data',
            'commands': 60, 'worker_code_sha256': 'old-worker', 'stopped_reason': 'candidate_budget'}
    monkeypatch.setattr(batch, 'run_phase', phase)
    state = batch.apply_plan(plan)
    assert calls == ['small', 'formal'] and state['status'] == 'accepted_partial'
    row = plan['sources'][0]
    assert state['sources'][row['source_id']]['formal']['status'] == 'partial'
    evidence = read_json(Path(plan['directory'])/'evidence-for-review.json')['recipes'][row['recipe_id']]
    assert evidence['status'] == 'accepted_partial' and evidence['accepted_episodes'] == 6
    assert evidence['formal_target_episodes'] == 10 and evidence['worker_code_sha256'] == 'old-worker'


def test_recomputed_plan_digest_cannot_hide_larger_native_attempt_budgets(batch_plan):
    plan,_=batch_plan
    plan['sources'][0]['requests']['formal']['max_wall_seconds']=2401
    plan['sha256']=digest({k:v for k,v in plan.items() if k!='sha256'})
    with pytest.raises(ValueError,match='bounded registry policy'):
        batch.apply_plan(plan)


@pytest.mark.parametrize('tamper,vendor',[('initial_state','Mesa'),('timestamp','Mesa'),
                                          ('renderer','Mesa/X.org'),('model','Mesa')])
def test_libero_readback_audit_rejects_source_or_native_provenance_mismatch(tmp_path,monkeypatch,tamper,vendor):
    import hashlib
    import h5py
    import numpy as np
    from local_platform.data_assets import dataset as dataset
    from scripts.validation import validate_source_replay
    from scripts.validation.audit_libero_source_replay import audit
    with h5py.File(tmp_path/'trajectory.h5','w') as h5:
        group=h5.create_group('data/demo_0');group['states']=np.zeros((2,12));group.attrs['model_file']='<mujoco/>'
    manifest={'split':'TRAIN','execution':{'official_source':{'source':{'benchmark_id':'libero'},'directory':str(tmp_path)}}}
    rgb=np.zeros((3,128,128,3),dtype=np.uint8);rgb[0,0]=127;rgb[-1,1]=255
    arrays={'state__mujoco_flattened':np.zeros((3,12)),'sim_time_ns':np.arange(3)*50_000_000,
            'obs__rgb_agentview':rgb,'obs__rgb_hand':rgb.copy()}
    metadata={'T':2,'quality':{'native_success':True,'initial_state_success':False},'provenance':{
        'source_episode':'demo_0','source_model_xml_sha256':hashlib.sha256(b'<mujoco/>').hexdigest(),
        'state_forcing_after_initialization':False,'scene_augmentation':False,
        'rendering':{'cuda_device_count':0,'vendor':vendor,'renderer':'llvmpipe','device_extensions':'EGL_MESA_device_software'}}}
    monkeypatch.setattr(validate_source_replay,'audit',lambda _: {'status':'passed'})
    monkeypatch.setattr(dataset,'read_manifest',lambda _:manifest)
    monkeypatch.setattr(dataset,'iter_episodes',lambda *a:iter([(metadata,arrays)]))
    assert audit(tmp_path)['initial_state_max_abs_error']==0
    if tamper=='initial_state':arrays['state__mujoco_flattened'][0,2]=.1
    elif tamper=='timestamp':arrays['sim_time_ns'][-1]+=1
    elif tamper=='renderer':metadata['provenance']['rendering']['cuda_device_count']=1
    else:metadata['provenance']['source_model_xml_sha256']='other'
    with pytest.raises(ValueError):audit(tmp_path)


def test_legacy_two_copy_reservation_cannot_pass_new_plan_validation(batch_plan):
    plan,_=batch_plan
    plan['limits']['output_reserved_bytes']=4*(640+32)*1024**2
    plan['sha256']=digest({k:v for k,v in plan.items() if k!='sha256'})
    with pytest.raises(ValueError,match='attempt reservations'):
        batch.apply_plan(plan)


def test_plan_rejects_disk_space_between_two_and_three_physical_copies(batch_plan,tmp_path,monkeypatch):
    from types import SimpleNamespace
    plan,_=batch_plan
    monkeypatch.setattr(batch.shutil,'disk_usage',lambda _:SimpleNamespace(free=5*(640+32)*1024**2))
    with pytest.raises(ValueError,match='disk floor'):
        batch.make_plan([plan['sources'][0]['source_id']],tmp_path,tmp_path/'too-small',
                        minimum_free_bytes=0,other_reserved_bytes=0,pending_source_bytes=0)
