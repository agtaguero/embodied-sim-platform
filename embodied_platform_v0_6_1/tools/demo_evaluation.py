"""Run after make mock. Simulate Worker claim/commit using synthetic outcomes."""
import uuid,os
import httpx
from embodied_mock.fixtures import digest
from embodied_contracts.models import RemotePolicyBinding,PolicyResultIdentity
BASE=f"http://127.0.0.1:{os.environ.get('MOCK_HTTP_PORT','8080')}"
with httpx.Client(timeout=30) as c:
    c.headers.update({'Authorization':'Bearer dev:project_a:developer','Idempotency-Key':uuid.uuid4().hex})
    r=c.post(BASE+'/v1/projects/project_a/evaluations',json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'});r.raise_for_status();job=r.json()
    for aid in job['attempt_ids']:
        wh={'Authorization':'Bearer dev-worker'};r=c.get(BASE+f'/internal/v1/attempts/{aid}/run-spec',headers=wh);r.raise_for_status();s=r.json();sha=digest(s)
        r=c.post(BASE+f'/internal/v1/attempts/{aid}:claim',headers=wh,json={'instance_id':'worker_demo','pod_uid':'demo','run_spec_sha256':sha});r.raise_for_status();f=r.json()['fence_token']
        for i,case in enumerate(s['cases']):
            result={'run_id':job['job_id'],'member_id':s['member_id'],'compatibility_profile_id':s['compatibility']['release_id'],'case_id':case['case_id'],'repeat_id':case['repeat_id'],'outcome':'SUCCESS' if i%2==0 else 'TASK_FAILURE','episode_id':'episode_'+uuid.uuid4().hex,'control_steps':2,'end_reason':'mock_end','policy_identity':PolicyResultIdentity.from_binding(RemotePolicyBinding.model_validate(s['policy'])).model_dump(mode='json')}
            r=c.post(BASE+f'/internal/v1/attempts/{aid}/results:commit',headers=wh,json={'fence_token':f,'run_spec_sha256':sha,'result':result});r.raise_for_status()
        r=c.post(BASE+f'/internal/v1/attempts/{aid}:finish',headers=wh,json={'fence_token':f,'outcome':'COMPLETED'});r.raise_for_status()
    r=c.get(BASE+f'/v1/projects/project_a/jobs/{job["job_id"]}/report');r.raise_for_status();print(r.json())
