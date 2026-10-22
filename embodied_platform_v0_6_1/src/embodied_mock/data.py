"""Actual gRPC server over a toy environment, exercising v1 wire semantics.
NOT LIBERO/physics; deliberately tests sequence/episode/cache/epoch behavior.
"""
from __future__ import annotations
import copy,hashlib,threading,time,uuid
from concurrent.futures import ThreadPoolExecutor
import grpc
import numpy as np
from embodied_contracts import simulation_pb2 as p
from embodied_contracts.tensors import encode,decode

class Reject(Exception):
    def __init__(self,code,message):self.code=code;self.message=message

def ms():return int(time.time()*1000)
def eid():return 'ep_'+uuid.uuid4().hex
class Shard:
    def __init__(self,ref,n=2,horizon=3,reset_capability=p.RESET_CAPABILITY_SUBSET_AT_CONTROL_BOUNDARY,run_spec=None):
        self.run_spec=run_spec
        self.ref=p.ShardReference();self.ref.CopyFrom(ref);self.n=n;self.horizon=horizon;self.reset_capability=reset_capability
        self.lock=threading.RLock();self.next_seq=1;self.ledger={};self.cache={};self.pending=None
        self.states=[p.SLOT_STATE_UNINITIALIZED]*n;self.episodes=['']*n;self.steps=[0]*n;self.x=np.zeros(n);self.last_actions=np.zeros(n)
        self.poisoned=False;self.closed=False;self.lease_expires_ms=ms()+120000
        self.accepted_native_steps=0;self.delay_seconds=0.;self.fail_next=False
    def state(self):
        obs=np.stack([self.x,self.last_actions],axis=1).astype('<f4')
        return p.StateBatch(env_ids=[f'env_{i}' for i in range(self.n)],episode_ids=self.episodes,slot_states=self.states,step_indices=self.steps,sim_times_seconds=[s*.05 for s in self.steps],observation_valid=[x!=p.SLOT_STATE_UNINITIALIZED for x in self.states],observations=[encode('proprio',obs)],task_contexts=[p.PolicyTaskContext(instruction_id='instruction_mock_v1',instruction_text='Move to the mock target.',locale='en',context_version='context_mock_v1') for _ in range(self.n)])
    def window(self):
        return p.CommandWindow(next_command_seq=self.next_seq,in_progress_command_seq=self.pending.command_seq if self.pending else 0,last_completed_command_seq=max(self.ledger.keys(),default=0) if not self.pending else self.pending.command_seq-1,replayable_command_seqs=sorted(self.cache))
    def check_scope(self,ref):
        if (ref.project_id,ref.session_id,ref.shard_id)!=(self.ref.project_id,self.ref.session_id,self.ref.shard_id):raise Reject(p.BUSINESS_ERROR_CODE_INVALID_REQUEST,'scope mismatch')
        if ref.worker_epoch!=self.ref.worker_epoch:raise Reject(p.BUSINESS_ERROR_CODE_STALE_WORKER_EPOCH,'reconnect and reset')
        if self.closed:raise Reject(p.BUSINESS_ERROR_CODE_SESSION_CLOSED,'session closed')
        if ms()>=self.lease_expires_ms:raise Reject(p.BUSINESS_ERROR_CODE_LEASE_EXPIRED,'renew via control plane')
    def err(self,r):
        e=p.BusinessError(code=r.code,message=r.message,physics_effect=p.PHYSICS_EFFECT_NOT_STARTED,recovery_action=p.RECOVERY_ACTION_FIX_REQUEST,next_command_seq=self.next_seq)
        if r.code in (p.BUSINESS_ERROR_CODE_STALE_WORKER_EPOCH,p.BUSINESS_ERROR_CODE_LEASE_EXPIRED,p.BUSINESS_ERROR_CODE_SESSION_CLOSED):
            e.physics_effect=p.PHYSICS_EFFECT_MAY_HAVE_OCCURRED;e.recovery_action=p.RECOVERY_ACTION_RECREATE_SESSION_AND_RESET
        elif r.code==p.BUSINESS_ERROR_CODE_RESULT_EXPIRED:
            e.command_accepted=True;e.physics_effect=p.PHYSICS_EFFECT_MAY_HAVE_OCCURRED;e.recovery_action=p.RECOVERY_ACTION_RESET_SHARD_OR_RECREATE_SESSION
        elif r.code==p.BUSINESS_ERROR_CODE_SHARD_POISONED:
            e.command_accepted=False;e.recovery_action=p.RECOVERY_ACTION_RECREATE_SESSION_AND_RESET
        else:e.command_accepted=False
        return e
    def metadata(self,request_metadata):return p.ResponseMetadata(shard=request_metadata.shard,request_id=request_metadata.request_id,server_unix_time_ms=ms())
    def describe(self,req):
        reply=p.DescribeShardResponse(metadata=self.metadata(req.metadata))
        with self.lock:
            try:self.check_scope(req.metadata.shard)
            except Reject as e:reply.error.CopyFrom(self.err(e));return reply
            desc=p.ShardDescriptor(contract_version='0.6.1',api_version='v1',env_ids=[f'env_{i}' for i in range(self.n)],slot_states=self.states,episode_ids=self.episodes,control_period_seconds=.05,physics_step_seconds=.01,physics_steps_per_control=5,reset_mode=p.RESET_MODE_EXPLICIT,reset_capability=self.reset_capability,state=p.SHARD_STATE_POISONED if self.poisoned else p.SHARD_STATE_READY,minimum_retained_completed_results=1,result_cache_reserved_bytes=33554432)
            desc.binding.compatibility_profile_id='profile_mock_a_v1';desc.binding.task_release_id='task_mock_a_v1';desc.binding.runtime_bundle_release_id='runtime_mock_v1';desc.binding.policy_io_profile_id='io_mock_v1'
            desc.binding.backend='MOCK'
            if self.run_spec is not None:
                spec=self.run_spec
                desc.binding.compatibility_profile_id=spec.compatibility.release_id
                desc.binding.task_release_id=spec.task.release_id
                desc.binding.runtime_bundle_release_id=spec.runtime.release_id
                desc.binding.policy_io_profile_id=spec.io.release_id
                desc.binding.robot_profile_id=spec.compatibility.robot_profile_id
                desc.binding.controller_profile_id=spec.compatibility.controller_profile_id
                desc.binding.task_backend_binding_id=spec.task_backend_binding.release_id if spec.task_backend_binding else ''
                desc.binding.backend=spec.runtime.backend

            desc.observation_specs.add(name='proprio',dtype=p.TENSOR_DTYPE_FLOAT32,shape=[self.n,2],finite_only=True)
            a=desc.action_specs.add(name='command',dtype=p.TENSOR_DTYPE_FLOAT32,shape=[self.n,1],finite_only=True);a.lower_bound.CopyFrom(encode('lower',np.array(-1,dtype='<f4')));a.upper_bound.CopyFrom(encode('upper',np.array(1,dtype='<f4')))
            desc.limits.CopyFrom(p.TransportLimits(max_request_bytes=33554432,max_response_bytes=33554432,max_tensor_bytes=33554432,max_tensor_count=16,max_tensor_rank=8,max_envs_per_shard=self.n,max_inflight_mutating_commands=1,max_queued_mutating_commands=0,max_commands_per_epoch=1000000))
            desc.lease_and_budget.CopyFrom(p.LeaseBudgetSnapshot(lease_expires_at_unix_ms=self.lease_expires_ms,session_hard_deadline_unix_ms=self.lease_expires_ms,recommended_heartbeat_seconds=30,lease_ttl_seconds=120))
            desc.command_window.CopyFrom(self.window());reply.descriptor.CopyFrom(desc);return reply
    def validate(self,kind,req):
        if kind=='Reset':
            ids=[t.env_id for t in req.targets]
            expected=[f'env_{i}' for i in range(self.n) if f'env_{i}' in ids]
            if not ids or ids!=expected:raise Reject(p.BUSINESS_ERROR_CODE_INVALID_REQUEST,'reset targets must be unique in slot order')
            if self.reset_capability==p.RESET_CAPABILITY_FULL_SHARD_ONLY and len(ids)!=self.n:raise Reject(p.BUSINESS_ERROR_CODE_SUBSET_RESET_UNSUPPORTED,'full shard reset only')
            for t in req.targets:
                i=int(t.env_id.split('_')[1])
                if t.expected_episode_id!=self.episodes[i]:raise Reject(p.BUSINESS_ERROR_CODE_EPISODE_MISMATCH,'reset episode mismatch')
                if t.case_set_id and t.HasField('seed'):raise Reject(p.BUSINESS_ERROR_CODE_INVALID_REQUEST,'fixed case seed cannot be overridden')
                if bool(t.case_id)!=bool(t.case_set_id):raise Reject(p.BUSINESS_ERROR_CODE_INVALID_REQUEST,'case_set and case_id required together')
                if t.case_set_id and (t.case_set_id!='cases_mock_train_v1' or t.case_id not in ('case_0000','case_0001')):raise Reject(p.BUSINESS_ERROR_CODE_INVALID_REQUEST,'case is not authorized for this session')
            return None
        if len(req.actions)!=1 or req.actions[0].name!='command':raise Reject(p.BUSINESS_ERROR_CODE_INVALID_TENSOR,'expected command tensor')
        try:a=decode(req.actions[0],shape=(self.n,1),dtype=p.TENSOR_DTYPE_FLOAT32)
        except ValueError as e:raise Reject(p.BUSINESS_ERROR_CODE_INVALID_TENSOR,str(e))
        if not np.isfinite(a).all():raise Reject(p.BUSINESS_ERROR_CODE_INVALID_TENSOR,'non-finite action')
        if list(req.expected_episode_ids)!=self.episodes:raise Reject(p.BUSINESS_ERROR_CODE_EPISODE_MISMATCH,'step episode mismatch')
        mask=[s==p.SLOT_STATE_ACTIVE for s in self.states]
        if list(req.action_mask)!=mask:raise Reject(p.BUSINESS_ERROR_CODE_INVALID_ACTION_MASK,'mask must equal all active slots')
        if not any(mask):raise Reject(p.BUSINESS_ERROR_CODE_NO_ACTIVE_ENVIRONMENTS,'reset first')
        if np.any(np.abs(a[np.array(mask)])>1):raise Reject(p.BUSINESS_ERROR_CODE_ACTION_OUT_OF_BOUNDS,'registered bounds [-1,1]')
        return a.copy()
    def command(self,kind,req):
        cls=p.ResetResponse if kind=='Reset' else p.StepResponse
        response=cls(metadata=self.metadata(req.header.metadata))
        semantic=type(req)();semantic.CopyFrom(req);semantic.header.metadata.request_id=''
        fingerprint=hashlib.sha256(kind.encode()+b'\0'+semantic.SerializeToString(deterministic=True)).hexdigest();seq=req.header.command_seq
        with self.lock:
            try:
                self.check_scope(req.header.metadata.shard)
                if seq in self.ledger:
                    if self.ledger[seq]!=fingerprint:raise Reject(p.BUSINESS_ERROR_CODE_SEQUENCE_CONFLICT,'same seq, different command')
                    if self.pending and self.pending.command_seq==seq:response.pending.CopyFrom(self.pending);return response
                    if seq in self.cache:response.result.CopyFrom(self.cache[seq]);return response
                    raise Reject(p.BUSINESS_ERROR_CODE_RESULT_EXPIRED,'accepted result evicted; do not execute again')
                if self.poisoned:raise Reject(p.BUSINESS_ERROR_CODE_SHARD_POISONED,'replace shard epoch')
                if self.pending:raise Reject(p.BUSINESS_ERROR_CODE_SHARD_BUSY,'one in-flight command')
                if seq!=self.next_seq:raise Reject(p.BUSINESS_ERROR_CODE_OUT_OF_ORDER,'unexpected command sequence')
                if seq>1000000:raise Reject(p.BUSINESS_ERROR_CODE_LIMIT_EXCEEDED,'epoch command budget')
                actions=self.validate(kind,req)
            except Reject as e:response.error.CopyFrom(self.err(e));return response
            started=ms();clock=time.monotonic();self.ledger[seq]=fingerprint;self.next_seq+=1;self.cache.clear()
            self.pending=p.CommandPending(command_seq=seq,accepted_at_unix_ms=started,payload_sha256=fingerprint,command_window=self.window())
        # This work deliberately survives client deadline/cancellation after acceptance.
        time.sleep(self.delay_seconds)
        result=p.CommandResult(command_seq=seq,accepted_at_unix_ms=started,payload_sha256=fingerprint)
        with self.lock:
            try:
                if self.fail_next:
                    self.fail_next=False;self.accepted_native_steps+=1
                    raise RuntimeError('injected failure after possible physics effect')
                if kind=='Reset':
                    prev=list(self.episodes);interrupted=[False]*self.n;applied=[False]*self.n;seeds=[0]*self.n
                    for t in req.targets:
                        i=int(t.env_id.split('_')[1]);interrupted[i]=self.states[i]==p.SLOT_STATE_ACTIVE;applied[i]=True;seeds[i]=t.seed if t.HasField('seed') else i
                        self.x[i]=0;self.last_actions[i]=0;self.steps[i]=0;self.episodes[i]=eid();self.states[i]=p.SLOT_STATE_ACTIVE
                    result.reset.CopyFrom(p.ResetResult(state=self.state(),reset_applied=applied,realized_seeds=seeds,previous_episode_ids=prev,interrupted_previous_episode=interrupted))
                else:
                    mask=list(req.action_mask);reward=[0.]*self.n;term=[False]*self.n;trunc=[False]*self.n;success=[False]*self.n;reasons=['']*self.n
                    for i,on in enumerate(mask):
                        if not on:continue
                        self.accepted_native_steps+=1;self.x[i]+=float(actions[i,0])*.05;self.last_actions[i]=float(actions[i,0]);self.steps[i]+=1
                        success[i]=self.x[i]>=.1-1e-7;reward[i]=float(success[i]);term[i]=success[i];trunc[i]=self.steps[i]>=self.horizon and not term[i]
                        if term[i] or trunc[i]:self.states[i]=p.SLOT_STATE_DONE;reasons[i]='success' if term[i] else 'time_limit'
                    result.step.CopyFrom(p.StepResult(state=self.state(),rewards=reward,terminated=term,truncated=trunc,valid_transition=mask,end_reasons=reasons,behavior_policy_version=req.behavior_policy_version,success_now=success,success_valid=mask))
            except Exception:
                self.poisoned=True
                result.failure.CopyFrom(p.BusinessError(code=p.BUSINESS_ERROR_CODE_EXECUTION_INTERRUPTED,message='execution outcome uncertain; no partial transition emitted',command_accepted=True,physics_effect=p.PHYSICS_EFFECT_MAY_HAVE_OCCURRED,recovery_action=p.RECOVERY_ACTION_RECREATE_SESSION_AND_RESET,next_command_seq=self.next_seq))
            result.completed_at_unix_ms=ms();result.command_wall_time_seconds=time.monotonic()-clock;self.pending=None;self.cache[seq]=result;result.command_window.CopyFrom(self.window());response.result.CopyFrom(result);return response
    def query(self,req):
        reply=p.GetCommandResultResponse(metadata=self.metadata(req.metadata))
        with self.lock:
            try:self.check_scope(req.metadata.shard)
            except Reject as e:reply.error.CopyFrom(self.err(e));return reply
            seq=req.command_seq
            if seq<=0:reply.error.CopyFrom(self.err(Reject(p.BUSINESS_ERROR_CODE_INVALID_REQUEST,'positive sequence required')));return reply
            c=p.CachedCommandResult(command_seq=seq,command_window=self.window())
            if self.pending and seq==self.pending.command_seq:c.status=p.RESULT_CACHE_STATUS_IN_PROGRESS;c.pending.CopyFrom(self.pending)
            elif seq in self.cache:c.status=p.RESULT_CACHE_STATUS_COMPLETED;c.result.CopyFrom(self.cache[seq])
            elif seq in self.ledger:c.status=p.RESULT_CACHE_STATUS_EXPIRED
            else:c.status=p.RESULT_CACHE_STATUS_NOT_SEEN
            reply.cache.CopyFrom(c);return reply

