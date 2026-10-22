"""Normative HTTP/manifest models. Changes require contract-version review."""
from __future__ import annotations
from datetime import datetime
from enum import Enum
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

ID=Annotated[str,Field(pattern=r'^[a-z][a-z0-9_.:-]{1,127}$')]
SHA=Annotated[str,Field(pattern=r'^[a-f0-9]{64}$')]
Positive=Annotated[int,Field(gt=0)]
class Spec(BaseModel):
    model_config=ConfigDict(extra='forbid', allow_inf_nan=False, validate_default=True)
class Mode(str,Enum):
    EVALUATION='EVALUATION'; GENERATION='GENERATION'; SESSION='SESSION'
class JobState(str,Enum):
    QUEUED='QUEUED'; PROVISIONING='PROVISIONING'; RUNNING='RUNNING'; FINALIZING='FINALIZING'
    SUCCEEDED='SUCCEEDED'; PARTIALLY_SUCCEEDED='PARTIALLY_SUCCEEDED'; FAILED='FAILED'
    CANCEL_REQUESTED='CANCEL_REQUESTED'; CANCELLED='CANCELLED'
class SessionState(str,Enum):
    ALLOCATING='ALLOCATING'; READY='READY'; RUNNING='RUNNING'; RECOVERING='RECOVERING'
    DRAINING='DRAINING'; CLOSED='CLOSED'; EXPIRED='EXPIRED'; FAILED='FAILED'
class ArtifactRef(Spec):
    artifact_id:ID; sha256:SHA; size_bytes:Annotated[int,Field(ge=0)]
class Violation(Spec):
    field:str; description:str
class Problem(Spec):
    type:str; title:str; status:int; detail:str; instance:str; code:str; request_id:str
    retryable:bool=False; violations:list[Violation]=Field(default_factory=list)
class Publication(Spec):
    release_id:ID
    status:Literal['DRAFT','PUBLISHED','RETIRED']='DRAFT'
    contract_version:Literal['0.6.1']='0.6.1'
    evidence_refs:list[ArtifactRef]=Field(default_factory=list)
    is_mock:bool=False
class TensorDefinition(Spec):
    name:ID
    dtype:Literal['BOOL','UINT8','INT32','INT64','FLOAT32','FLOAT64']
    shape_per_env:list[Positive]
    axes:list[str]
    unit:str
    frame:str
    @model_validator(mode='after')
    def axes_match(self):
        if len(self.axes)!=len(self.shape_per_env):raise ValueError('axes must match rank')
        return self
class IOProfile(Publication):
    kind:Literal['io-profiles']='io-profiles'
    observations:list[TensorDefinition]
    action:TensorDefinition
    action_space_kind:Literal['PHYSICAL','NATIVE_NORMALIZED']
    action_names:list[str]
    lower_bound:list[float]; upper_bound:list[float]
    # Arrays are always declared; scalar transforms, units and order cannot be guessed.
    action_semantics:str
    image_orientation:Literal['TOP_LEFT_RGB','NATIVE_DOCUMENTED']
    observation_timing:Literal['POST_CONTROL_BOUNDARY']='POST_CONTROL_BOUNDARY'
    control_period_ns:Positive
    physics_step_ns:Positive
    @model_validator(mode='after')
    def check_action(self):
        import math
        n=math.prod(self.action.shape_per_env)
        if self.action.dtype!='FLOAT32':raise ValueError('v1 actions are FLOAT32')
        if any(len(a)!=n for a in (self.lower_bound,self.upper_bound,self.action_names)):
            raise ValueError('action bounds and names must match flattened action size')
        if any(a>=b for a,b in zip(self.lower_bound,self.upper_bound)):raise ValueError('invalid bounds')
        if self.control_period_ns%self.physics_step_ns:raise ValueError('nonintegral physics decimation')
        names=[a.name for a in self.observations]
        if len(names)!=len(set(names)):raise ValueError('duplicate observation names')
        return self
class PortableTaskDefinition(Spec):
    """Shared semantics; native paths and solver parameters belong in the binding."""
    semantic_convention:Literal['SI_RH_ZUP_WXYZ_V1']='SI_RH_ZUP_WXYZ_V1'
    task_logic_id:ID
    semantic_state_schema_id:ID
    initialization_schema_ref:ArtifactRef
    goal_schema_id:ID
    success_evaluator_id:ID
    failure_evaluator_id:ID
    evaluator_parameters_schema_id:ID
    evaluator_parameters:dict[str,float]=Field(default_factory=dict)
    entity_roles:Annotated[list[ID],Field(min_length=1)]
    joint_roles:list[ID]=Field(default_factory=list)
    required_state_fields:Annotated[list[str],Field(min_length=1)]
    @model_validator(mode='after')
    def unique_roles(self):
        for xs in (self.entity_roles,self.joint_roles,self.required_state_fields):
            if len(xs)!=len(set(xs)):raise ValueError('duplicate semantic role/field')
        return self

