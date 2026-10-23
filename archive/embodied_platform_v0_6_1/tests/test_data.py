import threading,time
import grpc,numpy as np,pytest
from embodied_contracts import simulation_pb2 as p
from embodied_contracts.tensors import encode,decode
from embodied_mock.data import Shard,server
from embodied_sdk.client import SimulationClient

@pytest.fixture
def shard():return Shard(p.ShardReference(project_id='project_a',session_id='session_test',shard_id='shard_test',worker_epoch='epoch_test'),n=2)
def meta(s,trace='trace_1'):return p.RequestMetadata(shard=s.ref,request_id=trace)
def reset(s,seq=1,targets=None):
    return p.ResetRequest(header=p.CommandHeader(metadata=meta(s),command_seq=seq),targets=targets or [p.ResetTarget(env_id=f'env_{i}',expected_episode_id=s.episodes[i],seed=i) for i in range(s.n)])
def step(s,seq,values=(1.,1.)):
    return p.StepRequest(header=p.CommandHeader(metadata=meta(s),command_seq=seq),actions=[encode('command',np.array(values,dtype='<f4').reshape(s.n,1))],expected_episode_ids=s.episodes,action_mask=[x==p.SLOT_STATE_ACTIVE for x in s.states],behavior_policy_version='behavior_1')
def query(s,seq):return s.query(p.GetCommandResultRequest(metadata=meta(s),command_seq=seq))
def test_initial_descriptor(shard):
    d=shard.describe(p.DescribeShardRequest(metadata=meta(shard))).descriptor
    assert d.contract_version=='0.6.1' and list(d.action_specs[0].shape)==[2,1] and d.command_window.next_command_seq==1

def test_reset_and_step(shard):
    r=shard.command('Reset',reset(shard));assert r.result.reset.state.step_indices==[0,0]
    r=shard.command('Step',step(shard,2));assert r.result.step.valid_transition==[True,True];assert np.allclose(decode(r.result.step.state.observations[0])[:,0],.05)

def test_same_command_replay_with_new_trace(shard):
    shard.command('Reset',reset(shard));q=step(shard,2);r=shard.command('Step',q);q.header.metadata.request_id='trace_new';rr=shard.command('Step',q)
    assert r.result.SerializeToString()==rr.result.SerializeToString() and shard.accepted_native_steps==2

def test_same_sequence_different_command(shard):
    shard.command('Reset',reset(shard));q=step(shard,2);shard.command('Step',q);q.behavior_policy_version='different';assert shard.command('Step',q).error.code==p.BUSINESS_ERROR_CODE_SEQUENCE_CONFLICT

def test_shared_reset_step_sequence(shard):
    shard.command('Reset',reset(shard));assert shard.command('Step',step(shard,3)).error.code==p.BUSINESS_ERROR_CODE_OUT_OF_ORDER

def test_validation_does_not_consume_sequence(shard):
    shard.command('Reset',reset(shard));q=step(shard,2,values=(2.,0.));r=shard.command('Step',q);assert r.error.command_accepted is False and shard.next_seq==2;assert shard.command('Step',step(shard,2)).WhichOneof('outcome')=='result'
@pytest.mark.parametrize('value',[float('nan'),float('inf'),float('-inf')])
def test_nonfinite_action(shard,value):
    shard.command('Reset',reset(shard));r=shard.command('Step',step(shard,2,(value,0.)));assert r.error.code==p.BUSINESS_ERROR_CODE_INVALID_TENSOR

def test_shape_and_byte_validation(shard):
    shard.command('Reset',reset(shard));q=step(shard,2);q.actions[0].data=b'a';assert shard.command('Step',q).error.code==p.BUSINESS_ERROR_CODE_INVALID_TENSOR

def test_active_mask_exact(shard):
    shard.command('Reset',reset(shard));q=step(shard,2);q.action_mask[1]=False;assert shard.command('Step',q).error.code==p.BUSINESS_ERROR_CODE_INVALID_ACTION_MASK

def test_terminal_cache_and_mixed_active(shard):
    shard.command('Reset',reset(shard));shard.command('Step',step(shard,2,(1.,0.)));r=shard.command('Step',step(shard,3,(1.,0.)));assert r.result.step.terminated==[True,False]
    terminal=decode(r.result.step.state.observations[0])[0].copy();r=shard.command('Step',step(shard,4,(0.,0.)));assert r.result.step.valid_transition==[False,True] and r.result.step.truncated==[False,True];assert np.array_equal(terminal,decode(r.result.step.state.observations[0])[0])

def test_subset_reset_preserves_other_active(shard):
    shard.command('Reset',reset(shard));shard.command('Step',step(shard,2));old=shard.x[1];old_id=shard.episodes[1]
    target=p.ResetTarget(env_id='env_0',expected_episode_id=shard.episodes[0],seed=3);r=shard.command('Reset',reset(shard,3,[target]));assert r.result.reset.interrupted_previous_episode==[True,False];assert shard.x[1]==old and shard.episodes[1]==old_id