METHODS={'DescribeShard':(p.DescribeShardRequest,p.DescribeShardResponse),'Reset':(p.ResetRequest,p.ResetResponse),'Step':(p.StepRequest,p.StepResponse),'GetCommandResult':(p.GetCommandResultRequest,p.GetCommandResultResponse)}
class Service:
    def __init__(self,lookup):self.lookup=lookup
    def invoke(self,method,req,context):
        auth=dict(context.invocation_metadata()).get('authorization','')
        if auth!='Bearer dev-data':context.abort(grpc.StatusCode.UNAUTHENTICATED,'development token required')
        meta=req.header.metadata if method in ('Reset','Step') else req.metadata
        shard=self.lookup(meta.shard)
        if shard is None:context.abort(grpc.StatusCode.NOT_FOUND,'shard not visible')
        if method=='DescribeShard':return shard.describe(req)
        if method=='GetCommandResult':return shard.query(req)
        return shard.command(method,req)
def server(lookup,address='127.0.0.1:0'):
    srv=grpc.server(ThreadPoolExecutor(max_workers=8),options=[('grpc.max_receive_message_length',33554432),('grpc.max_send_message_length',33554432)])
    service=Service(lookup);handlers={}
    for name,(rq,rp) in METHODS.items():
        handlers[name]=grpc.unary_unary_rpc_method_handler(lambda request,context,n=name:service.invoke(n,request,context),request_deserializer=rq.FromString,response_serializer=rp.SerializeToString)
    srv.add_generic_rpc_handlers((grpc.method_handlers_generic_handler('embodiedsim.v1.SimulationDataPlane',handlers),));port=srv.add_insecure_port(address);srv.start();return srv,port
