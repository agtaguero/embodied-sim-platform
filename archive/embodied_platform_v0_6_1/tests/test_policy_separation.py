from pathlib import Path
import copy, json, sys, threading, time
import grpc, numpy as np, pytest, yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError
from google.protobuf import descriptor_pb2,descriptor_pool
from embodied_contracts import policy_pb2 as p
from embodied_contracts.models import *
from embodied_contracts.policy_wire import encode,decode,binding_message,scope_message
from embodied_mock.policy import PolicyCore,server
from embodied_mock.control import create_app
from embodied_sdk.policy_client import PolicyClient
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'deploy'))
from render_pair import render_pair

def example():return PolicyWorkerSpec.model_validate_json((ROOT/'examples/policy_worker.mock.json').read_bytes())
@pytest.fixture
def core():return PolicyCore(example())
def head(c):return p.Header(scope=c.scope,request_id='trace_1')
def op(c,env='env_0',ep='episode_a',seed=42):
    return p.OpenEpisodeRequest(header=head(c),episode=p.EpisodeKey(env_id=env,episode_id=ep),policy_seed=seed)
def act(c,ctx,seq=1,value=0.,ep='episode_a',env='env_0'):
    return p.ActRequest(header=head(c),context_id=ctx,episode=p.EpisodeKey(env_id=env,episode_id=ep),inference_seq=seq,control_step=seq-1,
        observations=[encode('proprio',np.array([value,.1],dtype='<f4'))],task_context=p.TaskContext(instruction_id='instruction_a',instruction_text='Move to target',locale='en',context_version='context_v1'))
def query(c,q):return c.GetActionResult(p.GetActionResultRequest(header=q.header,context_id=q.context_id,episode=q.episode,inference_seq=q.inference_seq))

def test_policy_descriptor_compiles_in_runtime():
    fds=descriptor_pb2.FileDescriptorSet.FromString((ROOT.parents[1]/'contracts/policy.desc').read_bytes());d=descriptor_pool.DescriptorPool().AddSerializedFile(fds.file[0].SerializeToString())
    assert len(d.services_by_name['PolicyInference'].methods)==5

def test_engine_spec_has_no_model_or_algorithm_install_list():
    x=json.loads((ROOT/'examples/runspec.mock.json').read_bytes())
    assert 'model' not in x and 'policy_adapter_ids' not in x['runtime']
    assert 'weights' not in json.dumps(x) and x['policy']['execution']=='REMOTE_GRPC'
    assert example().model.weights.artifact_id=='artifact_mock_weights'

def test_engine_refuses_inline_model_field():
    x=json.loads((ROOT/'examples/runspec.mock.json').read_bytes());x['model']=example().model.model_dump(mode='json')
    with pytest.raises(ValidationError):RunSpec.model_validate(x)

def test_engine_refuses_local_inference():
    x=json.loads((ROOT/'examples/runspec.mock.json').read_bytes());x['policy']['execution']='IN_PROCESS'
    with pytest.raises(ValidationError):RunSpec.model_validate(x)

def test_policy_binding_rejects_wrong_io():
    x=example().model_dump(mode='json');x['binding']['execution_profile']['io_profile_id']='other_io'
    with pytest.raises(ValidationError):PolicyWorkerSpec.model_validate(x)

def test_policy_manifest_digest_rejects_weights_mutation():
    x=example().model_dump(mode='json');x['model']['weights']['sha256']='f'*64
    with pytest.raises(ValidationError):PolicyWorkerSpec.model_validate(x)

