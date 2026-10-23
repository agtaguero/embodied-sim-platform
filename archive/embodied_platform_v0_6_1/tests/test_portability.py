"""0.5 contract tests. No MuJoCo/SAPIEN/Isaac Sim import or hardware claims."""
import copy,json,subprocess,sys,uuid
from pathlib import Path
import numpy as np
import pytest
from pydantic import ValidationError
from fastapi.testclient import TestClient
from embodied_contracts.models import *
from embodied_contracts.portability import validate_binding,validate_source_transfer,BindingError
from embodied_contracts.semantic_utils import joint_to_semantic,semantic_to_joint,ContinuousHold
from embodied_contracts.dataset import pack_episode,validate_shard
from embodied_mock.control import create_app
from embodied_mock.fixtures import seed,digest
ROOT=Path(__file__).resolve().parents[1]

def setup():
    app=create_app();client=TestClient(app);client.headers['Authorization']='Bearer dev:project_a:developer'
    return app,client

def gen(letter='a'):
    return dict(generation_recipe_id='recipe_portable_script_mock_v1',compatibility_profile_id=f'profile_portable_mock_{letter}_v1',target_accepted_episodes=2,max_candidates=10,max_wall_seconds=120,sampler_seed=7)

def post(c,path,body,key=None):
    return c.post('/v1/projects/project_a'+path,json=body,headers={'Idempotency-Key':key or uuid.uuid4().hex})

def spec(letter='a'):
    return RunSpec.model_validate_json((ROOT/f'examples/portability/runspec.mock_{letter}.json').read_bytes())

def provenance(letter='a'):
    s=spec(letter)
    return ExecutionProvenance(task_release_id=s.task.release_id,compatibility_profile_id=s.compatibility.release_id,
        runtime_bundle_release_id=s.runtime.release_id,task_backend_binding_id=s.task_backend_binding.release_id,
        backend=s.runtime.backend,io_profile_id=s.io.release_id,controller_profile_id=s.compatibility.controller_profile_id,
        run_spec_sha256=digest(s),generation_recipe_id=s.recipe.release_id,generator_id=s.recipe.generator_id)

@pytest.mark.parametrize('letter',['a','b'])
def test_one_generation_one_binding(letter):
    app,c=setup();response=post(c,'/generations',gen(letter));assert response.status_code==202,response.text
    job=response.json();assert len(job['attempt_ids'])==1
    s=app.state.store.attempts[job['attempt_ids'][0]]['spec']
    assert s.task.task_kind=='PORTABLE_TASK'
    assert s.task_backend_binding.release_id==f'binding_portable_mock_{letter}_v1'
    assert s.runtime.backend=='MOCK'
    d=c.get('/v1/projects/project_a/datasets/'+job['dataset_id']+'/manifest').json()
    assert d['state']=='BUILDING' and d['storage_format_id']=='internal.episode_shard.v2'
    assert d['execution_provenance']['task_backend_binding_id']==s.task_backend_binding.release_id

def test_same_semantics_different_bindings_sequential_requests():
    app,c=setup();specs=[]
    for letter in ('a','b'):
        j=post(c,'/generations',gen(letter)).json();specs.append(app.state.store.attempts[j['attempt_ids'][0]]['spec'])
    assert specs[0].task==specs[1].task
    assert specs[0].recipe==specs[1].recipe
    assert specs[0].runtime!=specs[1].runtime
    assert len(app.state.store.jobs)==2  # no campaign/automatic fan-out

@pytest.mark.parametrize('extra',[
    {'backends':['MUJOCO','SAPIEN']}, {'backend':'SAPIEN'},
    {'compatibility_profile_ids':['profile_portable_mock_a_v1','profile_portable_mock_b_v1']},
    {'runtime_bundle_release_id':'runtime_other_v1'}, {'image':'anything'},
])
def test_external_backend_override_rejected(extra):
    _,c=setup();r=post(c,'/generations',dict(gen(),**extra));assert r.status_code==422

