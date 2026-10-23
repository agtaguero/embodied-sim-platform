"""CPU policy-service reference double. No real model/engine/K8s implementation.
Tracks episode history, chunk consumption, RNG and lost-response replay separately
from the environment process. Production auth, backend warmup and compute watchdog
remain explicit release gates.
"""
from __future__ import annotations
import argparse, hashlib, threading, time, uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
import grpc
import numpy as np
from embodied_contracts import policy_pb2 as p
from embodied_contracts.models import PolicyWorkerSpec
from embodied_contracts.tensors import encode as env_encode, decode

METHODS=('Describe','OpenEpisode','Act','GetActionResult','CloseEpisode')

from embodied_contracts.policy_wire import encode, binding_message, scope_message, fingerprint

def err(code,detail='',accepted=False,recovery='FIX_REQUEST'):
    x=p.Error(code=code,detail=detail or code,recovery_action=recovery)
    if accepted is not None:x.command_accepted=accepted
    return x

@dataclass
class Episode:
    context_id:str
    env_id:str
    episode_id:str
    seed:int
    rng:object
    next_seq:int=1
    in_progress:int=0
    fingerprints:dict=field(default_factory=dict)
    cached:object=None
    closed:bool=False
    poisoned:bool=False
    history:list=field(default_factory=list)
    pending_chunk:object=None
    offset:int=0
    chunk_id:str=''
    language:object=None
    received_frames:int=0
    prediction_calls:int=0

