import hashlib,uuid
from datetime import timedelta
import pytest
from fastapi.testclient import TestClient
from embodied_mock.control import create_app,now
from embodied_mock.fixtures import digest
from embodied_contracts.models import *

@pytest.fixture
def setup():
    app=create_app();c=TestClient(app);c.headers['Authorization']='Bearer dev:project_a:developer';return app,c

def post(c,path,body,key=None):return c.post('/v1/projects/project_a'+path,json=body,headers={'Idempotency-Key':key or uuid.uuid4().hex})
def create_eval(c,key=None):return post(c,'/evaluations',{'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'},key)
def wh():return {'Authorization':'Bearer dev-worker'}
def claim(c,store,aid,instance='worker_1'):
    a=store.attempts[aid]
    return c.post('/internal/v1/attempts/'+aid+':claim',headers=wh(),json={'instance_id':instance,'pod_uid':'pod-mock','run_spec_sha256':a['digest']})
def result_body(store,aid,fence,case=0,outcome='SUCCESS'):
    a=store.attempts[aid];s=a['spec'];cs=s.cases[case]
    return {'fence_token':fence,'run_spec_sha256':a['digest'],'result':dict(run_id=s.run_id,member_id=s.member_id,compatibility_profile_id=s.compatibility.release_id,case_id=cs.case_id,repeat_id=cs.repeat_id,outcome=outcome,episode_id='ep_mock_'+str(case),control_steps=2,end_reason='success' if outcome=='SUCCESS' else 'time_limit',policy_identity=PolicyResultIdentity.from_binding(s.policy).model_dump(mode='json'))}
def commit(c,aid,body):return c.post(f'/internal/v1/attempts/{aid}/results:commit',json=body,headers=wh())

def test_catalog_pagination(setup):
    app,c=setup;r=c.get('/v1/projects/project_a/catalog/tasks?limit=1').json();assert len(r['items'])==1 and r['next_cursor']
    second=c.get('/v1/projects/project_a/catalog/tasks',params={'limit':1,'cursor':r['next_cursor']}).json();assert second['items'][0]['release_id']!=r['items'][0]['release_id']
def test_create_evaluation_schema(setup):
    app,c=setup;r=create_eval(c);assert r.status_code==202;job=JobRecord.model_validate(r.json());assert job.progress_total==4 and len(job.attempt_ids)==2
    for aid in job.attempt_ids:RunSpec.model_validate(app.state.store.attempts[aid]['spec'])
def test_idempotent_create(setup):
    _,c=setup;a=create_eval(c,'fixed');b=create_eval(c,'fixed');assert a.json()==b.json()
def test_idempotency_conflict(setup):
    _,c=setup;create_eval(c,'fixed');r=post(c,'/evaluations',{'benchmark_release_id':'benchmark_other_v1','model_id':'model_mock_v1'},'fixed');assert r.status_code==409 and r.json()['code']=='IDEMPOTENCY_CONFLICT'
def test_extra_fields_rejected(setup):
    _,c=setup;r=post(c,'/evaluations',{'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1','image':'evil'});assert r.status_code==422;Problem.model_validate(r.json())