class TaskRelease(Publication):
    kind:Literal['tasks']='tasks'
    task_key:ID; title:str; family:ID
    task_kind:Literal['NATIVE_TASK','PORTABLE_TASK']='NATIVE_TASK'
    native_suite:str|None=None; native_task_key:str|None=None
    task_order_index:Annotated[int,Field(ge=0)]|None=None
    portable_definition:PortableTaskDefinition|None=None
    source_commit:Annotated[str,Field(pattern=r'^[a-f0-9]{40}$')]
    task_context:str; locale:str='en'
    assets:list[ArtifactRef]
    @model_validator(mode='after')
    def task_shape(self):
        if self.task_kind=='NATIVE_TASK':
            if not self.native_suite or not self.native_task_key or self.portable_definition is not None:
                raise ValueError('native task requires native identity and no portable definition')
        elif self.portable_definition is None or any(x is not None for x in (self.native_suite,self.native_task_key,self.task_order_index)):
            raise ValueError('portable task requires semantic definition and forbids native identity')
        return self

class NativeJointMapping(Spec):
    native_name:str
    # canonical_position = native_position * scale + offset; velocity uses scale only.
    position_scale:float=1.0
    position_offset:float=0.0
    unit:Literal['rad','m']
    @model_validator(mode='after')
    def scale_nonzero(self):
        if self.position_scale==0:raise ValueError('joint scale must be nonzero')
        return self

class BackendMapping(Spec):
    entity_paths:dict[str,str]
    joints:dict[str,NativeJointMapping]
    # Row-major proper rotation R; p_world = R @ (native_length_to_m * p_native) + t.
    native_world_to_canonical_rotation:Annotated[list[float],Field(min_length=9,max_length=9)]
    canonical_translation_m:Annotated[list[float],Field(min_length=3,max_length=3)]
    native_length_to_m:Annotated[float,Field(gt=0)]=1.0
    role_frame_offsets_ref:ArtifactRef
    @model_validator(mode='after')
    def proper_rotation(self):
        r=self.native_world_to_canonical_rotation
        for i in range(3):
            for j in range(3):
                if abs(sum(r[3*k+i]*r[3*k+j] for k in range(3))-(1 if i==j else 0))>1e-6:
                    raise ValueError('world rotation must be orthonormal')
        det=r[0]*(r[4]*r[8]-r[5]*r[7])-r[1]*(r[3]*r[8]-r[5]*r[6])+r[2]*(r[3]*r[7]-r[4]*r[6])
        if abs(det-1)>1e-6:raise ValueError('world rotation must be right-handed')
        return self

class TaskBackendBinding(Publication):
    kind:Literal['task-backend-bindings']='task-backend-bindings'
    task_release_id:ID
    runtime_bundle_release_id:ID
    backend:Literal['MUJOCO','SAPIEN','ISAAC_SIM','MOCK']
    io_profile_id:ID
    robot_profile_id:ID
    controller_profile_id:ID
    binding_adapter_id:ID
    controller_adapter_id:ID
    # adapter_configuration_ref freezes physics, drive and sensor settings;
    # its registered schema is adapter_configuration_schema_id.
    adapter_configuration_schema_id:ID
    adapter_configuration_ref:ArtifactRef
    asset_manifest_ref:ArtifactRef
    mapping:BackendMapping
    semantic_state_schema_id:ID
    initialization_adapter_id:ID
    available_state_fields:list[str]
    goal_kinds:list[Literal['JOINT_POSITION','EE_POSE','GRIPPER_WIDTH']]
    generator_ids:list[ID]
    validated_modes:Annotated[list[Mode],Field(min_length=1)]
    reset_capability:Literal['FULL_SHARD_ONLY','SUBSET_AT_CONTROL_BOUNDARY']
    @model_validator(mode='after')
    def evidence(self):
        if self.status=='PUBLISHED' and not self.is_mock and not self.evidence_refs:
            raise ValueError('real published binding requires validation evidence')
        if len(self.validated_modes)!=len(set(self.validated_modes)):
            raise ValueError('duplicate validated mode')
        return self

