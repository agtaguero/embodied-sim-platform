type RoboDojoResult = {
  status: string
  evaluated_cases: number
  successes: number
  task_failures: number
  video_decode_validated: boolean
  execution_errors: { count: number; examples: string[] }
  cases: {
    case_id: string
    episode_index: number
    layout_id: number
    success: boolean
    score: number
    videos: Record<string, { size_bytes: number }>
    missing_cameras: string[]
  }[]
}

type ManiSkillResult = {
  status: string
  completed_cases: number
  execution_errors: number
  metrics: Record<string, number>
  video_decode_verified: boolean
  stop_reason: string | null
  cases: {
    case_id: string
    episode_index: number
    native_episode_seed: number
    success_once: boolean
    success_at_end: boolean
    steps: number
    return: number
    video: { size_bytes: number }
  }[]
}
type SimplerResult = {
  benchmark_id: 'simpler'
  status: string
  completed_cases: number
  execution_errors: number
  metrics: Record<string, number>
  video_decode_verified: boolean
  stop_reason: string | null
  cases: {
    case_id: string
    episode_index: number
    native_episode_id?: number
    object_xy?: number[]
    camera?: string
    success: boolean
    video: { size_bytes: number }
  }[]
}
type RoboTwinResult = {
  benchmark_id: 'robotwin'
  status: string
  completed_cases: number
  execution_errors: number
  excluded_rollouts: number
  metrics: Record<string, number>
  video_decode_verified: boolean
  stop_reason: string | null
  cases: {
    case_id: string
    episode_index: number
    seed: number
    success: boolean
    native_action_counter: number
    native_step_limit: number
    instruction: string
    video: { size_bytes: number }
  }[]
}
type RoboCasaResult = {
  benchmark_id: 'robocasa'
  task_success?: Record<string, number>
  status: string
  completed_cases: number
  execution_errors: number
  metrics: Record<string, number>
  video_decode_verified: boolean
  stop_reason: string | null
  cases: {
    case_id: string
    task_id: string
    split: string
    episode_index: number
    success: boolean
    video: { size_bytes: number }
  }[]
}
type LiberoResult = {
  benchmark_id: 'libero'
  status: string
  completed_cases: number
  execution_errors: number
  metrics: Record<string, number>
  video_decode_verified: boolean
  metric_scope?: string
  suites: { suite: string; task_ids: string[]; success_rates: number[] }[]
  cases: {
    case_id: string
    task_id: string
    suite: string
    episode_index: number
    success: boolean
    steps: number
    first_success_step: number | null
    initial_state_sha256: string
    video: { size_bytes: number } | null
    media: { status: string; error?: string; partial?: boolean } | null
  }[]
}
export type NativeEvaluationResult =
  LiberoResult | RoboDojoResult | ManiSkillResult | SimplerResult | RoboTwinResult | RoboCasaResult