class PolicyCore:
    def __init__(self,spec:PolicyWorkerSpec):
        self.spec=spec;self.scope=scope_message(spec);self.binding=binding_message(spec)
        self.lock=threading.RLock();self.model_lock=threading.Lock()
        self.episodes={};self.keys={};self.live_env={}
        self.delay_seconds=0.;self.fail_next=False
        self.max_contexts=spec.binding.resources.envs_per_shard
        self.max_tombstones=100000
        self.dtype_numbers={'BOOL':p.BOOL,'UINT8':p.UINT8,'INT32':p.INT32,'INT64':p.INT64,'FLOAT32':p.FLOAT32,'FLOAT64':p.FLOAT64}

    def scope_error(self,h):
        if h.scope!=self.scope:
            return err('POLICY_SCOPE_MISMATCH',accepted=None,recovery='ABORT_EPISODE_AND_RESTART_PAIR')
        return None

    def context(self,q):
        e=self.scope_error(q.header)
        if e:return None,e
        c=self.episodes.get(q.context_id)
        if c is None:return None,err('CONTEXT_NOT_FOUND',recovery='ABORT_EPISODE_AND_RESTART_PAIR')
        if (q.episode.env_id,q.episode.episode_id)!=(c.env_id,c.episode_id):
            return None,err('EPISODE_MISMATCH',recovery='ABORT_EPISODE_AND_RESTART_PAIR')
        return c,None

    def Describe(self,q):
        e=self.scope_error(q.header)
        if e:return p.DescribeResponse(error=e)
        b=self.spec.binding
        return p.DescribeResponse(descriptor=p.Descriptor(protocol_version='1.0.0',scope=self.scope,binding=self.binding,
            max_contexts=self.max_contexts,max_request_bytes=b.resources.max_request_bytes,max_response_bytes=b.resources.max_response_bytes,
            prediction_horizon=b.adapter.prediction_horizon,execution_horizon=b.adapter.execution_horizon,
            action_space='ENVIRONMENT_COMMAND'))

    def OpenEpisode(self,q):
        with self.lock:
            e=self.scope_error(q.header)
            if e:return p.OpenEpisodeResponse(error=e)
            if not q.episode.env_id or not q.episode.episode_id:return p.OpenEpisodeResponse(error=err('INVALID_EPISODE'))
            key=(q.episode.env_id,q.episode.episode_id)
            if key in self.keys:
                c=self.episodes[self.keys[key]]
                if c.seed!=q.policy_seed:return p.OpenEpisodeResponse(error=err('OPEN_CONFLICT'))
                if c.closed:return p.OpenEpisodeResponse(error=err('CONTEXT_CLOSED',recovery='NEW_EPISODE_REQUIRED'))
            else:
                if q.episode.env_id in self.live_env:return p.OpenEpisodeResponse(error=err('ENV_CONTEXT_EXISTS'))
                if len(self.live_env)>=self.max_contexts or len(self.keys)>=self.max_tombstones:
                    return p.OpenEpisodeResponse(error=err('CONTEXT_CAPACITY',recovery='CLOSE_CONTEXT_OR_RESTART_PAIR'))
                c=Episode('ctx_'+uuid.uuid4().hex,*key,q.policy_seed,np.random.default_rng(q.policy_seed))
                self.episodes[c.context_id]=c;self.keys[key]=c.context_id;self.live_env[c.env_id]=c.context_id
            return p.OpenEpisodeResponse(opened=p.Opened(context_id=c.context_id,episode=q.episode,next_inference_seq=c.next_seq))

    def _validate_frame(self,q):
        if q.ByteSize()>self.spec.binding.resources.max_request_bytes:raise ValueError('message budget')
        fields={x.name:x for x in q.observations}
        definitions={x.name:x for x in self.spec.io.observations}
        if len(fields)!=len(q.observations) or fields.keys()!=definitions.keys():raise ValueError('observation allowlist mismatch')
        values={}
        for name,decl in definitions.items():
            values[name]=decode(fields[name],shape=decl.shape_per_env,dtype=self.dtype_numbers[decl.dtype]).copy()
            if values[name].dtype.kind=='f' and not np.isfinite(values[name]).all():raise ValueError('nonfinite input')
        return values

    def Act(self,q):
        with self.lock:
            c,e=self.context(q)
            if e:return p.ActResponse(error=e)
            if c.closed:return p.ActResponse(error=err('CONTEXT_CLOSED',recovery='NEW_EPISODE_REQUIRED'))
            seq=q.inference_seq;fp=fingerprint(q)
            if seq in c.fingerprints:
                if c.fingerprints[seq]!=fp:return p.ActResponse(error=err('INFERENCE_SEQUENCE_CONFLICT'))
                if c.in_progress==seq:return p.ActResponse(pending=p.Pending(inference_seq=seq,payload_sha256=fp))
                if c.cached is not None and seq==c.next_seq-1:return c.cached
                return p.ActResponse(error=err('RESULT_EXPIRED',accepted=True,recovery='ABORT_EPISODE_AND_RESTART_PAIR'))
            if c.poisoned:return p.ActResponse(error=err('CONTEXT_POISONED',recovery='ABORT_EPISODE_AND_RESTART_PAIR'))
            if c.in_progress:return p.ActResponse(error=err('POLICY_BUSY',recovery='QUERY_EXISTING_REQUEST'))
            if seq!=c.next_seq or q.control_step!=seq-1:return p.ActResponse(error=err('INFERENCE_OUT_OF_ORDER'))
            if seq>self.spec.binding.execution_profile.max_episode_commands:return p.ActResponse(error=err('COMMAND_BUDGET'))
            try:values=self._validate_frame(q)
            except ValueError as exc:return p.ActResponse(error=err('INVALID_OBSERVATION',str(exc)))
            lang=(q.task_context.instruction_id,q.task_context.instruction_text,q.task_context.locale,q.task_context.context_version)
            if c.language and lang[:3]!=c.language[:3] and lang[3]==c.language[3]:
                return p.ActResponse(error=err('CONTEXT_VERSION_REQUIRED'))
            c.fingerprints[seq]=fp;c.in_progress=seq;c.cached=None
        # Accepted work is owned by the server, not by the client's transport deadline.
        try:
            if self.delay_seconds:time.sleep(self.delay_seconds)
            with self.model_lock:
                with self.lock:
                    if c.language and lang[3]!=c.language[3]:
                        c.history=[];c.pending_chunk=None;c.offset=0
                    c.language=lang
                    h=self.spec.binding.adapter.observation_history
                    if not c.history:c.history=[values]*h
                    else:c.history=(c.history+[values])[-h:]
                    c.received_frames+=1
                    compute_ns=0
                    if c.pending_chunk is None or c.offset>=self.spec.binding.adapter.execution_horizon:
                        started=time.monotonic_ns()
                        if self.fail_next:
                            self.fail_next=False;raise RuntimeError('mock deterministic policy error')
                        horizon=self.spec.binding.adapter.prediction_horizon
                        shape=self.spec.io.action.shape_per_env
                        lo=np.asarray(self.spec.io.lower_bound,dtype='<f4').reshape(shape)
                        hi=np.asarray(self.spec.io.upper_bound,dtype='<f4').reshape(shape)
                        # A deliberately simple stochastic policy, not a trained checkpoint.
                        unit=c.rng.uniform(.875,1.,size=(horizon,*shape))
                        c.pending_chunk=(lo+(hi-lo)*unit).astype('<f4')
                        c.offset=0;c.chunk_id=f'{c.context_id}:{seq}';c.prediction_calls+=1
                        compute_ns=time.monotonic_ns()-started
                    action=c.pending_chunk[c.offset].copy();offset=c.offset;c.offset+=1
                    if not np.isfinite(action).all():raise RuntimeError('nonfinite action')
                    tensor=encode(self.spec.io.action.name,action)
                    response=p.ActResponse(action=p.Action(context_id=c.context_id,episode=q.episode,inference_seq=seq,
                        control_step=q.control_step,environment_action=tensor,binding=self.binding,payload_sha256=fp,
                        next_inference_seq=seq+1,chunk_id=c.chunk_id,chunk_offset=offset,prediction_compute_ns=compute_ns))
        except Exception as exc:
            with self.lock:c.poisoned=True
            response=p.ActResponse(error=err('POLICY_ERROR',str(exc),True,'END_EPISODE_AS_POLICY_ERROR'))
        with self.lock:
            c.cached=response;c.next_seq+=1;c.in_progress=0
            return response

    def GetActionResult(self,q):
        with self.lock:
            c,e=self.context(q)
            if e:return p.GetActionResultResponse(error=e)
            seq=q.inference_seq
            if seq==0:return p.GetActionResultResponse(error=err('INFERENCE_OUT_OF_ORDER'))
            if seq==c.in_progress:
                result=p.CachedResult(status=p.IN_PROGRESS,pending=p.Pending(inference_seq=seq,payload_sha256=c.fingerprints[seq]))
            elif c.cached is not None and seq==c.next_seq-1:
                if c.cached.WhichOneof('outcome')=='action':result=p.CachedResult(status=p.COMPLETED,action=c.cached.action)
                else:result=p.CachedResult(status=p.COMPLETED,failure=c.cached.error)
            elif seq in c.fingerprints:result=p.CachedResult(status=p.EXPIRED)
            else:result=p.CachedResult(status=p.NOT_SEEN)
            return p.GetActionResultResponse(cache=result)

    def CloseEpisode(self,q):
        with self.lock:
            c,e=self.context(q)
            if e:return p.CloseEpisodeResponse(error=e)
            if c.in_progress:return p.CloseEpisodeResponse(error=err('POLICY_BUSY',recovery='QUERY_EXISTING_REQUEST'))
            was=c.closed;c.closed=True;c.history=[];c.pending_chunk=None
            if self.live_env.get(c.env_id)==c.context_id:self.live_env.pop(c.env_id)
            return p.CloseEpisodeResponse(closed=p.Closed(context_id=c.context_id,already_closed=was))