def test_full_shard_only_rejects_subset(shard):
    shard.reset_capability=p.RESET_CAPABILITY_FULL_SHARD_ONLY;target=p.ResetTarget(env_id='env_0');assert shard.command('Reset',reset(shard,1,[target])).error.code==p.BUSINESS_ERROR_CODE_SUBSET_RESET_UNSUPPORTED

def test_episode_mismatch(shard):
    shard.command('Reset',reset(shard));q=step(shard,2);q.expected_episode_ids[0]='ep_stale';assert shard.command('Step',q).error.code==p.BUSINESS_ERROR_CODE_EPISODE_MISMATCH

def test_stale_epoch_not_not_seen(shard):
    req=p.GetCommandResultRequest(metadata=meta(shard),command_seq=1);req.metadata.shard.worker_epoch='epoch_old';r=shard.query(req);assert r.error.code==p.BUSINESS_ERROR_CODE_STALE_WORKER_EPOCH and not r.error.HasField('command_accepted')

def test_result_expired_never_reexecutes(shard):
    old=reset(shard);shard.command('Reset',old);shard.command('Step',step(shard,2));assert query(shard,1).cache.status==p.RESULT_CACHE_STATUS_EXPIRED
    assert shard.command('Reset',old).error.code==p.BUSINESS_ERROR_CODE_RESULT_EXPIRED;assert shard.accepted_native_steps==2

def test_pending_and_busy(shard):
    shard.delay_seconds=.1;q=reset(shard);t=threading.Thread(target=lambda:shard.command('Reset',q));t.start();time.sleep(.03)
    assert query(shard,1).cache.status==p.RESULT_CACHE_STATUS_IN_PROGRESS
    assert shard.command('Reset',q).WhichOneof('outcome')=='pending'
    r=shard.command('Step',step(shard,2));assert r.error.code==p.BUSINESS_ERROR_CODE_SHARD_BUSY;t.join()

def test_poison_and_cached_failure(shard):
    shard.command('Reset',reset(shard));shard.fail_next=True;r=shard.command('Step',step(shard,2));assert r.result.WhichOneof('outcome')=='failure' and r.result.failure.command_accepted
    assert query(shard,2).cache.result.failure.physics_effect==p.PHYSICS_EFFECT_MAY_HAVE_OCCURRED
    assert shard.command('Step',step(shard,3)).error.code==p.BUSINESS_ERROR_CODE_SHARD_POISONED

def test_untrusted_fixed_cases_rejected(shard):
    q=reset(shard);q.targets[0].case_set_id='cases_test_holdout';q.targets[0].case_id='case_0000';assert shard.command('Reset',q).error.code==p.BUSINESS_ERROR_CODE_INVALID_REQUEST

def test_lease_expiry(shard):
    shard.lease_expires_ms=1;assert shard.command('Reset',reset(shard)).error.code==p.BUSINESS_ERROR_CODE_LEASE_EXPIRED

def test_grpc_wire_and_deadline_recovery(shard):
    srv,port=server(lambda ref:shard);client=SimulationClient(f'127.0.0.1:{port}',shard.ref,'dev-data',tls=False)
    try:
        d=client.call('DescribeShard',p.DescribeShardRequest(metadata=meta(shard)));assert d.descriptor.contract_version=='0.6.1'
        client.call('Reset',reset(shard));shard.delay_seconds=.15;q=step(shard,2)
        with pytest.raises(grpc.RpcError) as exc:client.call('Step',q,timeout=.02)
        assert exc.value.code()==grpc.StatusCode.DEADLINE_EXCEEDED
        time.sleep(.2);r=client.call('GetCommandResult',p.GetCommandResultRequest(metadata=meta(shard),command_seq=2));assert r.cache.status==p.RESULT_CACHE_STATUS_COMPLETED and shard.accepted_native_steps==2
        rr=client.call('Step',q);assert rr.result.step.state.step_indices==[1,1] and shard.accepted_native_steps==2
    finally:client.close();srv.stop(0).wait()

def test_grpc_auth_rejection(shard):
    srv,port=server(lambda ref:shard);client=SimulationClient(f'127.0.0.1:{port}',shard.ref,'wrong',tls=False)
    try:
        with pytest.raises(grpc.RpcError) as exc:client.call('DescribeShard',p.DescribeShardRequest(metadata=meta(shard)))
        assert exc.value.code()==grpc.StatusCode.UNAUTHENTICATED
    finally:client.close();srv.stop(0).wait()


def test_poison_error_requests_recreation(shard):
    shard.poisoned=True;r=shard.command('Reset',reset(shard));assert r.error.recovery_action==p.RECOVERY_ACTION_RECREATE_SESSION_AND_RESET and r.error.command_accepted is False
