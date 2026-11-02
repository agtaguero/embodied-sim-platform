import type {ModelDescriptor, ModelDeployment, ModelExecutionProfile} from './external-models'

export interface RuntimeInspection { state: 'unchecked'|'checked'|'error'; checked_at: string | null; stale: boolean; refreshing: boolean; error: string | null }
export interface Backend { id: string; name: string; runtime_id?: string; available: boolean; reason?: string; capabilities?: {cuda_available?: boolean; render_device_available?: boolean; gpu_physics_available?: boolean} }
export interface BenchmarkTask { id: string; name: string; suite?: string; available?: boolean; reason?: string; max_episode_steps?: number; supported_robots?: (string | string[])[]; default_robot?: string | string[]; supported_control_modes?: string[]; supported_observation_modes?: string[]; default_observation_mode?: string; reference_initial_state_count?: number; protocol_presets?: {id: string; name: string; suite: string; max_episode_steps: number}[]; task_config_availability?: {clean: {available: boolean; reason?: string}; randomized: {available: boolean; reason?: string}} }
export interface Benchmark { id: string; name: string; description: string; version?: string; category?: string; tasks: BenchmarkTask[]; backends: Backend[]; policies: {id: string; name: string}[]; tags: string[]; runtime_inspection?: RuntimeInspection }
export interface SystemInfo { cpu_count?: number; memory_total_gb?: number; memory_available_gb?: number; gpu_available?: boolean; gpus?: {name: string; memory_total_mb?: number}[]; gpu_error?: string; python_version?: string; platform?: string; runtimes?: {id: string; python?: string; source_path?: string; available?: boolean}[]; runtime_inspection?: RuntimeInspection }
export interface Episode { episode: number; reward: number; steps: number; success?: boolean | null; terminated?: boolean; truncated?: boolean; outcome?: string; policy_error?: string | null; seed?: number }
export interface RunResult { episodes?: Episode[]; summary?: Record<string, unknown>; trajectory?: {step: number; values: number[]}[]; provenance?: Record<string, unknown>; model_identity?: Record<string, unknown>; evaluation_protocol?: Record<string, unknown>; validation_kind?: string; state?: {next_slot?: number; [key: string]: unknown}; requested_slots?: number; official_denominator?: number }
export type CaptureMode = 'none' | 'preview' | 'video'
export interface MediaClip { episode: number; file: string; frames: number; fps: number; duration_seconds: number; width: number; height: number }
export interface RunMediaRecord { mode: CaptureMode; status: 'disabled'|'waiting'|'recording'|'complete'|'interrupted'|'error'; frame_count: number; latest_frame?: {file: string; episode: number; step: number; sequence: number} | null; clips: MediaClip[]; error?: string | null }
export interface Run { id: string; status: 'queued'|'running'|'succeeded'|'failed'|'cancelled'; benchmark_id: string; task_id: string; backend_id: string; policy_id: string; episodes: number; max_steps: number; seed: number; capture_mode?: CaptureMode; init_state_index?: number; purpose?: 'environment_smoke_test'|'model_evaluation'; model_id?: string; source_kind?: string; robotwin_execution_id?: string; robotwin_stream_id?: string; created_at: string; started_at?: string; finished_at?: string; completed_episodes?: number; progress?: number; error?: string | null; result?: RunResult | null; execution_binding?: {runtime_id: string; python: string; python_version: string; versions: Record<string, string>} }
export interface Overview { system: SystemInfo; benchmarks: Benchmark[]; runs: Run[]; summary?: {total_runs?: number; completed_runs?: number; active_runs?: number; available_benchmarks?: number} }
export interface RunPage { items: Run[]; total: number; page: number; page_size: number; total_pages: number }
export interface LogLine { time: string; level: string; message: string }
export interface RuntimeConfig { python?: string; source_path?: string; [key: string]: unknown }
export interface Settings { runtimes: Record<string, RuntimeConfig> }
export interface NativeOptions { init_state_index?: number; robot_id?: string; control_mode?: string; observation_mode?: string; simulation_backend?: 'physx_cpu'|'physx_cuda'; robotwin_task_config?: 'clean'|'randomized'; dataset_split?: 'pretrain'|'target'; simpler_preset?: string }
export interface CreateRun extends NativeOptions { benchmark_id: string; task_id: string; backend_id: string; policy_id: string; episodes: number; max_steps: number; seed: number; capture_mode: CaptureMode }
export interface CreateBatch extends NativeOptions { benchmark_id: string; suite?: string; task_ids?: string[]; episodes: number; max_steps?: number; seed: number; policy_id: string; capture_mode: CaptureMode }
export interface Batch { id: string; benchmark_id: string; suite?: string | null; run_ids: string[]; planned_tasks: number; status: Run['status']; completed_tasks: number; failed_tasks: number; cancelled_tasks: number; deleted_tasks?: number; finished_tasks?: number; queued_tasks?: number; running_tasks?: number; coverage: number; environment_success_rate?: number | null; runs?: Run[] }
export interface ModelValidation { valid?: boolean; golden?: {observation: number[]; action: number[]}[]; error?: string; [key: string]: unknown }
export interface Model extends ModelExecutionProfile { id: string; name: string; status: 'VALIDATING'|'READY'|'REJECTED'|'UNVERIFIED'; algorithm: string; task_id?: string; weights_sha256?: string; manifest_sha256?: string; created_at: string; training?: Record<string, unknown>; validation?: ModelValidation | null; error?: string | null; model_kind: 'continuous_control_baseline'|'vision_language_action'|'external_policy_v2'; family_name?: string; version?: number; readiness_scope?: string; descriptor?: ModelDescriptor; deployment?: ModelDeployment | null; content_sha256?: string }
export interface PretrainedModel { key: string; name: string; repository: string; access_note: string; status: 'NOT_INSTALLED'|'INSTALLED'|'VALIDATING'|'READY'|'REJECTED'; installed_bytes: number; total_bytes?: number; model_id?: string; error?: string }
export interface EvaluationProtocol { id: string; benchmark_id: string; task_id: string; backend_id: string; episodes: number; max_steps: number; seed: number; metric: string; success_definition: string; kind: string; io_profile_id: string }
export type CompatibilityLevel = 'DIRECT'|'ADAPTED'|'EXPERIMENTAL'|'INCOMPATIBLE'
export type EvaluationReadiness = 'READY'|'NEEDS_PROBE'|'MISSING_ASSETS'|'MISSING_RUNTIME'|'ADAPTER_PENDING'
export interface ModelCompatibility { task_id: string; benchmark_id?: string; level: CompatibilityLevel; readiness: EvaluationReadiness; runnable?: boolean; reasons: string[]; notes: string[]; binding?: Record<string, unknown> | null }
export interface CreateEvaluationPlan { model_id: string; benchmark_id: string; suite?: string; task_ids?: string[]; episodes: number; seed: number; max_steps?: number; init_state_index: number; capture_mode: CaptureMode; robotwin_task_config?: 'clean'|'randomized'; dataset_split?: 'pretrain'|'target'; simulation_backend?: 'physx_cpu'|'physx_cuda'; controlled_arm?: 'left'|'right' }
export interface EvaluationPlan { id: string; model_id: string; benchmark_id: string; status: 'READY'|'BLOCKED'; items: ModelCompatibility[]; excluded: ModelCompatibility[]; runnable_tasks: number; requested_tasks: number }
export interface EvaluationBatch { id: string; plan_id: string; model_id?: string; benchmark_id?: string; status: Run['status']; runs: Run[]; coverage: number; requested_tasks: number; planned_tasks: number; completed_tasks: number; failed_tasks: number; cancelled_tasks: number; deleted_tasks?: number; success_rate?: number | null; error?: string | null }
export interface TrainingEpoch { iteration: number; best_mean_reward?: number; population_mean_reward?: number; [key: string]: unknown }
export interface TrainingReport { epochs?: TrainingEpoch[]; baseline_mean_reward?: number; trained_check_mean_reward?: number; actual_transitions?: number; parameters_changed?: boolean; [key: string]: unknown }
export interface TrainingConfig { name: string; iterations: number; population: number; episodes_per_candidate: number; seed: number; max_wall_seconds: number; max_env_steps: number }
export interface TrainingJob extends TrainingConfig { id: string; status: Run['status']; progress?: number; logs?: string[]; model_id?: string; report?: TrainingReport | null; error?: string | null; created_at: string; started_at?: string; finished_at?: string }

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, { ...init, headers: { 'Content-Type': 'application/json', ...init?.headers } })
  let data: unknown
  try { data = await response.json() } catch { throw new Error(`服务响应无法解析（HTTP ${response.status}）`) }
  if (!response.ok) {
    const value = data as {detail?: unknown; message?: string; error?: string}
    const detail = typeof value.detail === 'string' ? value.detail : Array.isArray(value.detail) ? value.detail.map((d: {msg?: string}) => d.msg).join('；') : value.detail && typeof value.detail === 'object' && 'message' in value.detail && typeof value.detail.message === 'string' ? value.detail.message : ''
    throw new Error(detail || value.message || value.error || `请求失败（HTTP ${response.status}）`)
  }
  return data as T
}