def server(core,port=0,token='dev-policy',host='127.0.0.1'):
    """Insecure loopback-only Mock transport; production must use TLS + scoped tokens."""
    if host not in ('127.0.0.1','::1'):raise ValueError('Mock policy server only binds loopback')
    pool=ThreadPoolExecutor(max_workers=max(8,core.max_contexts*2+4))
    srv=grpc.server(pool,options=[('grpc.max_receive_message_length',33554432),('grpc.max_send_message_length',33554432)])
    handlers={}
    for name in METHODS:
        def invoke(request,context,name=name):
            if dict(context.invocation_metadata()).get('authorization')!='Bearer '+token:
                context.abort(grpc.StatusCode.UNAUTHENTICATED,'Mock policy credential required')
            return getattr(core,name)(request)
        rq=getattr(p,name+'Request');rp=getattr(p,name+'Response')
        handlers[name]=grpc.unary_unary_rpc_method_handler(invoke,request_deserializer=rq.FromString,response_serializer=rp.SerializeToString)
    srv.add_generic_rpc_handlers([grpc.method_handlers_generic_handler('embodiedpolicy.v1.PolicyInference',handlers)])
    bound=srv.add_insecure_port(f'{host}:{port}');srv.start();return srv,bound

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--spec',required=True);parser.add_argument('--port',type=int,default=50052)
    args=parser.parse_args();spec=PolicyWorkerSpec.model_validate_json(Path(args.spec).read_bytes())
    srv,port=server(PolicyCore(spec),args.port)
    print(f'POLICY_MOCK_READY {port}',flush=True)
    try:srv.wait_for_termination()
    except KeyboardInterrupt:srv.stop(1).wait()
