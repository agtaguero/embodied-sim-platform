"""Reference client stub. Recovery is explicit; no silent replay with new sequence."""
from dataclasses import dataclass
import grpc
from embodied_contracts import simulation_pb2 as p
class SimulationStub:
    def __init__(self,channel):
        for name in ('DescribeShard','Reset','Step','GetCommandResult'):
            rq=getattr(p,name+'Request');rp=getattr(p,name+'Response')
            setattr(self,name,channel.unary_unary('/embodiedsim.v1.SimulationDataPlane/'+name,request_serializer=rq.SerializeToString,response_deserializer=rp.FromString))
class SimulationClient:
    def __init__(self,endpoint,reference,bearer_token,tls=True,root_certificates=None,server_name=None):
        options=[('grpc.max_send_message_length',33554432),('grpc.max_receive_message_length',33554432),('grpc.enable_retries',0)]
        if server_name:options.append(('grpc.ssl_target_name_override',server_name))
        self.channel=grpc.secure_channel(endpoint,grpc.ssl_channel_credentials(root_certificates=root_certificates),options=options) if tls else grpc.insecure_channel(endpoint,options=options)
        self.stub=SimulationStub(self.channel);self.reference=reference;self.metadata=(('authorization','Bearer '+bearer_token),)
    def call(self,name,request,timeout=30.):return getattr(self.stub,name)(request,timeout=timeout,metadata=self.metadata)
    def close(self):self.channel.close()