class GeneratorInstallation(Spec):
    """Immutable generator binary and entry point installed at image build time."""
    generator_id:ID
    generator_release_id:ID
    distribution:Annotated[str,Field(pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$')]
    version:Annotated[str,Field(pattern=r'^[0-9][A-Za-z0-9.!+_-]*$')]
    source_commit:Annotated[str,Field(pattern=r'^[a-f0-9]{40}$')]
    wheel_filename:Annotated[str,Field(pattern=r'^[A-Za-z0-9_.+!-]+\.whl$')]
    wheel_ref:ArtifactRef
    entry_point_group:Literal['embodied_platform.generators']='embodied_platform.generators'
    entry_point_name:Annotated[str,Field(pattern=r'^[A-Za-z0-9_.-]+$')]
    entry_point_value:Annotated[str,Field(pattern=r'^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$')]
    api_version:Literal['generation.v1']='generation.v1'
    methods:Annotated[list[Literal['SCRIPT_PLANNER','DEMO_AUGMENT']],Field(min_length=1)]
    command_modes:Annotated[list[Literal['NATIVE_ACTION','SEMANTIC_GOAL']],Field(min_length=1)]
    validation_evidence_refs:list[ArtifactRef]=Field(default_factory=list)
    @model_validator(mode='after')
    def exact_version_and_unique(self):
        from packaging.version import Version
        Version(self.version)
        if self.wheel_ref.size_bytes<=0:raise ValueError('wheel must be nonempty')
        if len(self.methods)!=len(set(self.methods)) or len(self.command_modes)!=len(set(self.command_modes)):
            raise ValueError('duplicate generator capability')
        return self

def validate_generator_inventory(modes, ids, installations, lock_ref):
    if not modes or len(modes)!=len(set(modes)):raise ValueError('supported_modes must be nonempty and unique')
    installed=[g.generator_id for g in installations]
    if len(installed)!=len(set(installed)) or len(ids)!=len(set(ids)) or set(ids)!=set(installed):
        raise ValueError('generator_ids must exactly match installed inventory')
    eps=[(g.entry_point_group,g.entry_point_name) for g in installations]
    if len(eps)!=len(set(eps)):raise ValueError('ambiguous generator entry point')
    packages={}
    for g in installations:
        identity=(g.version,g.source_commit,g.wheel_filename,g.wheel_ref.sha256,g.wheel_ref.size_bytes)
        if g.distribution in packages and packages[g.distribution]!=identity:
            raise ValueError('conflicting generator distribution artifacts')
        packages[g.distribution]=identity
    if Mode.GENERATION in modes:
        if not installations or lock_ref is None or lock_ref.size_bytes<=0:
            raise ValueError('GENERATION requires pinned installations and full dependency lock')
    elif ids or installations:raise ValueError('runtime without GENERATION must not include generator plugins')

class GeneratorBuildManifest(Spec):
    # Build metadata cannot contain its own final image digest or post-build evidence.
    schema_version:Literal['generator-build.v1']='generator-build.v1'
    runtime_bundle_release_id:ID
    supported_modes:list[Mode]
    generator_ids:list[ID]
    generator_installations:list[GeneratorInstallation]
    dependency_lock_ref:ArtifactRef|None=None
    @model_validator(mode='after')
    def inventory(self):
        if any(g.validation_evidence_refs for g in self.generator_installations):
            raise ValueError('post-build evidence is not embedded in image manifest')
        validate_generator_inventory(self.supported_modes,self.generator_ids,self.generator_installations,self.dependency_lock_ref)
        return self

class RuntimeBundleRelease(Publication):
    kind:Literal['runtimes']='runtimes'
    image_ref:Annotated[str,Field(pattern=r'^.+@sha256:[a-f0-9]{64}$')]
    backend:Literal['MUJOCO','SAPIEN','ISAAC_SIM','MOCK']
    execution_kind:Literal['NATIVE_WRAPPER','MANAGED_TASK']
    step_owner:Literal['NATIVE_ENV','PLATFORM_BACKEND']
    adapter_id:ID
    software_versions:dict[str,str]
    supported_modes:list[Mode]
    # Environment images never declare evaluated-policy implementations.
    generator_ids:list[ID]
    generator_installations:list[GeneratorInstallation]=Field(default_factory=list)
    dependency_lock_ref:ArtifactRef|None=None
    @model_validator(mode='after')
    def step_boundary(self):
        if (self.execution_kind=='NATIVE_WRAPPER')!=(self.step_owner=='NATIVE_ENV'):
            raise ValueError('execution_kind and step_owner inconsistent')
        validate_generator_inventory(self.supported_modes,self.generator_ids,self.generator_installations,self.dependency_lock_ref)
        if self.status=='PUBLISHED' and not self.is_mock and any(not g.validation_evidence_refs for g in self.generator_installations):
            raise ValueError('published generator installation requires runtime-specific validation evidence')
        return self
class ResourceProfile(Publication):
    kind:Literal['resource-profiles']='resource-profiles'
    cpu_millicores:Positive; memory_bytes:Positive; gpu_count:Annotated[int,Field(ge=0)]
    envs_per_shard:Positive
    max_request_bytes:Positive=33554432; max_response_bytes:Positive=33554432
    node_pool:ID
class CompatibilityProfile(Publication):
    kind:Literal['compatibility-profiles']='compatibility-profiles'
    task_release_id:ID; runtime_bundle_release_id:ID; io_profile_id:ID; resource_profile_id:ID
    robot_profile_id:ID; controller_profile_id:ID
    supported_modes:list[Mode]
    reset_capability:Literal['FULL_SHARD_ONLY','SUBSET_AT_CONTROL_BOUNDARY']
    task_backend_binding_id:ID|None=None
class EvaluationProtocol(Publication):
    kind:Literal['evaluation-protocols']='evaluation-protocols'
    case_manifest_ref:ArtifactRef
    max_control_steps:Positive
    success_rule:Literal['ANY_STEP','FINAL_STEP','HOLD_STEPS','UPSTREAM_DEFINED']
    success_hold_steps:Annotated[int,Field(ge=0)]=0
    stop_on_success:bool
    success_evaluator_id:ID
    warmup_actions:list[list[float]]=Field(default_factory=list)
    max_infrastructure_attempts:Positive=2
    comparison_class:Literal['NATIVE_UPSTREAM_ALIGNED','NATIVE_PLATFORM_PROTOCOL','PORTED_PLATFORM_PROTOCOL']
    @model_validator(mode='after')
    def rule(self):
        if self.success_rule=='HOLD_STEPS' and self.success_hold_steps<1:raise ValueError('positive hold steps required')
        if self.success_rule!='HOLD_STEPS' and self.success_hold_steps:raise ValueError('hold applies only to HOLD_STEPS')
        return self
class BenchmarkMember(Spec):
    member_id:ID; task_release_id:ID; compatibility_profile_id:ID; evaluation_protocol_id:ID
    weight:Annotated[float,Field(gt=0)]=1.0
class BenchmarkRelease(Publication):
    kind:Literal['benchmarks']='benchmarks'
    title:str
    members:Annotated[list[BenchmarkMember],Field(min_length=1)]
    aggregation:Literal['WEIGHTED_TASK_MACRO']='WEIGHTED_TASK_MACRO'
    require_full_coverage:Literal[True]=True
    @model_validator(mode='after')
    def member_ids(self):
        ids=[m.member_id for m in self.members]
        if len(ids)!=len(set(ids)):raise ValueError('duplicate member_id')
        return self
class PolicyAdapterRelease(Publication):
    kind:Literal['algorithm-adapters']='algorithm-adapters'
    algorithm:ID
    io_profile_id:ID
    checkpoint_formats:list[Literal['SAFETENSORS','RESTRICTED_STATE_DICT','MOCK_JSON']]
    observation_history:Positive
    prediction_horizon:Positive
    execution_horizon:Positive
    config_schema_ref:ArtifactRef
    @model_validator(mode='after')
    def horizon(self):
        if self.execution_horizon>self.prediction_horizon:raise ValueError('execution exceeds prediction')
        return self
class PolicyRuntimeRelease(Publication):
    """Independent inference image; no native simulator or task evaluator."""
    kind:Literal['policy-runtimes']='policy-runtimes'
    image_ref:Annotated[str,Field(pattern=r'^.+@sha256:[a-f0-9]{64}$')]
    policy_protocol_version:Literal['1.0.0']='1.0.0'
    software_versions:dict[str,str]
    policy_adapter_ids:Annotated[list[ID],Field(min_length=1)]
    @model_validator(mode='after')
    def published_evidence(self):
        if self.status=='PUBLISHED' and not self.is_mock and not self.evidence_refs:
            raise ValueError('published policy runtime requires validation evidence')
        return self

class EvaluationExecutionProfile(Publication):
    """Verified pair: environment profile x inference runtime x algorithm/IO."""
    kind:Literal['evaluation-execution-profiles']='evaluation-execution-profiles'
    compatibility_profile_id:ID
    policy_adapter_release_id:ID
    policy_runtime_release_id:ID
    policy_resource_profile_id:ID
    io_profile_id:ID
    placement:Literal['SEPARATE_PODS']='SEPARATE_PODS'
    node_placement:Literal['ANY','PREFER_SAME_NODE','REQUIRE_SAME_NODE']='PREFER_SAME_NODE'
    transport:Literal['GRPC_TLS']='GRPC_TLS'
    rpc_wait_timeout_ms:Positive=5000
    recovery_deadline_ms:Positive=60000
    startup_timeout_seconds:Positive=600
    max_prediction_compute_ms:Positive=30000
    max_episode_commands:Positive=100000
    @model_validator(mode='after')
    def published_evidence(self):
        if self.recovery_deadline_ms < self.rpc_wait_timeout_ms:
            raise ValueError('recovery deadline must cover the RPC wait budget')
        if self.status=='PUBLISHED' and not self.is_mock and not self.evidence_refs:
            raise ValueError('published evaluation pair requires evidence')
        return self

class RemotePolicyBinding(Spec):
    execution:Literal['REMOTE_GRPC']='REMOTE_GRPC'
    model_id:ID
    model_manifest_sha256:SHA
    policy_epoch:ID
    runtime:PolicyRuntimeRelease
    adapter:PolicyAdapterRelease
    resources:ResourceProfile
    execution_profile:EvaluationExecutionProfile
    @model_validator(mode='after')
    def pair(self):
        e=self.execution_profile
        if (e.policy_runtime_release_id,e.policy_adapter_release_id,e.policy_resource_profile_id,e.io_profile_id)!=(self.runtime.release_id,self.adapter.release_id,self.resources.release_id,self.adapter.io_profile_id):
            raise ValueError('remote policy binding mismatch')
        if self.adapter.release_id not in self.runtime.policy_adapter_ids:
            raise ValueError('algorithm unsupported by policy runtime')
        return self

class PolicyResultIdentity(Spec):
    model_id:ID
    model_manifest_sha256:SHA
    policy_runtime_release_id:ID
    policy_adapter_release_id:ID
    execution_profile_id:ID
    policy_epoch:ID
    @classmethod
    def from_binding(cls,binding):
        return cls(model_id=binding.model_id,model_manifest_sha256=binding.model_manifest_sha256,
            policy_runtime_release_id=binding.runtime.release_id,
            policy_adapter_release_id=binding.adapter.release_id,
            execution_profile_id=binding.execution_profile.release_id,policy_epoch=binding.policy_epoch)

class GenerationRecipe(Publication):
    kind:Literal['generation-recipes']='generation-recipes'
    method:Literal['SCRIPT_PLANNER','DEMO_AUGMENT']
    generator_id:ID; task_release_id:ID
    generator_release_id:ID
    compatibility_profile_ids:list[ID]
    source_required_fields:list[str]
    sampling_preset_id:ID
    quality_gate_id:ID
    command_mode:Literal['NATIVE_ACTION','SEMANTIC_GOAL']='NATIVE_ACTION'
    goal_schema_id:ID|None=None
    required_semantic_fields:list[str]=Field(default_factory=list)
    required_goal_kinds:list[Literal['JOINT_POSITION','EE_POSE','GRIPPER_WIDTH']]=Field(default_factory=list)
    source_transfer_policy:Literal['SAME_BINDING','VALIDATED_RETARGET']='SAME_BINDING'
    retarget_adapter_id:ID|None=None
    @model_validator(mode='after')
    def portable_generation(self):
        if self.command_mode=='SEMANTIC_GOAL' and (self.goal_schema_id is None or not self.required_goal_kinds):
            raise ValueError('semantic generator must declare goal schema and kinds')
        if self.command_mode=='NATIVE_ACTION' and (self.goal_schema_id is not None or self.required_goal_kinds):
            raise ValueError('native generator must not declare semantic goals')
        if self.source_transfer_policy=='VALIDATED_RETARGET' and (self.method!='DEMO_AUGMENT' or self.retarget_adapter_id is None):
            raise ValueError('cross-binding augmentation requires registered retarget adapter')
        if self.source_transfer_policy=='SAME_BINDING' and self.retarget_adapter_id is not None:
            raise ValueError('retarget adapter only for VALIDATED_RETARGET')
        return self
class TrainingPreset(Publication):
    kind:Literal['training-presets']='training-presets'
    task_release_id:ID
    compatibility_profile_ids:list[ID]
    authorized_case_set_ids:list[ID]
    max_episode_control_steps:Positive
    reward_profile_id:ID
    success_evaluator_id:ID
    stop_on_success:bool
    sampler_id:ID
CatalogItem=Annotated[PolicyRuntimeRelease|EvaluationExecutionProfile|TaskRelease|TaskBackendBinding|RuntimeBundleRelease|ResourceProfile|CompatibilityProfile|EvaluationProtocol|BenchmarkRelease|PolicyAdapterRelease|GenerationRecipe|IOProfile|TrainingPreset,Field(discriminator='kind')]
class CatalogList(Spec):
    items:list[CatalogItem]; next_cursor:str|None=None
class CatalogPublish(Spec):
    item:CatalogItem
class UploadRequest(Spec):
    purpose:Literal['WEIGHTS','MODEL_CONFIG','NORMALIZATION','DEMONSTRATION','RESULT','DATA_SHARD']
    filename:Annotated[str,Field(min_length=1,max_length=200)]
    media_type:str; sha256:SHA; size_bytes:Annotated[int,Field(ge=1,le=2147483648)]
class ArtifactRecord(Spec):
    artifact_id:ID; project_id:ID
    state:Literal['UPLOADING','VALIDATING','READY','REJECTED']
    purpose:str; sha256:SHA; size_bytes:int
class UploadGrant(Spec):
    artifact:ArtifactRecord; upload_url:str; method:Literal['PUT']='PUT'
    expires_at:datetime; required_headers:dict[str,str]
class DownloadGrant(Spec):
    artifact:ArtifactRef; download_url:str; expires_at:datetime
class Empty(Spec):pass
class ModelCreate(Spec):
    policy_adapter_release_id:ID; io_profile_id:ID
    weights:ArtifactRef; configuration:ArtifactRef; normalization:ArtifactRef|None=None
    checkpoint_format:Literal['SAFETENSORS','RESTRICTED_STATE_DICT','MOCK_JSON']
    training_run_ref:str|None=None; training_dataset_ids:list[ID]=Field(default_factory=list)
class ModelRecord(Spec):
    model_id:ID; project_id:ID
    state:Literal['VALIDATING','READY','REJECTED']
    manifest:ModelCreate
    validation_report_ref:ArtifactRef|None=None
    mock_validation_only:bool=False
class EvalCreate(Spec):
    benchmark_release_id:ID; model_id:ID
class GenerationCreate(Spec):
    generation_recipe_id:ID; compatibility_profile_id:ID
    source_dataset_id:ID|None=None
    target_accepted_episodes:Positive
    max_candidates:Positive
    max_wall_seconds:Positive
    sampler_seed:Annotated[int,Field(ge=0)]
    @model_validator(mode='after')
    def budget(self):
        if self.max_candidates<self.target_accepted_episodes:raise ValueError('candidate budget below target')
        return self
class ImportCreate(Spec):
    source:ArtifactRef
    import_format_id:Literal['internal.demonstration_episode.v1']='internal.demonstration_episode.v1'
    task_release_id:ID; io_profile_id:ID
class SessionCreate(Spec):
    compatibility_profile_id:ID
    num_envs:Annotated[int,Field(ge=1,le=4096)]
    preferred_envs_per_shard:Annotated[int,Field(ge=1,le=128)]
    training_preset_id:ID
    lease_seconds:Annotated[int,Field(ge=60,le=600)]=120
    max_wall_seconds:Annotated[int,Field(ge=60,le=86400)]=3600
    max_env_control_steps:Positive=1000000
class SessionShard(Spec):
    shard_id:ID; worker_epoch:ID; num_envs:Positive
    state:Literal['ALLOCATING','READY','RUNNING','RECOVERING','POISONED','CLOSED']
class SessionRecord(Spec):
    session_id:ID; project_id:ID; state:SessionState; spec:SessionCreate
    shards:list[SessionShard]
    lease_expires_at:datetime; hard_deadline:datetime
class ShardConnection(Spec):
    shard_id:ID; worker_epoch:ID; endpoint:str; server_name:str
    bearer_token:str; expires_at:datetime
    tls_required:bool=True
class ConnectionGrant(Spec):
    session_id:ID; shards:list[ShardConnection]
class RenewRequest(Spec):
    lease_seconds:Annotated[int,Field(ge=60,le=600)]=120
class JobRecord(Spec):
    job_id:ID; project_id:ID
    kind:Literal['EVALUATION','GENERATION','DATASET_IMPORT']
    state:JobState
    progress_completed:Annotated[int,Field(ge=0)]
    progress_total:Annotated[int,Field(ge=0)]
    attempt_ids:list[ID]
    dataset_id:ID|None=None
    error_code:str|None=None
    created_at:datetime
class JobList(Spec):
    items:list[JobRecord]; next_cursor:str|None=None
class Case(Spec):
    case_id:ID; repeat_id:Annotated[int,Field(ge=0)]
    initialization_kind:Literal['UPSTREAM_STATE','SEEDED_SAMPLER','CANONICAL_SCENE']
    initial_state:ArtifactRef|None=None
    canonical_scene_ref:ArtifactRef|None=None
    initial_state_index:Annotated[int,Field(ge=0)]|None=None
    environment_seed:Annotated[int,Field(ge=0)]
    policy_seed:Annotated[int,Field(ge=0)]
    @model_validator(mode='after')
    def init_fields(self):
        if self.initialization_kind=='UPSTREAM_STATE' and (self.initial_state is None or self.initial_state_index is None):
            raise ValueError('UPSTREAM_STATE requires artifact and index')
        if self.initialization_kind=='CANONICAL_SCENE' and self.canonical_scene_ref is None:
            raise ValueError('CANONICAL_SCENE requires explicit semantic scene artifact')
        if self.initialization_kind!='UPSTREAM_STATE' and (self.initial_state is not None or self.initial_state_index is not None):
            raise ValueError('native initial state cannot initialize another case kind')
        if self.initialization_kind!='CANONICAL_SCENE' and self.canonical_scene_ref is not None:
            raise ValueError('canonical scene artifact only for CANONICAL_SCENE')
        return self
class CaseManifest(Spec):
    case_set_id:ID; task_release_id:ID
    split:Literal['TRAIN','DEV','TEST']
    cases:Annotated[list[Case],Field(min_length=1)]
    @model_validator(mode='after')
    def keys(self):
        keys=[(c.case_id,c.repeat_id) for c in self.cases]
        if len(keys)!=len(set(keys)):raise ValueError('duplicate case/repeat')
        return self
class EpisodeResult(Spec):
    run_id:ID; member_id:ID; compatibility_profile_id:ID
    case_id:ID; repeat_id:Annotated[int,Field(ge=0)]
    outcome:Literal['SUCCESS','TASK_FAILURE','POLICY_ERROR']
    episode_id:ID
    control_steps:Annotated[int,Field(ge=0)]
    end_reason:ID
    metrics:dict[str,float]=Field(default_factory=dict)
    artifact_refs:list[ArtifactRef]=Field(default_factory=list)
    policy_identity:PolicyResultIdentity
class MemberReport(Spec):
    member_id:ID; compatibility_profile_id:ID
    planned:int; valid:int; success:int; policy_errors:int
    coverage:float; task_success_rate:float|None
class EvaluationReport(Spec):
    job_id:ID; state:JobState
    members:list[MemberReport]
    preliminary_score:float|None
    complete_score:float|None
    coverage:float
    eligible_for_comparison:bool
    mock_result:bool=False
class ExecutionProvenance(Spec):
    task_release_id:ID
    compatibility_profile_id:ID
    runtime_bundle_release_id:ID
    task_backend_binding_id:ID|None=None
    backend:Literal['MUJOCO','SAPIEN','ISAAC_SIM','MOCK']
    io_profile_id:ID
    controller_profile_id:ID
    run_spec_sha256:SHA
    generation_recipe_id:ID|None=None
    generator_id:ID|None=None
    source_binding_id:ID|None=None
    retarget_adapter_id:ID|None=None

class DatasetManifest(Spec):
    dataset_id:ID; project_id:ID
    state:Literal['BUILDING','READY','REJECTED','PARTIAL']
    storage_format_id:Literal['internal.episode_shard.v1','internal.episode_shard.v2']='internal.episode_shard.v1'
    task_release_id:ID; io_profile_id:ID
    source_dataset_ids:list[ID]
    source_family_ids:list[ID]
    split:Literal['TRAIN','DEV','TEST']
    accepted_episodes:Annotated[int,Field(ge=0)]
    shard_refs:list[ArtifactRef]
    provenance_run_ids:list[ID]
    available_fields:list[str]=Field(default_factory=list)
    augmentation_ready_recipe_ids:list[ID]=Field(default_factory=list)
    execution_provenance:ExecutionProvenance|None=None
    @model_validator(mode='after')
    def provenance_matches(self):
        p=self.execution_provenance
        if self.storage_format_id.endswith('.v2') and p is None:raise ValueError('v2 requires execution provenance')
        if self.storage_format_id.endswith('.v1') and p is not None:raise ValueError('new provenance requires v2 format')
        if p and (p.task_release_id!=self.task_release_id or p.io_profile_id!=self.io_profile_id):raise ValueError('dataset provenance mismatch')
        return self
class ClaimRequest(Spec):
    instance_id:ID; pod_uid:str
    run_spec_sha256:SHA
class LeaseGrant(Spec):
    attempt_id:ID; instance_id:ID; fence_token:ID
    lease_generation:Positive; expires_at:datetime
    pending_cases:list[Case]
class HeartbeatRequest(Spec):
    fence_token:ID
    progress_completed:Annotated[int,Field(ge=0)]
class CommitRequest(Spec):
    fence_token:ID; run_spec_sha256:SHA
    result:EpisodeResult
class CommitReceipt(Spec):
    logical_result_id:ID; accepted:Literal[True]=True; already_committed:bool
class FinishRequest(Spec):
    fence_token:ID
    outcome:Literal['COMPLETED','INFRASTRUCTURE_FAILURE','CONFIGURATION_FAILURE','CANCELLED']
    error_code:ID|None=None
    dataset_manifest:DatasetManifest|None=None
class Ack(Spec):
    accepted:bool=True
class PolicyConnectionRequest(Spec):
    fence_token:ID
class PolicyConnectionGrant(Spec):
    endpoint:str
    server_name:str
    bearer_token:str
    expires_at:datetime
    tls_required:bool=True
    identity:PolicyResultIdentity
    environment_run_spec_sha256:SHA
class PolicyArtifactRequest(Spec):
    policy_epoch:ID
    environment_run_spec_sha256:SHA

class RunSpec(Spec):
    schema_version:Literal['0.6.1']='0.6.1'
    run_id:ID; project_id:ID; member_id:ID; shard_id:ID; attempt_id:ID
    mode:Mode
    task:TaskRelease
    runtime:RuntimeBundleRelease
    compatibility:CompatibilityProfile
    io:IOProfile
    resources:ResourceProfile
    protocol:EvaluationProtocol|None=None
    cases:list[Case]=Field(default_factory=list)
    policy:RemotePolicyBinding|None=None
    generation:GenerationCreate|None=None
    recipe:GenerationRecipe|None=None
    session:SessionCreate|None=None
    training_preset:TrainingPreset|None=None
    task_backend_binding:TaskBackendBinding|None=None
    session_id:ID|None=None
    worker_epoch:ID|None=None
    @model_validator(mode='after')
    def bindings(self):
        c=self.compatibility
        if c.task_release_id!=self.task.release_id or c.runtime_bundle_release_id!=self.runtime.release_id or c.io_profile_id!=self.io.release_id or c.resource_profile_id!=self.resources.release_id:
            raise ValueError('RunSpec binding mismatch')
        if self.mode not in c.supported_modes or self.mode not in self.runtime.supported_modes:raise ValueError('mode unsupported')
        if self.mode==Mode.EVALUATION and (self.policy is None or self.protocol is None or not self.cases):raise ValueError('evaluation fields required')
        if self.mode==Mode.SESSION and (self.training_preset is None or self.session_id is None or self.worker_epoch is None or self.session is None or self.policy is not None or self.protocol is not None or self.generation is not None):raise ValueError('session cannot load policy or eval/generation plan')
        if self.mode==Mode.GENERATION and (self.recipe is None or self.generation is None or self.policy is not None):raise ValueError('generation recipe required; no user policy')
        if self.mode==Mode.GENERATION:
            if self.generation.compatibility_profile_id!=c.release_id or self.generation.generation_recipe_id!=self.recipe.release_id:
                raise ValueError('generation request snapshot mismatch')
            if self.session is not None or self.protocol is not None or self.cases:raise ValueError('generation cannot contain session/evaluation plan')
        if self.mode==Mode.SESSION:
            if self.session.compatibility_profile_id!=c.release_id or self.session.training_preset_id!=self.training_preset.release_id:
                raise ValueError('session profile/preset is immutable and must match')
        if self.mode==Mode.EVALUATION and any(x is not None for x in (self.generation,self.recipe,self.session,self.training_preset)):
            raise ValueError('evaluation cannot contain generation/session plan')
        if self.mode==Mode.EVALUATION:
            if self.policy.adapter.io_profile_id!=self.io.release_id or self.policy.execution_profile.compatibility_profile_id!=c.release_id:
                raise ValueError('environment and inference IO/profile mismatch')
        # Shared admission code is also used by HTTP before creating any workload.
        from .portability import validate_binding
        validate_binding(self.task,self.runtime,c,self.io,self.task_backend_binding,self.mode,self.recipe,self.training_preset)
        return self
class PolicyWorkerSpec(Spec):
    schema_version:Literal['0.6.1']='0.6.1'
    project_id:ID; run_id:ID; member_id:ID; shard_id:ID; attempt_id:ID
    environment_run_spec_sha256:SHA
    binding:RemotePolicyBinding
    io:IOProfile
    model:ModelCreate
    @model_validator(mode='after')
    def model_identity(self):
        import hashlib,json
        payload=json.dumps(self.model.model_dump(mode='json'),sort_keys=True,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
        if hashlib.sha256(payload).hexdigest()!=self.binding.model_manifest_sha256:
            raise ValueError('policy model manifest digest mismatch')
        if self.model.policy_adapter_release_id!=self.binding.adapter.release_id or self.model.io_profile_id!=self.io.release_id or self.io.release_id!=self.binding.execution_profile.io_profile_id:
            raise ValueError('policy model/adapter/IO mismatch')
        return self

class ModelList(Spec):
    items:list[ModelRecord]; next_cursor:str|None=None
class DatasetList(Spec):
    items:list[DatasetManifest]; next_cursor:str|None=None
class SessionList(Spec):
    items:list[SessionRecord]; next_cursor:str|None=None
class StageRange(Spec):
    stage_id:ID; start_step:Annotated[int,Field(ge=0)]; end_step_exclusive:Positive
    reference_entity:ID
    @model_validator(mode='after')
    def nonempty(self):
        if self.end_step_exclusive<=self.start_step:raise ValueError('empty stage')
        return self
class EpisodeMetadata(Spec):
    format_version:Literal['internal.episode.v1','internal.episode.v2']='internal.episode.v1'
    episode_id:ID; task_release_id:ID; io_profile_id:ID; source_family_id:ID
    split:Literal['TRAIN','DEV','TEST']; T:Positive
    array_file:str; array_sha256:SHA
    parent_episode_id:ID|None=None; candidate_id:ID|None=None
    object_poses_array_name:str|None=None
    stage_ranges:list[StageRange]=Field(default_factory=list)
    initialization_parameters_ref:ArtifactRef|None=None
    realized_initial_state_ref:ArtifactRef|None=None
    initialization_mapping_id:ID|None=None
    execution_provenance:ExecutionProvenance|None=None
    @model_validator(mode='after')
    def check_provenance(self):
        p=self.execution_provenance
        if self.format_version.endswith('.v2') and p is None:raise ValueError('v2 episode requires provenance')
        if self.format_version.endswith('.v1') and p is not None:raise ValueError('v1 episode cannot add v2 metadata')
        if p and (p.task_release_id!=self.task_release_id or p.io_profile_id!=self.io_profile_id):raise ValueError('episode provenance mismatch')
        if p and p.task_backend_binding_id and any(x is None for x in (self.initialization_parameters_ref,self.realized_initial_state_ref,self.initialization_mapping_id)):
            raise ValueError('portable episode must record sampled and realized initialization')
        if self.format_version.endswith('.v1') and any(x is not None for x in (self.initialization_parameters_ref,self.realized_initial_state_ref,self.initialization_mapping_id)):
            raise ValueError('initialization provenance requires v2')
        return self
class EpisodeShardIndex(Spec):
    storage_format_id:Literal['internal.episode_shard.v1','internal.episode_shard.v2']='internal.episode_shard.v1'
    episodes:Annotated[list[EpisodeMetadata],Field(min_length=1)]
    @model_validator(mode='after')
    def version_alignment(self):
        suffix=self.storage_format_id.rsplit('.',1)[1]
        if any(not ep.format_version.endswith('.'+suffix) for ep in self.episodes):raise ValueError('shard and episode format mismatch')
        if suffix=='v2':
            first=self.episodes[0].execution_provenance
            if any(ep.execution_provenance!=first for ep in self.episodes):raise ValueError('one execution provenance per shard')
        return self

class WorkerArtifactPrepare(Spec):
    fence_token:ID
    upload:UploadRequest
class WorkerArtifactComplete(Spec):
    fence_token:ID
class AcceptedEpisode(Spec):
    logical_result_id:ID
    result_sha256:SHA
    result:EpisodeResult


class ArtifactJobSpec(Spec):
    """CPU validation/import work; separate from physics RunSpec.
    Controller reserves result object and reads it after Pod exit; not a new HTTP API.
    """
    schema_version:Literal['0.6.1']='0.6.1'
    work_id:ID; project_id:ID; attempt_id:ID; instance_id:ID; lease_generation:Positive
    mode:Literal['MODEL_VALIDATION','DATASET_IMPORT']
    input_refs:Annotated[list[ArtifactRef],Field(min_length=1)]
    result_object_key:str
    model_id:ID|None=None
    model_manifest:ModelCreate|None=None
    policy_adapter:PolicyAdapterRelease|None=None
    import_request:ImportCreate|None=None
    dataset_id:ID|None=None
    io:IOProfile
    @model_validator(mode='after')
    def consistent(self):
        if self.mode=='MODEL_VALIDATION':
            if self.model_id is None or self.model_manifest is None or self.policy_adapter is None or self.import_request is not None:raise ValueError('model validation fields inconsistent')
            if self.model_manifest.io_profile_id!=self.io.release_id or self.policy_adapter.io_profile_id!=self.io.release_id:raise ValueError('model IO mismatch')
        else:
            if self.import_request is None or self.dataset_id is None or self.model_manifest is not None or self.policy_adapter is not None:raise ValueError('import fields inconsistent')
            if self.import_request.io_profile_id!=self.io.release_id:raise ValueError('import IO mismatch')
        return self
class VerificationCheck(Spec):
    check_id:ID; passed:bool; detail:str
class ArtifactJobReport(Spec):
    schema_version:Literal['0.6.1']='0.6.1'
    work_id:ID; project_id:ID; attempt_id:ID; instance_id:ID; lease_generation:Positive
    input_spec_sha256:SHA
    verdict:Literal['ACCEPT','REJECT']
    checks:Annotated[list[VerificationCheck],Field(min_length=1)]
    error_code:ID|None=None
    produced_artifact_refs:list[ArtifactRef]=Field(default_factory=list)
    dataset_manifest:DatasetManifest|None=None
    @model_validator(mode='after')
    def check_accept(self):
        if self.verdict=='ACCEPT' and (self.error_code is not None or not all(c.passed for c in self.checks)):raise ValueError('accept requires all checks passed')
        if self.verdict=='REJECT' and self.error_code is None:raise ValueError('reject requires error code')
        return self
