"""Run both control/data mocks in one process, without simulators or a GPU."""
import threading
import uvicorn
from .control import app,now,MOCK_HTTP_PORT,MOCK_GRPC_PORT
from .data import Shard,server
from embodied_contracts.models import SessionState
actors={};lock=threading.Lock()
def lookup(ref):
    store=app.state.store
    with store.lock,lock:
        s=store.sessions.get((ref.project_id,ref.session_id))
        if not s:return None
        binding=next((x for x in s.shards if x.shard_id==ref.shard_id),None)
        if not binding:return None
        key=(ref.project_id,ref.session_id,ref.shard_id)
        if key not in actors:
            from embodied_contracts import simulation_pb2 as p
            actors[key]=Shard(p.ShardReference(project_id=ref.project_id,session_id=ref.session_id,shard_id=ref.shard_id,worker_epoch=binding.worker_epoch),binding.num_envs,run_spec=store.session_specs.get(key))
        a=actors[key];a.lease_expires_ms=int(s.lease_expires_at.timestamp()*1000)
        a.closed=s.state not in (SessionState.READY,SessionState.RUNNING)
        return a
if __name__=='__main__':
    grpc_server,port=server(lookup,f'127.0.0.1:{MOCK_GRPC_PORT}')
    print(f'DEVELOPMENT MOCK ONLY — HTTP 127.0.0.1:{MOCK_HTTP_PORT}; gRPC 127.0.0.1:{MOCK_GRPC_PORT}')
    try:uvicorn.run(app,host='127.0.0.1',port=MOCK_HTTP_PORT)
    finally:grpc_server.stop(1)
