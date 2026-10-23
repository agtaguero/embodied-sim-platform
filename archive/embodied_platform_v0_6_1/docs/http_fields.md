# HTTP 与 manifest 字段索引｜0.6.1

由 tools/export_contracts.py 生成。复杂语义见主文档与 portability_spec.md。

## AcceptedEpisode

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| logical_result_id | 是 | string |
| result_sha256 | 是 | string |
| result | 是 | #/components/schemas/EpisodeResult |

## Ack

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| accepted | 否 | boolean |

## ArtifactRecord

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| artifact_id | 是 | string |
| project_id | 是 | string |
| state | 是 | string |
| purpose | 是 | string |
| sha256 | 是 | string |
| size_bytes | 是 | integer |

## ArtifactRef

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| artifact_id | 是 | string |
| sha256 | 是 | string |
| size_bytes | 是 | integer |

## BackendMapping

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| entity_paths | 是 | object |
| joints | 是 | object |
| native_world_to_canonical_rotation | 是 | array |
| canonical_translation_m | 是 | array |
| native_length_to_m | 否 | number |
| role_frame_offsets_ref | 是 | #/components/schemas/ArtifactRef |

## BenchmarkMember

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| member_id | 是 | string |
| task_release_id | 是 | string |
| compatibility_profile_id | 是 | string |
| evaluation_protocol_id | 是 | string |
| weight | 否 | number |

## BenchmarkRelease

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| title | 是 | string |
| members | 是 | array |
| aggregation | 否 | string |
| require_full_coverage | 否 | boolean |

## Case

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| case_id | 是 | string |
| repeat_id | 是 | integer |
| initialization_kind | 是 | string |
| initial_state | 否 | [{"$ref": "#/components/schemas/ArtifactRef"}, {"type": "null"}] |
| canonical_scene_ref | 否 | [{"$ref": "#/components/schemas/ArtifactRef"}, {"type": "null"}] |
| initial_state_index | 否 | [{"type": "integer", "minimum": 0.0}, {"type": "null"}] |
| environment_seed | 是 | integer |
| policy_seed | 是 | integer |

## CatalogList

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| items | 是 | array |
| next_cursor | 否 | [{"type": "string"}, {"type": "null"}] |

## CatalogPublish

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| item | 是 | [{"$ref": "#/components/schemas/PolicyRuntimeRelease"}, {"$ref": "#/components/schemas/EvaluationExecutionProfile"}, {"$ref": "#/components/schemas/TaskRelease"}, {"$ref": "#/components/schemas/TaskBackendBinding"}, {"$ref": "#/components/schemas/RuntimeBundleRelease"}, {"$ref": "#/components/schemas/ResourceProfile"}, {"$ref": "#/components/schemas/CompatibilityProfile"}, {"$ref": "#/components/schemas/EvaluationProtocol"}, {"$ref": "#/components/schemas/BenchmarkRelease"}, {"$ref": "#/components/schemas/PolicyAdapterRelease"}, {"$ref": "#/components/schemas/GenerationRecipe"}, {"$ref": "#/components/schemas/IOProfile"}, {"$ref": "#/components/schemas/TrainingPreset"}] |

## ClaimRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| instance_id | 是 | string |
| pod_uid | 是 | string |
| run_spec_sha256 | 是 | string |

## CommitReceipt

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| logical_result_id | 是 | string |
| accepted | 否 | boolean |
| already_committed | 是 | boolean |

## CommitRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| fence_token | 是 | string |
| run_spec_sha256 | 是 | string |
| result | 是 | #/components/schemas/EpisodeResult |

## CompatibilityProfile

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| task_release_id | 是 | string |
| runtime_bundle_release_id | 是 | string |
| io_profile_id | 是 | string |
| resource_profile_id | 是 | string |
| robot_profile_id | 是 | string |
| controller_profile_id | 是 | string |
| supported_modes | 是 | array |
| reset_capability | 是 | string |
| task_backend_binding_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |

## ConnectionGrant

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| session_id | 是 | string |
| shards | 是 | array |

## DatasetList

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| items | 是 | array |
| next_cursor | 否 | [{"type": "string"}, {"type": "null"}] |

