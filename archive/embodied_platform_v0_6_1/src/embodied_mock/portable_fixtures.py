"""Two backend-binding substitutes; BOTH use backend=MOCK, never real engines."""
from embodied_contracts.models import *
from .generator_fixtures import mock_installations,mock_lock

def add_portable_fixtures(add, ref):
    init = ref('artifact_portable_init_schema', {
        '$schema':'https://json-schema.org/draft/2020-12/schema', 'type':'object',
        'required':['lid_angle_rad'], 'additionalProperties':False,
        'properties':{'lid_angle_rad':{'type':'number','minimum':0,'maximum':1.57}}
    })
    offsets = ref('artifact_portable_role_offsets', {'convention':'SI_RH_ZUP_WXYZ_V1','offsets':{}})
    definition = PortableTaskDefinition(
        task_logic_id='logic_close_box_mock_v1', semantic_state_schema_id='state_close_box_v1',
        initialization_schema_ref=init, goal_schema_id='goal_joint_v1',
        success_evaluator_id='success_close_box_mock_v1', failure_evaluator_id='failure_close_box_mock_v1',
        evaluator_parameters_schema_id='close_box_thresholds_v1',
        evaluator_parameters={'closed_angle_rad':0.0,'angle_tolerance_rad':0.035,'max_velocity_rad_s':0.1,'hold_seconds':0.5},
        entity_roles=['robot','box','lid'],joint_roles=['hinge'],
        required_state_fields=['hinge.position','hinge.velocity','robot.joint_positions'])
    add(TaskRelease, release_id='task_portable_mock_v1', task_key='platform.close_box.mock',
        title='关闭盒盖：可移植任务契约替身（非机器人仿真）', family='articulated_manipulation',
        task_kind='PORTABLE_TASK', portable_definition=definition, source_commit='0'*40,
        task_context='Close the box lid.', assets=[])
    profiles=[]
    for letter in ('a','b'):
        suffix=letter+'_v1'
        runtime='runtime_portable_mock_'+suffix
        binding='binding_portable_mock_'+suffix
        profile='profile_portable_mock_'+suffix
        conf=ref('artifact_portable_config_'+letter,{'mock_backend_variant':letter,'control_period_ns':50000000,'physics_step_ns':10000000})
        assets=ref('artifact_portable_assets_'+letter,{'mock_only':True,'entities':['robot','box','lid']})
        add(RuntimeBundleRelease,release_id=runtime,
            image_ref='example.invalid/portable-mock-'+letter+'@sha256:'+letter*64,
            backend='MOCK',execution_kind='MANAGED_TASK',step_owner='PLATFORM_BACKEND',
            adapter_id='portable_mock_adapter_'+suffix,software_versions={'mock':'0.6.1'},
            supported_modes=[Mode.GENERATION,Mode.SESSION],
            generator_ids=['generator_semantic_mock_v1','generator_augment_semantic_mock_v1'],generator_installations=mock_installations(['generator_semantic_mock_v1','generator_augment_semantic_mock_v1'],semantic=True),dependency_lock_ref=mock_lock())
        add(TaskBackendBinding,release_id=binding,task_release_id='task_portable_mock_v1',
            runtime_bundle_release_id=runtime,backend='MOCK',io_profile_id='io_mock_v1',
            robot_profile_id='robot_mock_v1',controller_profile_id='controller_portable_mock_'+suffix,
            binding_adapter_id='portable_mock_adapter_'+suffix,controller_adapter_id='controller_adapter_mock_'+suffix,
            adapter_configuration_schema_id='portable_mock_config_v1',adapter_configuration_ref=conf,
            asset_manifest_ref=assets,
            mapping=BackendMapping(entity_paths={'robot':'robot_'+letter,'box':'box_'+letter,'lid':'lid_'+letter},
                joints={'hinge':NativeJointMapping(native_name='hinge_'+letter,position_scale=1.0 if letter=='a' else -1.0,unit='rad')},
                native_world_to_canonical_rotation=[1,0,0,0,1,0,0,0,1],canonical_translation_m=[0,0,0],role_frame_offsets_ref=offsets),
            semantic_state_schema_id='state_close_box_v1',initialization_adapter_id='initializer_mock_'+suffix,
            available_state_fields=definition.required_state_fields,goal_kinds=['JOINT_POSITION'],
            generator_ids=['generator_semantic_mock_v1','generator_augment_semantic_mock_v1'],
            validated_modes=[Mode.GENERATION,Mode.SESSION],reset_capability='SUBSET_AT_CONTROL_BOUNDARY')
        add(CompatibilityProfile,release_id=profile,task_release_id='task_portable_mock_v1',
            runtime_bundle_release_id=runtime,io_profile_id='io_mock_v1',resource_profile_id='resources_mock_v1',
            robot_profile_id='robot_mock_v1',controller_profile_id='controller_portable_mock_'+suffix,
            task_backend_binding_id=binding,supported_modes=[Mode.GENERATION,Mode.SESSION],
            reset_capability='SUBSET_AT_CONTROL_BOUNDARY')
        profiles.append(profile)
    for method,suffix in [('SCRIPT_PLANNER','script'),('DEMO_AUGMENT','augment')]:
        add(GenerationRecipe,release_id='recipe_portable_'+suffix+'_mock_v1',method=method,
            generator_id='generator_semantic_mock_v1' if method=='SCRIPT_PLANNER' else 'generator_augment_semantic_mock_v1',
            generator_release_id=('generator_semantic_mock_v1' if method=='SCRIPT_PLANNER' else 'generator_augment_semantic_mock_v1')+'_r1',
            task_release_id='task_portable_mock_v1',compatibility_profile_ids=profiles,
            source_required_fields=[] if method=='SCRIPT_PLANNER' else ['object_poses','stage_ranges','source_family_id'],
            sampling_preset_id='sampling_portable_mock_v1',quality_gate_id='quality_portable_mock_v1',
            command_mode='SEMANTIC_GOAL',goal_schema_id='goal_joint_v1',
            required_semantic_fields=definition.required_state_fields,required_goal_kinds=['JOINT_POSITION'])
    add(TrainingPreset,release_id='training_portable_mock_v1',task_release_id='task_portable_mock_v1',
        compatibility_profile_ids=profiles,authorized_case_set_ids=['cases_mock_train_v1'],
        max_episode_control_steps=3,reward_profile_id='reward_portable_mock_v1',
        success_evaluator_id=definition.success_evaluator_id,stop_on_success=True,sampler_id='sampler_portable_mock_v1')
