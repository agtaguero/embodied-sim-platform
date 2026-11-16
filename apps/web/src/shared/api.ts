import type { ModelDescriptor, ModelDeployment, ModelExecutionProfile } from '../features/models/external-models'

export interface RuntimeInspection {
  state: 'unchecked' | 'checked' | 'error'
  checked_at: string | null
  stale: boolean
  refreshing: boolean
  error: string | null
}
export interface Backend {
  id: string
  name: string
  runtime_id?: string
  available: boolean
  reason?: string
  capabilities?: { cuda_available?: boolean; render_device_available?: boolean; gpu_physics_available?: boolean }
}
export interface BenchmarkTask {
  id: string
  name: string
  suite?: string
  available?: boolean
  reason?: string
  max_episode_steps?: number
  supported_robots?: (string | string[])[]
  default_robot?: string | string[]
  supported_control_modes?: string[]
  supported_observation_modes?: string[]
  default_observation_mode?: string
  reference_initial_state_count?: number
  protocol_presets?: { id: string; name: string; suite: string; max_episode_steps: number }[]
  task_config_availability?: {
    clean: { available: boolean; reason?: string }
    randomized: { available: boolean; reason?: string }
  }
}
export interface Benchmark {
  id: string
  name: string
  description: string
  version?: string
  category?: string
  tasks: BenchmarkTask[]
  backends: Backend[]
  policies: { id: string; name: string }[]
  tags: string[]
  runtime_inspection?: RuntimeInspection
}
export interface SystemInfo {
  cpu_count?: number
  memory_total_gb?: number
  memory_available_gb?: number
  gpu_available?: boolean
  gpus?: { name: string; memory_total_mb?: number }[]
  gpu_error?: string
  python_version?: string
  platform?: string
  runtimes?: { id: string; python?: string; source_path?: string; available?: boolean }[]
  runtime_inspection?: RuntimeInspection
}
export interface Episode {
  episode: number
  reward: number
  steps: number
  success?: boolean | null
  terminated?: boolean
  truncated?: boolean
  outcome?: string
  policy_error?: string | null
  seed?: number
}
export interface RunResult {
  cursor?: number
  new_cases?: number
  replayed_actions?: number
  execution_status?: string
  episodes?: Episode[]
  summary?: Record<string, unknown>
  trajectory?: { step: number; values: number[] }[]
  trajectory_error?: string
  provenance?: Record<string, unknown>
  model_identity?: Record<string, unknown>
  evaluation_protocol?: Record<string, unknown>
  validation_kind?: string
  state?: { next_slot?: number; [key: string]: unknown }
  requested_slots?: number
  official_denominator?: number
}
export type CaptureMode = 'none' | 'preview' | 'video'
export interface MediaClip {
  episode: number
  file: string
  frames: number
  fps: number
  duration_seconds: number
  width: number
  height: number
}
export interface RunMediaRecord {
  mode: CaptureMode
  status: 'disabled' | 'waiting' | 'recording' | 'complete' | 'interrupted' | 'error'
  frame_count: number
  latest_frame?: { file: string; episode: number; step: number; sequence: number } | null
  clips: MediaClip[]
  error?: string | null
}
export type EvaluationMediaAvailability = 'available' | 'pending' | 'not_recorded' | 'disabled' | 'error'
export interface EvaluationMediaCase {
  id: string
  label: string
  task_id: string
  attempt: number | null
  slot_index: number | null
  status: string
  success: boolean | null
  steps: number | null
  detail_url: string | null
}
export interface EvaluationMediaPage {
  run_id: string
  benchmark_id: string
  availability: EvaluationMediaAvailability
  reason: string | null
  detail_url: string | null
  items: EvaluationMediaCase[]
  total: number
  offset: number
  limit: number
}
export interface EvaluationMediaVideo {
  name: string
  url: string
  frames: number
  fps: number
  duration_seconds: number
  width: number
  height: number
  status: 'complete' | 'interrupted'
}
export interface EvaluationMediaDetail extends EvaluationMediaCase {
  images: { name: string; url: string }[]
  videos: EvaluationMediaVideo[]
  metadata: Record<string, unknown>
  availability: EvaluationMediaAvailability
  reason: string | null
}
export interface Run {
  id: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  benchmark_id: string
  task_id: string
  backend_id: string
  policy_id: string
  episodes: number
  max_steps: number
  seed: number
  capture_mode?: CaptureMode
  init_state_index?: number
  purpose?: 'environment_smoke_test' | 'model_evaluation'
  model_id?: string
  source_kind?: string
  robotwin_execution_id?: string
  robotwin_stream_id?: string
  robocasa_execution_id?: string
  robocasa_stream_id?: string
  created_at: string
  started_at?: string
  finished_at?: string
  completed_episodes?: number
  progress?: number
  error?: string | null
  result?: RunResult | null
  execution_binding?: { runtime_id: string; python: string; python_version: string; versions: Record<string, string> }
}
export interface Overview {
  system: SystemInfo
  benchmarks: Benchmark[]
  runs: Run[]
  summary?: { total_runs?: number; completed_runs?: number; active_runs?: number; available_benchmarks?: number }
}
export interface RunPage {
  items: Run[]
  total: number
  page: number
  page_size: number
  total_pages: number
}
export interface LogLine {
  time: string
  level: string
  message: string
}
export interface RuntimeConfig {
  python?: string
  source_path?: string
  [key: string]: unknown
}
export interface Settings {
  runtimes: Record<string, RuntimeConfig>
}
export interface NativeOptions {
  init_state_index?: number
  robot_id?: string
  control_mode?: string
  observation_mode?: string
  simulation_backend?: 'physx_cpu' | 'physx_cuda'
  robotwin_task_config?: 'clean' | 'randomized'
  dataset_split?: 'pretrain' | 'target'
  simpler_preset?: string
}
export interface CreateRun extends NativeOptions {
  benchmark_id: string
  task_id: string
  backend_id: string
  policy_id: string
  episodes: number
  max_steps: number
  seed: number
  capture_mode: CaptureMode
}
export interface CreateBatch extends NativeOptions {
  benchmark_id: string
  suite?: string
  task_ids?: string[]
  episodes: number
  max_steps?: number
  seed: number
  policy_id: string
  capture_mode: CaptureMode
}
export interface Batch {
  id: string
  benchmark_id: string
  suite?: string | null
  run_ids: string[]
  planned_tasks: number
  status: Run['status']
  completed_tasks: number
  failed_tasks: number
  cancelled_tasks: number
  deleted_tasks?: number
  finished_tasks?: number
  queued_tasks?: number
  running_tasks?: number
  coverage: number
  environment_success_rate?: number | null
  runs?: Run[]
}
export interface ModelValidation {
  valid?: boolean
  golden?: { observation: number[]; action: number[] }[]
  error?: string
  [key: string]: unknown
}
export interface Model extends ModelExecutionProfile {
  id: string
  name: string
  status: 'VALIDATING' | 'READY' | 'REJECTED' | 'UNVERIFIED'
  algorithm: string
  task_id?: string
  weights_sha256?: string
  manifest_sha256?: string
  created_at: string
  validation_stage?: string
  training?: Record<string, unknown>
  validation?: ModelValidation | null
  error?: string | null
  model_kind: 'vision_language_action' | 'external_policy_v2'
  family_name?: string
  version?: number
  readiness_scope?: string
  descriptor?: ModelDescriptor
  deployment?: ModelDeployment | null
  content_sha256?: string
}
export interface PretrainedModel {
  key: string
  name: string
  repository: string
  access_note: string
  status: 'NOT_INSTALLED' | 'INSTALLED' | 'VALIDATING' | 'READY' | 'REJECTED'
  installed_bytes: number
  total_bytes?: number
  model_id?: string | null
  error?: string | null
  installation_status?: 'NOT_INSTALLED' | 'INSTALLED' | 'INVALID'
  installation_error?: string | null
  validation_stage?: string | null
  validation_created_at?: string | null
  validated_installation_matches?: boolean | null
}
export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...init,
    headers: { 'Content-Type': 'application/json', ...init?.headers },
  })
  return readJsonResponse<T>(response)
}

/** Dispatched on any 401 so the access gate can ask for the token again. */
export const AUTH_REQUIRED_EVENT = 'sim-platform:auth-required'

export async function readJsonResponse<T>(response: Response): Promise<T> {
  if (response.status === 401) window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT))
  let data: unknown
  try {
    data = await response.json()
  } catch {
    throw new Error(`服务响应无法解析（HTTP ${response.status}）`)
  }
  if (!response.ok) {
    const value = data as { detail?: unknown; message?: string; error?: string }
    const detail =
      typeof value.detail === 'string'
        ? value.detail
        : Array.isArray(value.detail)
          ? value.detail.map((d: { msg?: string }) => d.msg).join('；')
          : value.detail &&
              typeof value.detail === 'object' &&
              'message' in value.detail &&
              typeof value.detail.message === 'string'
            ? value.detail.message
            : ''
    throw Object.assign(new Error(detail || value.message || value.error || `请求失败（HTTP ${response.status}）`), {
      status: response.status,
    })
  }
  return data as T
}