## DatasetManifest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| dataset_id | 是 | string |
| project_id | 是 | string |
| state | 是 | string |
| storage_format_id | 否 | string |
| task_release_id | 是 | string |
| io_profile_id | 是 | string |
| source_dataset_ids | 是 | array |
| source_family_ids | 是 | array |
| split | 是 | string |
| accepted_episodes | 是 | integer |
| shard_refs | 是 | array |
| provenance_run_ids | 是 | array |
| available_fields | 否 | array |
| augmentation_ready_recipe_ids | 否 | array |
| execution_provenance | 否 | [{"$ref": "#/components/schemas/ExecutionProvenance"}, {"type": "null"}] |

## DownloadGrant

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| artifact | 是 | #/components/schemas/ArtifactRef |
| download_url | 是 | string |
| expires_at | 是 | string |

## Empty

| 字段 | 必填 | 类型／引用 |
|---|---|---|

## EpisodeResult

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| run_id | 是 | string |
| member_id | 是 | string |
| compatibility_profile_id | 是 | string |
| case_id | 是 | string |
| repeat_id | 是 | integer |
| outcome | 是 | string |
| episode_id | 是 | string |
| control_steps | 是 | integer |
| end_reason | 是 | string |
| metrics | 否 | object |
| artifact_refs | 否 | array |
| policy_identity | 是 | #/components/schemas/PolicyResultIdentity |

## EvalCreate

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| benchmark_release_id | 是 | string |
| model_id | 是 | string |

## EvaluationExecutionProfile

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| compatibility_profile_id | 是 | string |
| policy_adapter_release_id | 是 | string |
| policy_runtime_release_id | 是 | string |
| policy_resource_profile_id | 是 | string |
| io_profile_id | 是 | string |
| placement | 否 | string |
| node_placement | 否 | string |
| transport | 否 | string |
| rpc_wait_timeout_ms | 否 | integer |
| recovery_deadline_ms | 否 | integer |
| startup_timeout_seconds | 否 | integer |
| max_prediction_compute_ms | 否 | integer |
| max_episode_commands | 否 | integer |

## EvaluationProtocol

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| case_manifest_ref | 是 | #/components/schemas/ArtifactRef |
| max_control_steps | 是 | integer |
| success_rule | 是 | string |
| success_hold_steps | 否 | integer |
| stop_on_success | 是 | boolean |
| success_evaluator_id | 是 | string |
| warmup_actions | 否 | array |
| max_infrastructure_attempts | 否 | integer |
| comparison_class | 是 | string |

## EvaluationReport

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| job_id | 是 | string |
| state | 是 | #/components/schemas/JobState |
| members | 是 | array |
| preliminary_score | 是 | [{"type": "number"}, {"type": "null"}] |
| complete_score | 是 | [{"type": "number"}, {"type": "null"}] |
| coverage | 是 | number |
| eligible_for_comparison | 是 | boolean |
| mock_result | 否 | boolean |

## ExecutionProvenance

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| task_release_id | 是 | string |
| compatibility_profile_id | 是 | string |
| runtime_bundle_release_id | 是 | string |
| task_backend_binding_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| backend | 是 | string |
| io_profile_id | 是 | string |
| controller_profile_id | 是 | string |
| run_spec_sha256 | 是 | string |
| generation_recipe_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| generator_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| source_binding_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| retarget_adapter_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |

## FinishRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| fence_token | 是 | string |
| outcome | 是 | string |
| error_code | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| dataset_manifest | 否 | [{"$ref": "#/components/schemas/DatasetManifest"}, {"type": "null"}] |

## GenerationCreate

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| generation_recipe_id | 是 | string |
| compatibility_profile_id | 是 | string |
| source_dataset_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| target_accepted_episodes | 是 | integer |
| max_candidates | 是 | integer |
| max_wall_seconds | 是 | integer |
| sampler_seed | 是 | integer |

## GenerationRecipe

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| method | 是 | string |
| generator_id | 是 | string |
| task_release_id | 是 | string |
| generator_release_id | 是 | string |
| compatibility_profile_ids | 是 | array |
| source_required_fields | 是 | array |
| sampling_preset_id | 是 | string |
| quality_gate_id | 是 | string |
| command_mode | 否 | string |
| goal_schema_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| required_semantic_fields | 否 | array |
| required_goal_kinds | 否 | array |
| source_transfer_policy | 否 | string |
| retarget_adapter_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |

