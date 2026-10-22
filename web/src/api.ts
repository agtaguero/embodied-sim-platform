export interface Backend { id: string; name: string; runtime_id?: string; available: boolean; reason?: string }
export interface Benchmark { id: string; name: string; description: string; version?: string; category?: string; tasks: {id: string; name: string}[]; backends: Backend[]; policies: {id: string; name: string}[]; tags: string[] }
export interface SystemInfo { cpu_count?: number; memory_total_gb?: number; memory_available_gb?: number; gpu_available?: boolean; gpus?: {name: string; memory_total_mb?: number}[]; gpu_error?: string; python_version?: string; platform?: string; runtimes?: {id: string; python?: string; source_path?: string; available?: boolean}[] }
export interface Episode { episode: number; reward: number; steps: number; success?: boolean | null; terminated?: boolean; truncated?: boolean; outcome?: string; policy_error?: string | null; seed?: number }
export interface RunResult { episodes?: Episode[]; summary?: Record<string, unknown>; trajectory?: {step: number; values: number[]}[]; provenance?: Record<string, unknown>; model_identity?: Record<string, unknown>; evaluation_protocol?: Record<string, unknown>; validation_kind?: string }
export type CaptureMode = 'none' | 'preview' | 'video'
export interface MediaClip { episode: number; file: string; frames: number; fps: number; duration_seconds: number; width: number; height: number }
export interface RunMediaRecord { mode: CaptureMode; status: 'disabled'|'waiting'|'recording'|'complete'|'interrupted'|'error'; frame_count: number; latest_frame?: {file: string; episode: number; step: number; sequence: number} | null; clips: MediaClip[]; error?: string | null }
export interface Run { id: string; status: 'queued'|'running'|'succeeded'|'failed'|'cancelled'; benchmark_id: string; task_id: string; backend_id: string; policy_id: string; episodes: number; max_steps: number; seed: number; capture_mode?: CaptureMode; init_state_index?: number; purpose?: 'environment_smoke_test'|'model_evaluation'; model_id?: string; created_at: string; started_at?: string; finished_at?: string; completed_episodes?: number; progress?: number; error?: string | null; result?: RunResult | null; execution_binding?: {runtime_id: string; python: string; python_version: string; versions: Record<string, string>} }
export interface Overview { system: SystemInfo; benchmarks: Benchmark[]; runs: Run[]; summary?: Record<string, unknown> }
export interface LogLine { time: string; level: string; message: string }
export interface RuntimeConfig { python?: string; source_path?: string; [key: string]: unknown }
export interface Settings { runtimes: Record<string, RuntimeConfig> }
export interface CreateRun { benchmark_id: string; task_id: string; backend_id: string; policy_id: string; episodes: number; max_steps: number; seed: number; capture_mode: CaptureMode; init_state_index?: number }
export interface ModelValidation { valid?: boolean; golden?: {observation: number[]; action: number[]}[]; error?: string; [key: string]: unknown }
export interface Model { id: string; name: string; status: 'VALIDATING'|'READY'|'REJECTED'; algorithm: string; task_id?: string; weights_sha256?: string; manifest_sha256?: string; created_at: string; training?: Record<string, unknown>; validation?: ModelValidation | null; error?: string | null; model_kind: 'continuous_control_baseline'|'vision_language_action' }
export interface PretrainedModel { key: string; name: string; repository: string; access_note: string; status: 'NOT_INSTALLED'|'INSTALLED'|'VALIDATING'|'READY'|'REJECTED'; installed_bytes: number; total_bytes?: number; model_id?: string; error?: string }
export interface EvaluationProtocol { id: string; benchmark_id: string; task_id: string; backend_id: string; episodes: number; max_steps: number; seed: number; metric: string; success_definition: string; kind: string; io_profile_id: string }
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
    const detail = typeof value.detail === 'string' ? value.detail : Array.isArray(value.detail) ? value.detail.map((d: {msg?: string}) => d.msg).join('；') : ''
    throw new Error(detail || value.message || value.error || `请求失败（HTTP ${response.status}）`)
  }
  return data as T
}
