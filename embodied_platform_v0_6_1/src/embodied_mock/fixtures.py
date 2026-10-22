import hashlib,json
from embodied_contracts.models import *
from .generator_fixtures import mock_installations,mock_lock
def canonical(value):
    if isinstance(value,BaseModel):value=value.model_dump(mode='json')
    return json.dumps(value,sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
def digest(value):return hashlib.sha256(canonical(value)).hexdigest()
def seed():
    catalog={};blobs={}
    def ref(id_,value):
        data=canonical(value);r=ArtifactRef(artifact_id=id_,sha256=hashlib.sha256(data).hexdigest(),size_bytes=len(data));blobs[id_]=(r,data);return r
    def add(cls,**data):
        item=cls(status='PUBLISHED',is_mock=True,**data);catalog[item.release_id]=item;return item
    conf=ref('artifact_mock_config',{'type':'mock','value':1})
    weights=ref('artifact_mock_weights',{'weights':[1.0]})
    add(IOProfile,release_id='io_mock_v1',observations=[dict(name='proprio',dtype='FLOAT32',shape_per_env=[2],axes=['feature'],unit='mock_units',frame='mock')],action=dict(name='command',dtype='FLOAT32',shape_per_env=[1],axes=['control'],unit='mock_units',frame='mock'),action_names=['delta'],lower_bound=[-1.0],upper_bound=[1.0],action_space_kind='PHYSICAL',action_semantics='x += action[0]*0.05; no real robot',image_orientation='TOP_LEFT_RGB',control_period_ns=50000000,physics_step_ns=10000000)
    add(ResourceProfile,release_id='resources_mock_v1',cpu_millicores=1000,memory_bytes=1073741824,gpu_count=0,envs_per_shard=2,node_pool='mock_cpu')
    add(RuntimeBundleRelease,release_id='runtime_mock_v1',image_ref='example.invalid/mock@sha256:'+'0'*64,backend='MOCK',execution_kind='NATIVE_WRAPPER',step_owner='NATIVE_ENV',adapter_id='adapter_mock_v1',software_versions={'mock':'0.6.1'},supported_modes=list(Mode),generator_ids=['generator_script_mock_v1','generator_augment_mock_v1'],generator_installations=mock_installations(['generator_script_mock_v1','generator_augment_mock_v1']),dependency_lock_ref=mock_lock())
    add(PolicyAdapterRelease,release_id='policy_mock_v1',algorithm='mock',io_profile_id='io_mock_v1',checkpoint_formats=['MOCK_JSON'],observation_history=1,prediction_horizon=1,execution_horizon=1,config_schema_ref=conf)
    add(ResourceProfile,release_id='resources_policy_mock_v1',cpu_millicores=1000,memory_bytes=1073741824,gpu_count=0,envs_per_shard=2,node_pool='mock_cpu')
    add(PolicyRuntimeRelease,release_id='policy_runtime_mock_v1',image_ref='example.invalid/policy-mock@sha256:'+'1'*64,software_versions={'mock':'0.6.1'},policy_adapter_ids=['policy_mock_v1'])
    members=[]
    for letter in ('a','b'):
        task=f'task_mock_{letter}_v1';profile=f'profile_mock_{letter}_v1';protocol=f'protocol_mock_{letter}_v1'
        add(TaskRelease,release_id=task,task_key='mock.'+letter,title='Mock task '+letter,family='mock',native_suite='mock_suite',native_task_key=letter,source_commit='0'*40,task_context='Move to the mock target.',assets=[])
        add(CompatibilityProfile,release_id=profile,task_release_id=task,runtime_bundle_release_id='runtime_mock_v1',io_profile_id='io_mock_v1',resource_profile_id='resources_mock_v1',robot_profile_id='robot_mock_v1',controller_profile_id='controller_mock_v1',supported_modes=list(Mode),reset_capability='SUBSET_AT_CONTROL_BOUNDARY')
        add(EvaluationExecutionProfile,release_id=f'execution_mock_{letter}_v1',compatibility_profile_id=profile,policy_adapter_release_id='policy_mock_v1',policy_runtime_release_id='policy_runtime_mock_v1',policy_resource_profile_id='resources_policy_mock_v1',io_profile_id='io_mock_v1')
        cm=CaseManifest(case_set_id=f'cases_mock_{letter}_v1',task_release_id=task,split='DEV',cases=[Case(case_id=f'case_{i:04}',repeat_id=0,initialization_kind='SEEDED_SAMPLER',environment_seed=i,policy_seed=i+10) for i in range(2)])
        cr=ref('artifact_cases_'+letter,cm)
        add(EvaluationProtocol,release_id=protocol,case_manifest_ref=cr,max_control_steps=3,success_rule='ANY_STEP',stop_on_success=True,success_evaluator_id='success_mock_v1',comparison_class='NATIVE_PLATFORM_PROTOCOL')
        members.append(BenchmarkMember(member_id='member_'+letter,task_release_id=task,compatibility_profile_id=profile,evaluation_protocol_id=protocol))
    add(BenchmarkRelease,release_id='benchmark_mock_v1',title='CPU contract test suite, not LIBERO',members=members)
    for method,suffix in [('SCRIPT_PLANNER','script'),('DEMO_AUGMENT','augment')]:
        add(GenerationRecipe,release_id=f'recipe_{suffix}_mock_v1',method=method,generator_id=f'generator_{suffix}_mock_v1',generator_release_id=f'generator_{suffix}_mock_v1_r1',task_release_id='task_mock_a_v1',compatibility_profile_ids=['profile_mock_a_v1'],source_required_fields=[] if method=='SCRIPT_PLANNER' else ['object_poses','stage_ranges','source_family_id'],sampling_preset_id='sampling_mock_v1',quality_gate_id='quality_mock_v1')
    add(TrainingPreset,release_id='training_mock_v1',task_release_id='task_mock_a_v1',compatibility_profile_ids=['profile_mock_a_v1'],authorized_case_set_ids=['cases_mock_train_v1'],max_episode_control_steps=3,reward_profile_id='reward_mock_v1',success_evaluator_id='success_mock_v1',stop_on_success=True,sampler_id='sampler_mock_v1')
    model=ModelCreate(policy_adapter_release_id='policy_mock_v1',io_profile_id='io_mock_v1',weights=weights,configuration=conf,checkpoint_format='MOCK_JSON')
    from .portable_fixtures import add_portable_fixtures
    add_portable_fixtures(add,ref)
    return catalog,blobs,model