def test_retry_cannot_change_selected_backend():
    app,c=setup();assert post(c,'/generations',gen('a'),'same').status_code==202
    r=post(c,'/generations',gen('b'),'same');assert r.status_code==409 and r.json()['code']=='IDEMPOTENCY_CONFLICT'
    assert len(app.state.store.jobs)==1

@pytest.mark.parametrize('field,value',[
    ('backend','SAPIEN'), ('task_release_id','other_task'),
    ('runtime_bundle_release_id','other_runtime'),('io_profile_id','other_io'),
    ('controller_profile_id','other_controller'),('robot_profile_id','other_robot'),
])
def test_frozen_runspec_binding_mismatch(field,value):
    data=spec().model_dump(mode='json');data['task_backend_binding'][field]=value
    with pytest.raises(ValidationError):RunSpec.model_validate(data)

def test_portable_requires_binding():
    data=spec().model_dump(mode='json');data['task_backend_binding']=None
    with pytest.raises(ValidationError):RunSpec.model_validate(data)

def test_shared_evaluator_not_per_backend_override():
    data=spec().model_dump(mode='json');data['task_backend_binding']['success_evaluator_id']='other'
    with pytest.raises(ValidationError):RunSpec.model_validate(data)

def test_native_identity_forbidden_on_portable_task():
    data=spec().task.model_dump(mode='json');data['native_suite']='libero_10'
    with pytest.raises(ValidationError):TaskRelease.model_validate(data)

def test_goal_capability_rejected_before_job_creation():
    app,c=setup();binding=app.state.store.catalog['binding_portable_mock_a_v1']
    app.state.store.catalog[binding.release_id]=binding.model_copy(update={'goal_kinds':[]})
    r=post(c,'/generations',gen());assert r.status_code==409 and r.json()['code']=='GOAL_UNSUPPORTED'
    assert not app.state.store.jobs

def test_semantic_state_missing_rejected():
    data=spec().model_dump(mode='json');data['task_backend_binding']['available_state_fields']=[]
    with pytest.raises(ValidationError):RunSpec.model_validate(data)

def test_mode_evidence_is_separate():
    app,c=setup();b=app.state.store.catalog['binding_portable_mock_a_v1']
    app.state.store.catalog[b.release_id]=b.model_copy(update={'validated_modes':[Mode.SESSION]})
    r=post(c,'/generations',gen());assert r.status_code==409 and r.json()['code']=='MODE_NOT_VALIDATED'

def test_retired_runtime_does_not_fallback():
    app,c=setup();app.state.store.catalog['runtime_portable_mock_a_v1'].status='RETIRED'
    r=post(c,'/generations',gen());assert r.status_code==409 and r.json()['code']=='RELEASE_NOT_PUBLISHED'
    assert not app.state.store.jobs

def test_real_binding_requires_evidence_to_publish():
    data=spec().task_backend_binding.model_dump(mode='json');data['is_mock']=False
    with pytest.raises(ValidationError):TaskBackendBinding.model_validate(data)

def test_single_backend_session_all_shards():
    app,c=setup();r=post(c,'/sessions',{'compatibility_profile_id':'profile_portable_mock_b_v1','training_preset_id':'training_portable_mock_v1','num_envs':3,'preferred_envs_per_shard':2})
    assert r.status_code==202,r.text
    plans=list(app.state.store.session_specs.values());assert len(plans)==2
    assert {s.task_backend_binding.release_id for s in plans}=={'binding_portable_mock_b_v1'}
    assert all(s.policy is None and s.mode==Mode.SESSION for s in plans)
    assert c.patch('/v1/projects/project_a/sessions/'+r.json()['session_id'],json={'compatibility_profile_id':'profile_portable_mock_a_v1'}).status_code==405

def test_session_request_no_multi_backend():
    _,c=setup();r=post(c,'/sessions',dict(compatibility_profile_id='profile_portable_mock_a_v1',training_preset_id='training_portable_mock_v1',num_envs=2,preferred_envs_per_shard=2,backends=['MUJOCO','SAPIEN']))
    assert r.status_code==422