def test_missing_idempotency(setup):
    _,c=setup;r=c.post('/v1/projects/project_a/evaluations',json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'});assert r.status_code==422
@pytest.mark.parametrize('project,token,status',[('project_b','dev:project_a:developer',404),('project_a','bad',401),('project_a','dev:project_a:viewer',403)])
def test_auth_boundaries(setup,project,token,status):
    _,c=setup;r=c.post(f'/v1/projects/{project}/evaluations',headers={'Authorization':'Bearer '+token,'Idempotency-Key':'a'},json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'});assert r.status_code==status

def test_upload_digest_and_immutable(setup):
    _,c=setup;data=b'{"mock":1}';sha=hashlib.sha256(data).hexdigest();r=post(c,'/artifacts:prepare-upload',dict(purpose='WEIGHTS',filename='model.json',media_type='application/json',sha256=sha,size_bytes=len(data)))
    aid=r.json()['artifact']['artifact_id'];assert c.put(f'/mock/storage/project_a/{aid}',content=data).status_code==204
    a=post(c,f'/artifacts/{aid}:complete',{});assert a.json()['state']=='READY'
    assert c.put(f'/mock/storage/project_a/{aid}',content=b'changed').status_code==409

def test_bad_digest_rejected(setup):
    _,c=setup;r=post(c,'/artifacts:prepare-upload',dict(purpose='WEIGHTS',filename='x.json',media_type='application/json',sha256='0'*64,size_bytes=1));aid=r.json()['artifact']['artifact_id'];c.put(f'/mock/storage/project_a/{aid}',content=b'x');assert post(c,f'/artifacts/{aid}:complete',{}).json()['state']=='REJECTED'
def test_model_registration(setup):
    app,c=setup;r=post(c,'/models',app.state.store.seed_model.model_dump(mode='json'));assert r.status_code==202 and r.json()['mock_validation_only']
def test_cross_project_model(setup):
    _,c=setup;r=c.get('/v1/projects/project_b/models/model_mock_v1',headers={'Authorization':'Bearer dev:project_b:developer'});assert r.status_code==404

def test_duplicate_worker_claim(setup):
    app,c=setup;j=create_eval(c).json();aid=j['attempt_ids'][0];a=claim(c,app.state.store,aid);b=claim(c,app.state.store,aid);d=claim(c,app.state.store,aid,'worker_2');assert a.json()==b.json() and d.status_code==409

def test_result_dedup_and_conflict(setup):
    app,c=setup;st=app.state.store;aid=create_eval(c).json()['attempt_ids'][0];f=claim(c,st,aid).json()['fence_token'];body=result_body(st,aid,f)
    assert not commit(c,aid,body).json()['already_committed'];assert commit(c,aid,body).json()['already_committed']
    body['result']['outcome']='TASK_FAILURE';assert commit(c,aid,body).status_code==409

def test_old_fence_and_pending_case_filter(setup):
    app,c=setup;st=app.state.store;aid=create_eval(c).json()['attempt_ids'][0];lease=claim(c,st,aid).json();commit(c,aid,result_body(st,aid,lease['fence_token']));st.attempts[aid]['lease'].expires_at=now()-timedelta(seconds=1)
    new=claim(c,st,aid,'worker_2').json();assert new['lease_generation']==2 and len(new['pending_cases'])==1
    assert commit(c,aid,result_body(st,aid,lease['fence_token'],1)).status_code==409

def test_commit_unassigned_case(setup):
    app,c=setup;st=app.state.store;aid=create_eval(c).json()['attempt_ids'][0];f=claim(c,st,aid).json()['fence_token'];body=result_body(st,aid,f);body['result']['case_id']='case_unassigned';assert commit(c,aid,body).json()['code']=='CASE_NOT_ASSIGNED'

def test_cancel_commit_race(setup):
    app,c=setup;st=app.state.store;j=create_eval(c).json();aid=j['attempt_ids'][0];f=claim(c,st,aid).json()['fence_token'];assert post(c,f'/jobs/{j["job_id"]}:cancel',{}).json()['state']=='CANCEL_REQUESTED';assert commit(c,aid,result_body(st,aid,f)).status_code==409

def test_full_workflow_report(setup):
    app,c=setup;st=app.state.store;j=create_eval(c).json()
    partial=c.get(f'/v1/projects/project_a/jobs/{j["job_id"]}/report').json();assert partial['complete_score'] is None and partial['coverage']==0
    for aid in j['attempt_ids']:
        f=claim(c,st,aid).json()['fence_token']
        for i in range(2):assert commit(c,aid,result_body(st,aid,f,i,'SUCCESS' if i==0 else 'TASK_FAILURE')).status_code==200
        r=c.post(f'/internal/v1/attempts/{aid}:finish',headers=wh(),json={'fence_token':f,'outcome':'COMPLETED'});assert r.status_code==200
    report=EvaluationReport.model_validate(c.get(f'/v1/projects/project_a/jobs/{j["job_id"]}/report').json());assert report.complete_score==.5 and report.coverage==1 and not report.eligible_for_comparison
    assert report.state=='SUCCEEDED' # Execution completion, not 100% task success.

def test_no_finish_with_missing_cases(setup):
    app,c=setup;st=app.state.store;aid=create_eval(c).json()['attempt_ids'][0];f=claim(c,st,aid).json()['fence_token'];r=c.post(f'/internal/v1/attempts/{aid}:finish',headers=wh(),json={'fence_token':f,'outcome':'COMPLETED'});assert r.status_code==409

def test_augmentation_requires_source(setup):
    _,c=setup;r=post(c,'/generations',dict(generation_recipe_id='recipe_augment_mock_v1',compatibility_profile_id='profile_mock_a_v1',target_accepted_episodes=1,max_candidates=2,max_wall_seconds=60,sampler_seed=0));assert r.status_code==409 and r.json()['code']=='SOURCE_DATA_REQUIRED'
def test_script_generation_accepts_no_source(setup):
    _,c=setup;r=post(c,'/generations',dict(generation_recipe_id='recipe_script_mock_v1',compatibility_profile_id='profile_mock_a_v1',target_accepted_episodes=1,max_candidates=2,max_wall_seconds=60,sampler_seed=0));assert r.status_code==202 and r.json()['dataset_id']
def test_invalid_generation_budget(setup):
    _,c=setup;r=post(c,'/generations',dict(generation_recipe_id='recipe_script_mock_v1',compatibility_profile_id='profile_mock_a_v1',target_accepted_episodes=10,max_candidates=2,max_wall_seconds=60,sampler_seed=0));assert r.status_code==422

def session_body():return dict(compatibility_profile_id='profile_mock_a_v1',num_envs=3,preferred_envs_per_shard=2,training_preset_id='training_mock_v1')
def test_session_sharding_and_renew(setup):
    _,c=setup;r=post(c,'/sessions',session_body()).json();assert [x['num_envs'] for x in r['shards']]==[2,1];sid=r['session_id'];g=c.post(f'/v1/projects/project_a/sessions/{sid}:connection').json();assert len(g['shards'])==2
    a=post(c,f'/sessions/{sid}:renew',{'lease_seconds':60},'renew_fixed');b=post(c,f'/sessions/{sid}:renew',{'lease_seconds':60},'renew_fixed');assert a.json()['lease_expires_at']==b.json()['lease_expires_at']
def test_session_no_policy_field(setup):
    _,c=setup;body=session_body();body['model_id']='model_mock_v1';assert post(c,'/sessions',body).status_code==422

def test_closed_session_no_connection(setup):
    _,c=setup;s=post(c,'/sessions',session_body()).json();post(c,f'/sessions/{s["session_id"]}:close',{});r=c.post(f'/v1/projects/project_a/sessions/{s["session_id"]}:connection');assert r.status_code==409

def test_session_quota(setup):
    _,c=setup;b=session_body();b['num_envs']=33;assert post(c,'/sessions',b).status_code==429


def test_worker_result_artifact_roundtrip(setup):
    app,c=setup;st=app.state.store;aid=create_eval(c).json()['attempt_ids'][0];f=claim(c,st,aid).json()['fence_token']
    data=b'{"metrics":[1]}';u=dict(purpose='RESULT',filename='result.json',media_type='application/json',sha256=hashlib.sha256(data).hexdigest(),size_bytes=len(data))
    h=dict(wh(),**{'Idempotency-Key':'worker-upload'})
    r=c.post(f'/internal/v1/attempts/{aid}/artifacts:prepare-upload',headers=h,json={'fence_token':f,'upload':u});assert r.status_code==201
    artifact=r.json()['artifact'];artifact_id=artifact['artifact_id']
    assert c.put(f'/mock/storage/project_a/{artifact_id}',content=data).status_code==204
    r=c.post(f'/internal/v1/attempts/{aid}/artifacts/{artifact_id}:complete',headers=dict(wh(),**{'Idempotency-Key':'worker-complete'}),json={'fence_token':f});assert r.status_code==202 and r.json()['state']=='READY'
    body=result_body(st,aid,f);body['result']['artifact_refs']=[{k:artifact[k] for k in ('artifact_id','sha256','size_bytes')}]
    assert commit(c,aid,body).status_code==200
    case=st.attempts[aid]['spec'].cases[0]
    q=c.get(f'/internal/v1/attempts/{aid}/results/{case.case_id}/{case.repeat_id}',headers=wh());assert q.status_code==200 and q.json()['result']['artifact_refs']

def test_worker_download_only_frozen_inputs(setup):
    app,c=setup;st=app.state.store;aid=create_eval(c).json()['attempt_ids'][0];f=claim(c,st,aid).json()['fence_token'];artifact_id=st.attempts[aid]['policy_spec'].model.weights.artifact_id
    forbidden=c.post(f'/internal/v1/attempts/{aid}/artifacts/{artifact_id}:authorize-download',headers=wh(),json={'fence_token':f});assert forbidden.status_code==403
    bad=c.post(f'/internal/v1/attempts/{aid}/artifacts/unrelated_artifact:authorize-download',headers=wh(),json={'fence_token':f});assert bad.status_code==403


def test_finish_replay_and_immutable_terminal(setup):
    app,c=setup;st=app.state.store;aid=create_eval(c).json()['attempt_ids'][0];f=claim(c,st,aid).json()['fence_token']
    for i in range(2):commit(c,aid,result_body(st,aid,f,i))
    path=f'/internal/v1/attempts/{aid}:finish';body={'fence_token':f,'outcome':'COMPLETED'}
    assert c.post(path,headers=wh(),json=body).status_code==200
    assert c.post(path,headers=wh(),json=body).status_code==200
    body['outcome']='INFRASTRUCTURE_FAILURE'
    assert c.post(path,headers=wh(),json=body).status_code==409
    assert claim(c,st,aid,'another_worker').status_code==409
