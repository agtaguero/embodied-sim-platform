"""Run a separate OS process for policy inference; parent simulates a toy environment.
No real model or simulator, no Docker/K8s claims. Does not need the HTTP Mock server.
"""
from pathlib import Path
import json, os, selectors, subprocess, sys, time, uuid
import numpy as np
from embodied_contracts import policy_pb2 as p
from embodied_contracts.models import PolicyWorkerSpec
from embodied_contracts.policy_wire import encode,decode,binding_message,scope_message
from embodied_sdk.policy_client import PolicyClient
ROOT=Path(__file__).resolve().parents[1]
spec=PolicyWorkerSpec.model_validate_json((ROOT/'examples/policy_worker.mock.json').read_bytes())
child=subprocess.Popen([sys.executable,'-m','embodied_mock.policy','--spec',str(ROOT/'examples/policy_worker.mock.json'),'--port','0'],stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
client=None
try:
    sel=selectors.DefaultSelector();sel.register(child.stdout,selectors.EVENT_READ)
    if not sel.select(20):raise TimeoutError('policy Mock failed to become ready')
    line=child.stdout.readline().strip()
    if not line.startswith('POLICY_MOCK_READY '):raise RuntimeError(line+child.stderr.read())
    port=int(line.split()[-1]);scope=scope_message(spec)
    client=PolicyClient(f'127.0.0.1:{port}',scope,binding_message(spec),'dev-policy',tls=False);client.describe()
    header=p.Header(scope=scope,request_id='demo_trace');episode=p.EpisodeKey(env_id='env_0',episode_id='episode_separate_process')
    opened=client.call('OpenEpisode',p.OpenEpisodeRequest(header=header,episode=episode,policy_seed=42)).opened
    x=0.;observations=[x];actions=[];native_steps=0;replay_identical=False
    for step in range(3):
        q=p.ActRequest(header=header,context_id=opened.context_id,episode=episode,inference_seq=step+1,control_step=step,
            observations=[encode('proprio',np.array([x,.1],dtype='<f4'))],task_context=p.TaskContext(instruction_id='instruction_a',instruction_text='Move to target',locale='en',context_version='v1'))
        a=client.act(q)
        if step==0:
            rr=client.act(q);replay_identical=(a.SerializeToString()==rr.SerializeToString())
            # Duplicate response is NOT a second instruction to step the environment.
        command=float(decode(a.environment_action)[0]);x+=command*.05;native_steps+=1
        actions.append(command);observations.append(x)
    client.call('CloseEpisode',p.CloseEpisodeRequest(header=header,context_id=opened.context_id,episode=episode))
    report={'is_mock':True,'environment_pid':os.getpid(),'policy_pid':child.pid,'separate_processes':os.getpid()!=child.pid,
        'wire':'real_loopback_gRPC','native_steps':native_steps,'observations_T_plus_1':len(observations),'actions_T':len(actions),
        'replay_response_identical':replay_identical,'policy_result_model_id':a.binding.model_id,'final_state':x,
        'not_validated':['native_engine','real_checkpoint','Kubernetes','TLS','GPU_performance']}
    assert report['separate_processes'] and replay_identical and len(observations)==len(actions)+1
    (ROOT/'validation/remote_policy_demo.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(report,ensure_ascii=False,indent=2))
finally:
    if client:client.close()
    child.terminate()
    try:child.wait(timeout=5)
    except subprocess.TimeoutExpired:child.kill();child.wait()
