"""Policy gRPC client. Only safe scope-bound inference replay; never steps physics."""
from __future__ import annotations
import time
import grpc
from embodied_contracts import policy_pb2 as p
from embodied_contracts.policy_wire import fingerprint

METHODS=('Describe','OpenEpisode','Act','GetActionResult','CloseEpisode')
class PolicyStub:
    def __init__(self,channel):
        for name in METHODS:
            rq=getattr(p,name+'Request');rp=getattr(p,name+'Response')
            setattr(self,name,channel.unary_unary('/embodiedpolicy.v1.PolicyInference/'+name,
                request_serializer=rq.SerializeToString,response_deserializer=rp.FromString))
class PolicyFailure(RuntimeError):
    def __init__(self,error):self.error=error;super().__init__(f'{error.code}: {error.detail}')
class PolicyClient:
    def __init__(self,endpoint,scope,expected_binding,token,tls=True,root_certificates=None):
        options=[('grpc.max_send_message_length',33554432),('grpc.max_receive_message_length',33554432),('grpc.enable_retries',0)]
        self.channel=grpc.secure_channel(endpoint,grpc.ssl_channel_credentials(root_certificates),options=options) if tls else grpc.insecure_channel(endpoint,options=options)
        self.stub=PolicyStub(self.channel);self.scope=scope;self.expected=expected_binding
        self.metadata=(('authorization','Bearer '+token),)
    def call(self,name,q,timeout=5.):return getattr(self.stub,name)(q,timeout=timeout,metadata=self.metadata)
    def describe(self):
        r=self.call('Describe',p.DescribeRequest(header=p.Header(scope=self.scope)))
        if r.WhichOneof('outcome')=='error':raise PolicyFailure(r.error)
        if r.descriptor.scope!=self.scope or r.descriptor.binding!=self.expected or r.descriptor.protocol_version!='1.0.0':
            raise RuntimeError('Frozen policy binding/protocol mismatch')
        return r.descriptor
    def _validate_action(self,a,q):
        if (a.binding!=self.expected or a.context_id!=q.context_id or a.episode!=q.episode
            or a.inference_seq!=q.inference_seq or a.control_step!=q.control_step
            or a.next_inference_seq!=q.inference_seq+1 or a.payload_sha256!=fingerprint(q)):
            raise RuntimeError('Policy response identity mismatch')
        return a
    def act(self,request,rpc_timeout=5.,recovery_timeout=60.):
        """Retain exact request; query after deadline. Return only one action.
        The runner separately tracks whether that action was already applied locally.
        """
        raw=request.SerializeToString(deterministic=True);q=p.ActRequest.FromString(raw)
        deadline=time.monotonic()+recovery_timeout;send=True
        while time.monotonic()<deadline:
            remaining=deadline-time.monotonic()
            try:
                if send:
                    r=self.call('Act',q,timeout=min(rpc_timeout,remaining));kind=r.WhichOneof('outcome')
                    if kind=='action':return self._validate_action(r.action,q)
                    if kind=='error':raise PolicyFailure(r.error)
                    send=False
                else:
                    rq=p.GetActionResultRequest(header=q.header,context_id=q.context_id,episode=q.episode,inference_seq=q.inference_seq)
                    r=self.call('GetActionResult',rq,timeout=min(rpc_timeout,remaining))
                    if r.WhichOneof('outcome')=='error':raise PolicyFailure(r.error)
                    if r.cache.status==p.COMPLETED:
                        if r.cache.WhichOneof('result')=='failure':raise PolicyFailure(r.cache.failure)
                        return self._validate_action(r.cache.action,q)
                    if r.cache.status==p.EXPIRED:raise RuntimeError('Inference cache expired; abort episode')
                    if r.cache.status==p.NOT_SEEN:send=True
            except grpc.RpcError as exc:
                if exc.code() not in (grpc.StatusCode.DEADLINE_EXCEEDED,grpc.StatusCode.UNAVAILABLE):raise
                send=False
            time.sleep(min(.02,max(0,deadline-time.monotonic())))
        raise TimeoutError('Inference result unknown; abort episode, do not advance physics')
    def close(self):self.channel.close()
