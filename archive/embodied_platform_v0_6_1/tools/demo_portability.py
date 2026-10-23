"""Real localhost HTTP/gRPC against CPU MOCKs; no physics engines or robot data."""
import json,os,uuid
import httpx
import numpy as np
from embodied_contracts import simulation_pb2 as p
from embodied_contracts.tensors import encode
from embodied_sdk.client import SimulationClient
BASE=f"http://127.0.0.1:{os.environ.get('MOCK_HTTP_PORT','8080')}"
headers={'Authorization':'Bearer dev:project_a:developer'}
checks=[]
with httpx.Client(timeout=30,headers=headers) as http:
    def post(path,body):
        r=http.post(BASE+'/v1/projects/project_a'+path,json=body,headers={'Idempotency-Key':uuid.uuid4().hex});r.raise_for_status();return r.json()
    for letter in ('a','b'):
        profile=f'profile_portable_mock_{letter}_v1'
        j=post('/generations',dict(generation_recipe_id='recipe_portable_script_mock_v1',compatibility_profile_id=profile,target_accepted_episodes=2,max_candidates=10,max_wall_seconds=120,sampler_seed=7))
        r=http.get(BASE+f'/internal/v1/attempts/{j["attempt_ids"][0]}/run-spec',headers={'Authorization':'Bearer dev-worker'});r.raise_for_status();spec=r.json()
        assert spec['compatibility']['release_id']==profile
        assert spec['runtime']['backend']=='MOCK'
        checks.append({'variant':letter,'generation_task':spec['task']['release_id'],'binding':spec['task_backend_binding']['release_id'],'backend':'MOCK','generation_status':'PLAN_ONLY_NO_DATA'})
        post(f'/jobs/{j["job_id"]}:cancel',{})
        s=post('/sessions',dict(compatibility_profile_id=profile,training_preset_id='training_portable_mock_v1',num_envs=2,preferred_envs_per_shard=2))
        g=post(f'/sessions/{s["session_id"]}:connection',{})['shards'][0]
        ref=p.ShardReference(project_id='project_a',session_id=s['session_id'],shard_id=g['shard_id'],worker_epoch=g['worker_epoch'])
        cli=SimulationClient(g['endpoint'],ref,g['bearer_token'],tls=g['tls_required'])
        def meta():return p.RequestMetadata(shard=ref,request_id='req_'+uuid.uuid4().hex)
        try:
            d=cli.call('DescribeShard',p.DescribeShardRequest(metadata=meta())).descriptor
            assert d.contract_version=='0.6.1' and d.binding.compatibility_profile_id==profile
            assert d.binding.task_backend_binding_id==spec['task_backend_binding']['release_id']
            rr=cli.call('Reset',p.ResetRequest(header=p.CommandHeader(metadata=meta(),command_seq=1),targets=[p.ResetTarget(env_id=e,expected_episode_id='') for e in d.env_ids]))
            assert rr.WhichOneof('outcome')=='result'
            state=rr.result.reset.state
            step=cli.call('Step',p.StepRequest(header=p.CommandHeader(metadata=meta(),command_seq=2),actions=[encode('command',np.ones((2,1),dtype='<f4'))],expected_episode_ids=state.episode_ids,action_mask=[True,True],behavior_policy_version='mock_policy'))
            assert step.result.WhichOneof('outcome')=='step'
            checks[-1]['grpc']='DESCRIBE_BINDING_RESET_STEP_PASS'
        finally:
            cli.close();post(f'/sessions/{s["session_id"]}:close',{})
print(json.dumps({'mock_only':True,'checks':checks,'real_engines_executed':[]},ensure_ascii=False,indent=2))