## GeneratorInstallation

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| generator_id | 是 | string |
| generator_release_id | 是 | string |
| distribution | 是 | string |
| version | 是 | string |
| source_commit | 是 | string |
| wheel_filename | 是 | string |
| wheel_ref | 是 | #/components/schemas/ArtifactRef |
| entry_point_group | 否 | string |
| entry_point_name | 是 | string |
| entry_point_value | 是 | string |
| api_version | 否 | string |
| methods | 是 | array |
| command_modes | 是 | array |
| validation_evidence_refs | 否 | array |

## HeartbeatRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| fence_token | 是 | string |
| progress_completed | 是 | integer |

## IOProfile

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| observations | 是 | array |
| action | 是 | #/components/schemas/TensorDefinition |
| action_space_kind | 是 | string |
| action_names | 是 | array |
| lower_bound | 是 | array |
| upper_bound | 是 | array |
| action_semantics | 是 | string |
| image_orientation | 是 | string |
| observation_timing | 否 | string |
| control_period_ns | 是 | integer |
| physics_step_ns | 是 | integer |

## ImportCreate

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| source | 是 | #/components/schemas/ArtifactRef |
| import_format_id | 否 | string |
| task_release_id | 是 | string |
| io_profile_id | 是 | string |

## JobList

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| items | 是 | array |
| next_cursor | 否 | [{"type": "string"}, {"type": "null"}] |

## JobRecord

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| job_id | 是 | string |
| project_id | 是 | string |
| kind | 是 | string |
| state | 是 | #/components/schemas/JobState |
| progress_completed | 是 | integer |
| progress_total | 是 | integer |
| attempt_ids | 是 | array |
| dataset_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| error_code | 否 | [{"type": "string"}, {"type": "null"}] |
| created_at | 是 | string |

## JobState

| 字段 | 必填 | 类型／引用 |
|---|---|---|

## LeaseGrant

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| attempt_id | 是 | string |
| instance_id | 是 | string |
| fence_token | 是 | string |
| lease_generation | 是 | integer |
| expires_at | 是 | string |
| pending_cases | 是 | array |

## MemberReport

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| member_id | 是 | string |
| compatibility_profile_id | 是 | string |
| planned | 是 | integer |
| valid | 是 | integer |
| success | 是 | integer |
| policy_errors | 是 | integer |
| coverage | 是 | number |
| task_success_rate | 是 | [{"type": "number"}, {"type": "null"}] |

## Mode

| 字段 | 必填 | 类型／引用 |
|---|---|---|

## ModelCreate

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| policy_adapter_release_id | 是 | string |
| io_profile_id | 是 | string |
| weights | 是 | #/components/schemas/ArtifactRef |
| configuration | 是 | #/components/schemas/ArtifactRef |
| normalization | 否 | [{"$ref": "#/components/schemas/ArtifactRef"}, {"type": "null"}] |
| checkpoint_format | 是 | string |
| training_run_ref | 否 | [{"type": "string"}, {"type": "null"}] |
| training_dataset_ids | 否 | array |

## ModelList

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| items | 是 | array |
| next_cursor | 否 | [{"type": "string"}, {"type": "null"}] |

## ModelRecord

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| model_id | 是 | string |
| project_id | 是 | string |
| state | 是 | string |
| manifest | 是 | #/components/schemas/ModelCreate |
| validation_report_ref | 否 | [{"$ref": "#/components/schemas/ArtifactRef"}, {"type": "null"}] |
| mock_validation_only | 否 | boolean |

## NativeJointMapping

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| native_name | 是 | string |
| position_scale | 否 | number |
| position_offset | 否 | number |
| unit | 是 | string |

## PolicyAdapterRelease

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| algorithm | 是 | string |
| io_profile_id | 是 | string |
| checkpoint_formats | 是 | array |
| observation_history | 是 | integer |
| prediction_horizon | 是 | integer |
| execution_horizon | 是 | integer |
| config_schema_ref | 是 | #/components/schemas/ArtifactRef |

## PolicyArtifactRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| policy_epoch | 是 | string |
| environment_run_spec_sha256 | 是 | string |

## PolicyConnectionGrant

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| endpoint | 是 | string |
| server_name | 是 | string |
| bearer_token | 是 | string |
| expires_at | 是 | string |
| tls_required | 否 | boolean |
| identity | 是 | #/components/schemas/PolicyResultIdentity |
| environment_run_spec_sha256 | 是 | string |

## PolicyConnectionRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| fence_token | 是 | string |

## PolicyResultIdentity

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| model_id | 是 | string |
| model_manifest_sha256 | 是 | string |
| policy_runtime_release_id | 是 | string |
| policy_adapter_release_id | 是 | string |
| execution_profile_id | 是 | string |
| policy_epoch | 是 | string |