def test_generation_mock_does_not_pretend_completed():
    app,c=setup();j=post(c,'/generations',gen()).json();aid=j['attempt_ids'][0];a=app.state.store.attempts[aid]
    h={'Authorization':'Bearer dev-worker'}
    claim=c.post(f'/internal/v1/attempts/{aid}:claim',headers=h,json={'instance_id':'worker_test','pod_uid':'pod-test','run_spec_sha256':a['digest']})
    assert claim.status_code==200
    f=c.post(f'/internal/v1/attempts/{aid}:finish',headers=h,json={'fence_token':claim.json()['fence_token'],'outcome':'COMPLETED'})
    assert f.status_code==409 and f.json()['code']=='REAL_GENERATION_REQUIRED'

def source_dataset(letter):
    p=provenance(letter)
    return DatasetManifest(dataset_id='dataset_source',project_id='project_a',state='READY',storage_format_id='internal.episode_shard.v2',
        task_release_id=p.task_release_id,io_profile_id=p.io_profile_id,source_dataset_ids=[],source_family_ids=['family_source'],
        split='TRAIN',accepted_episodes=1,shard_refs=[],provenance_run_ids=['run_source'],execution_provenance=p,
        available_fields=['object_poses','stage_ranges','source_family_id'],augmentation_ready_recipe_ids=['recipe_portable_augment_mock_v1'])

def test_cross_binding_raw_demo_replay_rejected():
    cat,_,_=seed();r=cat['recipe_portable_augment_mock_v1'];b=cat['binding_portable_mock_b_v1']
    with pytest.raises(BindingError,match='same binding'):validate_source_transfer(r,source_dataset('a'),b)

def test_same_binding_source_allowed():
    cat,_,_=seed();validate_source_transfer(cat['recipe_portable_augment_mock_v1'],source_dataset('a'),cat['binding_portable_mock_a_v1'])

def test_registered_retarget_policy_is_explicit():
    cat,_,_=seed();d=cat['recipe_portable_augment_mock_v1'].model_dump(mode='json')
    d.update(source_transfer_policy='VALIDATED_RETARGET',retarget_adapter_id='retarget_mock_v1')
    recipe=GenerationRecipe.model_validate(d)
    validate_source_transfer(recipe,source_dataset('a'),cat['binding_portable_mock_b_v1'])
    d['retarget_adapter_id']=None
    with pytest.raises(ValidationError):GenerationRecipe.model_validate(d)

def test_native_benchmark_regression_stays_native():
    app,c=setup();r=post(c,'/evaluations',dict(benchmark_release_id='benchmark_mock_v1',model_id='model_mock_v1'))
    assert r.status_code==202
    assert all(a['spec'].task.task_kind=='NATIVE_TASK' and a['spec'].task_backend_binding is None for a in app.state.store.attempts.values())

def test_joint_sign_mapping_roundtrip():
    a=spec('a').task_backend_binding.mapping.joints['hinge'];b=spec('b').task_backend_binding.mapping.joints['hinge']
    assert joint_to_semantic(.4,.1,a)==joint_to_semantic(-.4,-.1,b)
    assert semantic_to_joint(.4,b)==-.4

def test_hold_uses_simulation_time_once():
    h=ContinuousHold(500_000_000)
    assert not h.update(True,0)
    assert not h.update(True,499_999_999)
    assert h.update(True,500_000_000)
    with pytest.raises(ValueError):h.update(True,500_000_000)
    assert not h.update(False,600_000_000)
    assert not h.update(True,700_000_000)

def arrays():
    return dict(obs__proprio=np.zeros((3,2),np.float32),action__command=np.ones((2,1),np.float32),
        rewards=np.ones(2),terminated=np.array([False,True]),truncated=np.zeros(2,dtype=bool),
        sim_time_ns=np.arange(3,dtype=np.int64)*50_000_000,state__hinge=np.zeros((3,2),np.float32))

