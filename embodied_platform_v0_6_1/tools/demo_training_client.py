"""Run after make mock. Real HTTP + gRPC; toy policy, no robotics benchmark."""
import uuid,os
import httpx,numpy as np
from embodied_contracts import simulation_pb2 as p
from embodied_contracts.tensors import encode
from embodied_sdk.client import SimulationClient
BASE=f"http://127.0.0.1:{os.environ.get('MOCK_HTTP_PORT','8080')}/v1/projects/project_a"
headers={'Authorization':'Bearer dev:project_a:developer','Idempotency-Key':uuid.uuid4().hex}
with httpx.Client(timeout=30,headers=headers) as http:
    r=http.post(BASE+'/sessions',json={'compatibility_profile_id':'profile_mock_a_v1','num_envs':2,'preferred_envs_per_shard':2,'training_preset_id':'training_mock_v1'});r.raise_for_status();session=r.json()
    r=http.post(BASE+f'/sessions/{session["session_id"]}:connection');r.raise_for_status();grant=r.json()['shards'][0]
    ref=p.ShardReference(project_id='project_a',session_id=session['session_id'],shard_id=grant['shard_id'],worker_epoch=grant['worker_epoch'])
    cli=SimulationClient(grant['endpoint'],ref,grant['bearer_token'],tls=grant['tls_required'])
    def meta():return p.RequestMetadata(shard=ref,request_id='req_'+uuid.uuid4().hex)
    try:
        d=cli.call('DescribeShard',p.DescribeShardRequest(metadata=meta())).descriptor
        q=p.ResetRequest(header=p.CommandHeader(metadata=meta(),command_seq=d.command_window.next_command_seq),targets=[p.ResetTarget(env_id=e,expected_episode_id='') for e in d.env_ids])
        answer=cli.call('Reset',q)
        if answer.WhichOneof('outcome')!='result':raise RuntimeError(answer)
        state=answer.result.reset.state;seq=answer.result.command_window.next_command_seq
        for _ in range(3):
            mask=[s==p.SLOT_STATE_ACTIVE for s in state.slot_states]
            if not any(mask):break
            q=p.StepRequest(header=p.CommandHeader(metadata=meta(),command_seq=seq),actions=[encode('command',np.ones((len(d.env_ids),1),dtype='<f4'))],expected_episode_ids=state.episode_ids,action_mask=mask,behavior_policy_version='toy_policy_v1')
            # On deadline keep q unchanged and use GetCommandResult; do NOT bump seq.
            answer=cli.call('Step',q)
            if answer.WhichOneof('outcome')!='result' or answer.result.WhichOneof('outcome')!='step':raise RuntimeError(answer)
            state=answer.result.step.state;seq=answer.result.command_window.next_command_seq
            print('steps',list(state.step_indices),'success',list(answer.result.step.success_now))
        print('HTTP->session->gRPC->Reset/Step complete (MOCK ONLY).')
    finally:
        cli.close();http.headers['Idempotency-Key']=uuid.uuid4().hex
        r=http.post(BASE+f'/sessions/{session["session_id"]}:close',json={});r.raise_for_status();print('Close requested:',r.json()['state'])