def test_http_resolves_two_runtimes_and_restricts_policy_spec():
    app=create_app();c=TestClient(app)
    r=c.post('/v1/projects/project_a/evaluations',headers={'Authorization':'Bearer dev:project_a:developer','Idempotency-Key':'pair_1'},json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'})
    assert r.status_code==202
    aid=r.json()['attempt_ids'][0];spec=app.state.store.attempts[aid]['spec']
    assert spec.runtime.image_ref!=spec.policy.runtime.image_ref
    assert c.get(f'/internal/v1/attempts/{aid}/policy-spec',headers={'Authorization':'Bearer dev-worker'}).status_code==401
    assert c.get(f'/internal/v1/attempts/{aid}/policy-spec',headers={'Authorization':'Bearer dev-policy-worker'}).status_code==200

def test_no_unverified_algorithm_pairing():
    app=create_app();c=TestClient(app);app.state.store.catalog.pop('execution_mock_a_v1')
    r=c.post('/v1/projects/project_a/evaluations',headers={'Authorization':'Bearer dev:project_a:developer','Idempotency-Key':'missing'},json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'})
    assert r.status_code==409 and r.json()['code']=='POLICY_EXECUTION_NOT_REGISTERED'
    assert not app.state.store.jobs

def test_ambiguous_pair_rejected():
    app=create_app();c=TestClient(app);s=app.state.store
    s.catalog['another_pair']=s.catalog['execution_mock_a_v1'].model_copy(update={'release_id':'another_pair'})
    r=c.post('/v1/projects/project_a/evaluations',headers={'Authorization':'Bearer dev:project_a:developer','Idempotency-Key':'amb'},json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'})
    assert r.status_code==409 and r.json()['code']=='POLICY_EXECUTION_AMBIGUOUS'

def test_open_idempotent_without_history_reset(core):
    o=op(core);r=core.OpenEpisode(o);ctx=r.opened.context_id
    core.Act(act(core,ctx));rr=core.OpenEpisode(o)
    assert rr.opened.context_id==ctx and rr.opened.next_inference_seq==2 and core.episodes[ctx].received_frames==1

def test_open_different_seed_conflicts(core):
    core.OpenEpisode(op(core));assert core.OpenEpisode(op(core,seed=999)).error.code=='OPEN_CONFLICT'

def test_replay_does_not_consume_rng_or_history(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);a=core.Act(q)
    rng=copy.deepcopy(core.episodes[ctx].rng.bit_generator.state);q.header.request_id='different_trace';b=core.Act(q)
    assert a.SerializeToString()==b.SerializeToString()
    assert core.episodes[ctx].received_frames==1 and core.episodes[ctx].rng.bit_generator.state==rng

def test_changed_request_same_sequence_rejected(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;core.Act(act(core,ctx))
    assert core.Act(act(core,ctx,value=1)).error.code=='INFERENCE_SEQUENCE_CONFLICT'

def test_invalid_frame_does_not_consume_sequence(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);q.observations[0].data=b'bad'
    assert core.Act(q).error.command_accepted is False and core.episodes[ctx].next_seq==1
    assert core.Act(act(core,ctx)).WhichOneof('outcome')=='action'

def test_no_privileged_observation(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);q.observations.append(encode('hidden_goal',np.array([1],dtype='<f4')))
    assert core.Act(q).error.code=='INVALID_OBSERVATION'

def test_out_of_order_control_step(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);q.control_step=1
    assert core.Act(q).error.code=='INFERENCE_OUT_OF_ORDER'

def test_expired_inference_does_not_execute_again(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);core.Act(q);core.Act(act(core,ctx,2))
    assert query(core,q).cache.status==p.EXPIRED
    assert core.Act(q).error.code=='RESULT_EXPIRED' and core.episodes[ctx].received_frames==2

def test_contexts_and_episode_rng_are_isolated(core):
    c1=core.OpenEpisode(op(core)).opened.context_id;c2=core.OpenEpisode(op(core,env='env_1',ep='episode_b')).opened.context_id
    a=decode(core.Act(act(core,c1)).action.environment_action)
    b=decode(core.Act(act(core,c2,ep='episode_b',env='env_1')).action.environment_action)
    assert np.array_equal(a,b) and core.episodes[c1].history is not core.episodes[c2].history

def test_language_change_requires_version(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;core.Act(act(core,ctx))
    q=act(core,ctx,2);q.task_context.instruction_text='new task'
    assert core.Act(q).error.code=='CONTEXT_VERSION_REQUIRED'
    q.task_context.context_version='context_v2';assert core.Act(q).WhichOneof('outcome')=='action'

def test_chunk_consumption_receives_intermediate_observations():
    s=example();s.binding.adapter.prediction_horizon=3;s.binding.adapter.execution_horizon=2;s.binding.adapter.observation_history=3
    c=PolicyCore(s);ctx=c.OpenEpisode(op(c)).opened.context_id
    a=c.Act(act(c,ctx,1,value=0)).action;b=c.Act(act(c,ctx,2,value=1)).action;d=c.Act(act(c,ctx,3,value=2)).action
    assert [a.chunk_offset,b.chunk_offset,d.chunk_offset]==[0,1,0]
    assert a.chunk_id==b.chunk_id and b.chunk_id!=d.chunk_id
    e=c.episodes[ctx];assert e.received_frames==3 and e.prediction_calls==2
    assert [float(x['proprio'][0]) for x in e.history]==[0,1,2]

def test_close_idempotent_never_revives_context(core):
    o=core.OpenEpisode(op(core)).opened;q=p.CloseEpisodeRequest(header=head(core),context_id=o.context_id,episode=o.episode)
    assert not core.CloseEpisode(q).closed.already_closed
    assert core.CloseEpisode(q).closed.already_closed
    assert core.OpenEpisode(op(core)).error.code=='CONTEXT_CLOSED'
    assert core.OpenEpisode(op(core,ep='episode_new')).WhichOneof('outcome')=='opened'

def test_failure_cached_no_resampling(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);core.fail_next=True
    r=core.Act(q);assert r.error.command_accepted and r.error.code=='POLICY_ERROR'
    assert core.Act(q)==r and query(core,q).cache.failure==r.error
    assert core.Act(act(core,ctx,2)).error.code=='CONTEXT_POISONED'

def test_stale_policy_epoch_not_reported_as_not_seen(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);q.header.scope.policy_epoch='old_epoch'
    r=query(core,q);assert r.error.code=='POLICY_SCOPE_MISMATCH' and not r.error.HasField('command_accepted')

def test_pending_busy_and_query(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx);core.delay_seconds=.1
    t=threading.Thread(target=lambda:core.Act(q));t.start();time.sleep(.02)
    assert query(core,q).cache.status==p.IN_PROGRESS
    assert core.Act(q).WhichOneof('outcome')=='pending'
    assert core.Act(act(core,ctx,2)).error.code=='POLICY_BUSY'
    t.join();assert query(core,q).cache.status==p.COMPLETED

def test_real_grpc_timeout_recovery_does_not_run_twice(core):
    srv,port=server(core);client=PolicyClient(f'127.0.0.1:{port}',core.scope,core.binding,'dev-policy',tls=False)
    try:
        client.describe();o=client.call('OpenEpisode',op(core)).opened
        core.delay_seconds=.15;q=act(core,o.context_id)
        r=client.act(q,rpc_timeout=.02,recovery_timeout=2)
        assert r.inference_seq==1 and core.episodes[o.context_id].received_frames==1
        assert client.act(q)==r and core.episodes[o.context_id].prediction_calls==1
    finally:client.close();srv.stop(0).wait()

def test_grpc_auth_and_frozen_identity(core):
    srv,port=server(core);bad=PolicyClient(f'127.0.0.1:{port}',core.scope,core.binding,'wrong',tls=False)
    try:
        with pytest.raises(grpc.RpcError) as e:bad.describe()
        assert e.value.code()==grpc.StatusCode.UNAUTHENTICATED
        bad.close();expected=p.Binding();expected.CopyFrom(core.binding);expected.model_id='wrong_model'
        bad=PolicyClient(f'127.0.0.1:{port}',core.scope,expected,'dev-policy',tls=False)
        with pytest.raises(RuntimeError,match='binding'):bad.describe()
    finally:bad.close();srv.stop(0).wait()

def test_pair_renderer_uses_two_pods_and_separate_specs():
    engine=(ROOT/'examples/runspec.mock.json').read_bytes();policy=(ROOT/'examples/policy_worker.mock.json').read_bytes()
    objs=render_pair(engine,policy,allow_mock=True)
    kinds=[x['kind'] for x in objs]
    assert kinds.count('Pod')==1 and kinds.count('Job')==1 and kinds.count('Service')==1
    assert kinds.count('ConfigMap')==2
    ec=next(x for x in objs if x['kind']=='Job')['spec']['template']['spec']['containers']
    pc=next(x for x in objs if x['kind']=='Pod')['spec']['containers']
    assert len(ec)==len(pc)==1 and ec[0]['image']!=pc[0]['image']
    assert ec[0]['args'][0]=='evaluate' and pc[0]['args'][0]=='serve'
    assert 'weights' not in objs[0]['data']['run.json']
    assert 'weights' in objs[1]['data']['run.json']

def test_renderer_checks_exact_engine_bytes():
    er=(ROOT/'examples/runspec.mock.json').read_bytes();pr=(ROOT/'examples/policy_worker.mock.json').read_bytes()
    with pytest.raises(ValueError,match='digest'):render_pair(er+b' ',pr,allow_mock=True)

def test_renderer_blocks_mock_without_opt_in():
    with pytest.raises(ValueError,match='Mock'):render_pair((ROOT/'examples/runspec.mock.json').read_bytes(),(ROOT/'examples/policy_worker.mock.json').read_bytes())

def test_registry_image_count_not_task_algorithm_product():
    app=create_app();values=app.state.store.catalog.values()
    assert len([x for x in values if isinstance(x,PolicyRuntimeRelease)])==1
    assert len([x for x in values if isinstance(x,EvaluationExecutionProfile)])==2
    assert 'policy_adapter_ids' not in RuntimeBundleRelease.model_fields


def test_policy_model_artifact_access_is_role_scoped():
    app=create_app();c=TestClient(app)
    j=c.post('/v1/projects/project_a/evaluations',headers={'Authorization':'Bearer dev:project_a:developer','Idempotency-Key':'art_scope'},json={'benchmark_release_id':'benchmark_mock_v1','model_id':'model_mock_v1'}).json()
    aid=j['attempt_ids'][0];a=app.state.store.attempts[aid]
    body={'policy_epoch':a['spec'].policy.policy_epoch,'environment_run_spec_sha256':a['digest']}
    path=f'/internal/v1/attempts/{aid}/policy/artifacts/artifact_mock_weights:authorize-download'
    assert c.post(path,json=body,headers={'Authorization':'Bearer dev-policy-worker'}).status_code==200
    assert c.post(path,json=body,headers={'Authorization':'Bearer dev-worker'}).status_code==401
    case_path=f'/internal/v1/attempts/{aid}/policy/artifacts/artifact_cases_a:authorize-download'
    assert c.post(case_path,json=body,headers={'Authorization':'Bearer dev-policy-worker'}).status_code==403

def test_commit_wrong_policy_version_rejected():
    from test_http import create_eval,claim,result_body,commit
    app=create_app();c=TestClient(app);c.headers['Authorization']='Bearer dev:project_a:developer';s=app.state.store
    aid=create_eval(c).json()['attempt_ids'][0];f=claim(c,s,aid).json()['fence_token'];body=result_body(s,aid,f)
    body['result']['policy_identity']['model_id']='wrong_model'
    assert commit(c,aid,body).json()['code']=='POLICY_IDENTITY_MISMATCH'


def test_client_rejects_wrong_response_payload_digest(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx)
    result=core.Act(q).action
    client=PolicyClient('127.0.0.1:1',core.scope,core.binding,'dev-policy',tls=False)
    try:
        result.payload_sha256='0'*64
        with pytest.raises(RuntimeError,match='identity mismatch'):client._validate_action(result,q)
    finally:client.close()


def test_client_rejects_wrong_next_sequence(core):
    ctx=core.OpenEpisode(op(core)).opened.context_id;q=act(core,ctx)
    result=core.Act(q).action
    client=PolicyClient('127.0.0.1:1',core.scope,core.binding,'dev-policy',tls=False)
    try:
        result.next_inference_seq=99
        with pytest.raises(RuntimeError,match='identity mismatch'):client._validate_action(result,q)
    finally:client.close()
