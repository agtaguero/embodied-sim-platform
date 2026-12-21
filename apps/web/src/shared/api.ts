import type { NativeEvaluationResult } from './native-results'
import type { ModelDescriptor, ModelDeployment, ModelExecutionProfile } from '../features/models/external-models'

export interface RuntimeInspection {
  state: 'unchecked' | 'checked' | 'error'
  checked_at: string | null
  stale: boolean
  refreshing: boolean
  error: string | null
  task_id?: string
  phase?: string
  deadline_at?: string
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
  hardware_scope?: 'controller'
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
export interface DispatchReceipt {
  work_id: string
  state: string
  reason: string | null
  queue_deadline_at: string
  task_ids: string[]
}
export interface Run {
  record_kind?: 'run'
  check_batch_id?: string
  batch_id?: string
  submission_origin?: string
  dispatch?: DispatchReceipt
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
  checkpoint_id?: string
  source_kind?: string
  native_attempt_path?: string
  phase?: string
  cleanup_pending?: boolean
  progress_error?: string
  current_episode?: { task_id: string; episode_index: number; step: number }
  native_episodes?: {
    episode_index: number
    task_id: string
    success: boolean
    video_url?: string | null
    video_urls?: Record<string, string>
  }[]
  created_at: string
  started_at?: string
  finished_at?: string
  completed_episodes?: number
  progress?: number
  error?: string | null
  result?: RunResult | (NativeEvaluationResult & RunResult) | null
  execution_binding?: { runtime_id: string; python: string; python_version: string; versions: Record<string, string> }
}
export interface Overview {
  system: SystemInfo
  benchmarks: Benchmark[]
  runs: Run[]
  summary?: { total_runs?: number; completed_runs?: number; active_runs?: number; available_benchmarks?: number }
}
export type CheckBatchRecord = Pick<
  Batch,
  'id' | 'benchmark_id' | 'suite' | 'status' | 'planned_tasks' | 'failed_tasks'
> & {
  record_kind: 'batch'
  created_at: string
  finished_tasks: number
  deleted_tasks: number
}
export interface RunPage<T = Run> {
  items: T[]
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
  status: 'NOT_INSTALLED' | 'INSTALLED' | 'STAGED' | 'VALIDATING' | 'READY' | 'REJECTED' | 'BLOCKED'
  installed_bytes: number
  total_bytes?: number
  model_id?: string | null
  error?: string | null
  installation_status?: 'NOT_INSTALLED' | 'INSTALLED' | 'STAGED' | 'INVALID'
  input_source?: 'cluster_artifact'
  input_revision?: string
  installation_error?: string | null
  validation_stage?: string | null
  validation_created_at?: string | null
  ready_model_id?: string
  validated_installation_matches?: boolean | null
  qualified_status?: string
}
async function pendingCommand(path: string, body: BodyInit | null | undefined, proposed: string, revision?: string) {
  // Keep only the opaque key and a request digest in this tab, including across a reload.
  let slot = ''
  let key = proposed
  try {
    const signature = JSON.stringify(revision === undefined ? [path, body || ''] : [path, body || '', revision])
    const bytes = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(signature))
    const fingerprint = Array.from(new Uint8Array(bytes), (byte) => byte.toString(16).padStart(2, '0')).join('')
    slot = 'sim-platform.pending.' + fingerprint
    key = window.sessionStorage.getItem(slot) || proposed
    window.sessionStorage.setItem(slot, key)
  } catch {
    // The component still owns its original submission key when browser storage is unavailable.
  }
  return {
    key,
    settled() {
      try {
        if (slot && window.sessionStorage.getItem(slot) === key) window.sessionStorage.removeItem(slot)
      } catch {
        // The server keeps its receipt even if browser storage is unavailable.
      }
    },
  }
}

export async function api<T>(path: string, options?: RequestInit & { persistSubmission?: boolean }): Promise<T> {
  const { persistSubmission, ...init } = options || {}
  const headers: Record<string, string> = { 'content-type': 'application/json' }
  if (init?.headers) new Headers(init.headers).forEach((value, key) => (headers[key] = value))
  const proposed =
    headers['idempotency-key'] || (persistSubmission && init.method === 'POST' ? crypto.randomUUID() : null)
  const pending =
    init?.method === 'POST' && proposed && (typeof init.body === 'string' || init.body == null)
      ? await pendingCommand(path, init.body, proposed, headers['x-capture-revision'])
      : undefined
  if (pending) headers['idempotency-key'] = pending.key
  const response = await fetchApi(`/api${path}`, { ...init, headers })
  try {
    const result = await readJsonResponse<T>(response)
    pending?.settled()
    return result
  } catch (error) {
    if (
      error instanceof Error &&
      'status' in error &&
      error.status === response.status &&
      response.headers?.get('Idempotency-Status') === 'terminal'
    )
      pending?.settled()
    throw error
  }
}

/** Dispatched on any 401 so the access gate can ask for the token again. */
export const AUTH_REQUIRED_EVENT = 'sim-platform:auth-required'

/** Shared transport for JSON, uploads and binary responses; callers retain the response body. */
export async function fetchApi(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(path, init)
  if (response.status === 401) window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT))
  return response
}

export async function readJsonResponse<T>(response: Response): Promise<T> {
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
      detail: value.detail,
    })
  }
  return data as T
}