def test_v2_dataset_tracks_binding_and_private_state():
    p=provenance();m=dict(episode_id='episode_portable',task_release_id=p.task_release_id,io_profile_id=p.io_profile_id,
        source_family_id='family_source',split='TRAIN',execution_provenance=p.model_dump(mode='json'),
        initialization_parameters_ref=dict(artifact_id='artifact_sampled',sha256='1'*64,size_bytes=1),
        realized_initial_state_ref=dict(artifact_id='artifact_realized',sha256='2'*64,size_bytes=1),initialization_mapping_id='initializer_mock_a_v1')
    index=validate_shard(pack_episode(m,arrays()))
    assert index['storage_format_id']=='internal.episode_shard.v2'
    assert index['episodes'][0]['execution_provenance']['task_backend_binding_id']==p.task_backend_binding_id

def test_old_format_cannot_silently_drop_new_provenance():
    p=provenance()
    with pytest.raises(ValidationError):DatasetManifest(dataset_id='dataset_x',project_id='project_a',state='BUILDING',
        task_release_id=p.task_release_id,io_profile_id=p.io_profile_id,source_dataset_ids=[],source_family_ids=[],split='TRAIN',
        accepted_episodes=0,shard_refs=[],provenance_run_ids=[],execution_provenance=p)

def test_three_real_backend_templates_same_semantics_but_not_published():
    specs=[RunSpec.model_validate_json(p.read_bytes()) for p in sorted((ROOT/'examples/portability').glob('*.DRAFT.json'))]
    assert len(specs)==3
    assert len({s.task.model_dump_json() for s in specs})==1
    assert {s.runtime.backend for s in specs}=={'MUJOCO','SAPIEN','ISAAC_SIM'}
    assert all(s.task_backend_binding.status=='DRAFT' for s in specs)

def test_k8s_draft_rejected():
    p=ROOT/'examples/portability/runspec.mujoco.DRAFT.json'
    r=subprocess.run([sys.executable,str(ROOT/'deploy/render_worker.py'),'--spec',str(p)],capture_output=True,text=True)
    assert r.returncode!=0 and 'DRAFT' in r.stderr

def test_k8s_only_selected_image():
    import yaml
    r=subprocess.run([sys.executable,str(ROOT/'deploy/render_worker.py'),'--spec',str(ROOT/'examples/portability/runspec.mock_b.json'),'--allow-mock'],capture_output=True,text=True)
    assert r.returncode==0,r.stderr
    _,job=list(yaml.safe_load_all(r.stdout));containers=job['spec']['template']['spec']['containers']
    assert len(containers)==1 and containers[0]['image']==spec('b').runtime.image_ref
    assert containers[0]['args'][0]=='generate'

def test_proto_additive_binding_fields():
    from embodied_contracts import simulation_pb2 as p
    assert p.ReleaseBinding.DESCRIPTOR.fields_by_name['task_backend_binding_id'].number==10
    assert p.ReleaseBinding.DESCRIPTOR.fields_by_name['runtime_bundle_release_id'].number==9
    assert p.ReleaseBinding.DESCRIPTOR.fields_by_name['backend'].number==11
    from embodied_mock.data import Shard
    app,c=setup();s=post(c,'/sessions',dict(compatibility_profile_id='profile_portable_mock_b_v1',training_preset_id='training_portable_mock_v1',num_envs=2,preferred_envs_per_shard=2)).json()
    rs=next(iter(app.state.store.session_specs.values()));ref=p.ShardReference(project_id=rs.project_id,session_id=rs.session_id,shard_id=rs.shard_id,worker_epoch=rs.worker_epoch)
    shard=Shard(ref,n=2,run_spec=rs)
    result=shard.describe(p.DescribeShardRequest(metadata=p.RequestMetadata(shard=ref,request_id='describe')))
    assert result.descriptor.binding.task_backend_binding_id=='binding_portable_mock_b_v1'
    assert result.descriptor.contract_version=='0.6.1'


def test_canonical_case_requires_actual_parameters():
    with pytest.raises(ValidationError):Case(case_id='case_canonical',repeat_id=0,initialization_kind='CANONICAL_SCENE',environment_seed=0,policy_seed=0)
    c=Case(case_id='case_canonical',repeat_id=0,initialization_kind='CANONICAL_SCENE',canonical_scene_ref=ArtifactRef(artifact_id='scene_ref',sha256='1'*64,size_bytes=10),environment_seed=0,policy_seed=0)
    assert c.initial_state is None