## PolicyRuntimeRelease

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| image_ref | 是 | string |
| policy_protocol_version | 否 | string |
| software_versions | 是 | object |
| policy_adapter_ids | 是 | array |

## PolicyWorkerSpec

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| schema_version | 否 | string |
| project_id | 是 | string |
| run_id | 是 | string |
| member_id | 是 | string |
| shard_id | 是 | string |
| attempt_id | 是 | string |
| environment_run_spec_sha256 | 是 | string |
| binding | 是 | #/components/schemas/RemotePolicyBinding |
| io | 是 | #/components/schemas/IOProfile |
| model | 是 | #/components/schemas/ModelCreate |

## PortableTaskDefinition

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| semantic_convention | 否 | string |
| task_logic_id | 是 | string |
| semantic_state_schema_id | 是 | string |
| initialization_schema_ref | 是 | #/components/schemas/ArtifactRef |
| goal_schema_id | 是 | string |
| success_evaluator_id | 是 | string |
| failure_evaluator_id | 是 | string |
| evaluator_parameters_schema_id | 是 | string |
| evaluator_parameters | 否 | object |
| entity_roles | 是 | array |
| joint_roles | 否 | array |
| required_state_fields | 是 | array |

## Problem

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| type | 是 | string |
| title | 是 | string |
| status | 是 | integer |
| detail | 是 | string |
| instance | 是 | string |
| code | 是 | string |
| request_id | 是 | string |
| retryable | 否 | boolean |
| violations | 否 | array |

## RemotePolicyBinding

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| execution | 否 | string |
| model_id | 是 | string |
| model_manifest_sha256 | 是 | string |
| policy_epoch | 是 | string |
| runtime | 是 | #/components/schemas/PolicyRuntimeRelease |
| adapter | 是 | #/components/schemas/PolicyAdapterRelease |
| resources | 是 | #/components/schemas/ResourceProfile |
| execution_profile | 是 | #/components/schemas/EvaluationExecutionProfile |

## RenewRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| lease_seconds | 否 | integer |

## ResourceProfile

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| cpu_millicores | 是 | integer |
| memory_bytes | 是 | integer |
| gpu_count | 是 | integer |
| envs_per_shard | 是 | integer |
| max_request_bytes | 否 | integer |
| max_response_bytes | 否 | integer |
| node_pool | 是 | string |

## RunSpec

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| schema_version | 否 | string |
| run_id | 是 | string |
| project_id | 是 | string |
| member_id | 是 | string |
| shard_id | 是 | string |
| attempt_id | 是 | string |
| mode | 是 | #/components/schemas/Mode |
| task | 是 | #/components/schemas/TaskRelease |
| runtime | 是 | #/components/schemas/RuntimeBundleRelease |
| compatibility | 是 | #/components/schemas/CompatibilityProfile |
| io | 是 | #/components/schemas/IOProfile |
| resources | 是 | #/components/schemas/ResourceProfile |
| protocol | 否 | [{"$ref": "#/components/schemas/EvaluationProtocol"}, {"type": "null"}] |
| cases | 否 | array |
| policy | 否 | [{"$ref": "#/components/schemas/RemotePolicyBinding"}, {"type": "null"}] |
| generation | 否 | [{"$ref": "#/components/schemas/GenerationCreate"}, {"type": "null"}] |
| recipe | 否 | [{"$ref": "#/components/schemas/GenerationRecipe"}, {"type": "null"}] |
| session | 否 | [{"$ref": "#/components/schemas/SessionCreate"}, {"type": "null"}] |
| training_preset | 否 | [{"$ref": "#/components/schemas/TrainingPreset"}, {"type": "null"}] |
| task_backend_binding | 否 | [{"$ref": "#/components/schemas/TaskBackendBinding"}, {"type": "null"}] |
| session_id | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |
| worker_epoch | 否 | [{"type": "string", "pattern": "^[a-z][a-z0-9_.:-]{1,127}$"}, {"type": "null"}] |

## RuntimeBundleRelease

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| image_ref | 是 | string |
| backend | 是 | string |
| execution_kind | 是 | string |
| step_owner | 是 | string |
| adapter_id | 是 | string |
| software_versions | 是 | object |
| supported_modes | 是 | array |
| generator_ids | 是 | array |
| generator_installations | 否 | array |
| dependency_lock_ref | 否 | [{"$ref": "#/components/schemas/ArtifactRef"}, {"type": "null"}] |

## SessionCreate

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| compatibility_profile_id | 是 | string |
| num_envs | 是 | integer |
| preferred_envs_per_shard | 是 | integer |
| training_preset_id | 是 | string |
| lease_seconds | 否 | integer |
| max_wall_seconds | 否 | integer |
| max_env_control_steps | 否 | integer |

## SessionList

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| items | 是 | array |
| next_cursor | 否 | [{"type": "string"}, {"type": "null"}] |

## SessionRecord

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| session_id | 是 | string |
| project_id | 是 | string |
| state | 是 | #/components/schemas/SessionState |
| spec | 是 | #/components/schemas/SessionCreate |
| shards | 是 | array |
| lease_expires_at | 是 | string |
| hard_deadline | 是 | string |

## SessionShard

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| shard_id | 是 | string |
| worker_epoch | 是 | string |
| num_envs | 是 | integer |
| state | 是 | string |

## SessionState

| 字段 | 必填 | 类型／引用 |
|---|---|---|

## ShardConnection

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| shard_id | 是 | string |
| worker_epoch | 是 | string |
| endpoint | 是 | string |
| server_name | 是 | string |
| bearer_token | 是 | string |
| expires_at | 是 | string |
| tls_required | 否 | boolean |

## TaskBackendBinding

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| task_release_id | 是 | string |
| runtime_bundle_release_id | 是 | string |
| backend | 是 | string |
| io_profile_id | 是 | string |
| robot_profile_id | 是 | string |
| controller_profile_id | 是 | string |
| binding_adapter_id | 是 | string |
| controller_adapter_id | 是 | string |
| adapter_configuration_schema_id | 是 | string |
| adapter_configuration_ref | 是 | #/components/schemas/ArtifactRef |
| asset_manifest_ref | 是 | #/components/schemas/ArtifactRef |
| mapping | 是 | #/components/schemas/BackendMapping |
| semantic_state_schema_id | 是 | string |
| initialization_adapter_id | 是 | string |
| available_state_fields | 是 | array |
| goal_kinds | 是 | array |
| generator_ids | 是 | array |
| validated_modes | 是 | array |
| reset_capability | 是 | string |

## TaskRelease

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| task_key | 是 | string |
| title | 是 | string |
| family | 是 | string |
| task_kind | 否 | string |
| native_suite | 否 | [{"type": "string"}, {"type": "null"}] |
| native_task_key | 否 | [{"type": "string"}, {"type": "null"}] |
| task_order_index | 否 | [{"type": "integer", "minimum": 0.0}, {"type": "null"}] |
| portable_definition | 否 | [{"$ref": "#/components/schemas/PortableTaskDefinition"}, {"type": "null"}] |
| source_commit | 是 | string |
| task_context | 是 | string |
| locale | 否 | string |
| assets | 是 | array |

## TensorDefinition

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| name | 是 | string |
| dtype | 是 | string |
| shape_per_env | 是 | array |
| axes | 是 | array |
| unit | 是 | string |
| frame | 是 | string |

## TrainingPreset

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| release_id | 是 | string |
| status | 否 | string |
| contract_version | 否 | string |
| evidence_refs | 否 | array |
| is_mock | 否 | boolean |
| kind | 否 | string |
| task_release_id | 是 | string |
| compatibility_profile_ids | 是 | array |
| authorized_case_set_ids | 是 | array |
| max_episode_control_steps | 是 | integer |
| reward_profile_id | 是 | string |
| success_evaluator_id | 是 | string |
| stop_on_success | 是 | boolean |
| sampler_id | 是 | string |

## UploadGrant

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| artifact | 是 | #/components/schemas/ArtifactRecord |
| upload_url | 是 | string |
| method | 否 | string |
| expires_at | 是 | string |
| required_headers | 是 | object |

## UploadRequest

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| purpose | 是 | string |
| filename | 是 | string |
| media_type | 是 | string |
| sha256 | 是 | string |
| size_bytes | 是 | integer |

## Violation

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| field | 是 | string |
| description | 是 | string |

## WorkerArtifactComplete

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| fence_token | 是 | string |

## WorkerArtifactPrepare

| 字段 | 必填 | 类型／引用 |
|---|---|---|
| fence_token | 是 | string |
| upload | 是 | #/components/schemas/UploadRequest |

