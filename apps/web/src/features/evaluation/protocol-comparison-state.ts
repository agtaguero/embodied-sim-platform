export const comparisonSources = {
  libero_native: { label: 'LIBERO 原生评测', view: 'libero' },
  robodojo_native: { label: 'RoboDojo 原生评测', view: 'robodojo' },
  maniskill_native: { label: 'ManiSkill 原生评测', view: 'maniskill' },
  simpler_native: { label: 'SimplerEnv 原生评测', view: 'simpler' },
  robotwin_serial_native: { label: 'RoboTwin 原生串行评测', view: 'robotwin' },
  robocasa_serial_native: { label: 'RoboCasa 原生序列评测', view: 'robocasa' },
} as const
export type ComparisonSource = keyof typeof comparisonSources
const historicalSources = ['protocol_cases']
export const isCurrentComparisonSource = (source: string): source is ComparisonSource =>
  Object.hasOwn(comparisonSources, source)
export const comparisonSourceForView = (view: string) =>
  Object.entries(comparisonSources).find(([, value]) => value.view === view)?.[0]

export function checkpointLabel(item: { checkpoint_versions?: string[]; checkpoint_id?: string }) {
  const versions = (item.checkpoint_versions || []).map((value) =>
    /^[0-9a-f]{40,64}$/.test(value) ? value.slice(0, 12) : value,
  )
  const visible = versions.slice(0, 2)
  if (versions.length > visible.length) visible.push(`共 ${versions.length} 个版本`)
  return [item.checkpoint_id, ...visible].filter(Boolean).join(' · ')
}

const conditionLabels: Record<string, string> = {
  protocol: '评测协议',
  source_kind: '执行来源',
  denominators: '评测任务或回合数',
  cases: '逐回合执行条件',
  retry_rule: '重试规则',
  metric: '成功指标',
  metric_scope: '评分范围',
  reference_seed: '参考种子',
  native_inputs_sha256: '原生运行环境或输入',
  'native.implementation': '共享执行代码',
  'native.environment': '仿真环境',
  'native.driver': '设备驱动',
  'native.inputs': '任务定义或初态文件',
  'native.native': '原生环境或资产',
  'native.assets_sha256': '仿真资产',
  'native.runtimes': '运行环境',
  'native.layouts': '场景布局',
  'cases.case.scenario': '初始场景',
  'cases.configuration.robot_id': '机器人',
  'cases.configuration.controller': '控制器',
  'cases.configuration.max_steps': '回合步数上限',
  'cases.configuration.control_frequency_hz': '控制频率',
  'cases.actual.initial_state_sha256': '实际初态',
  'cases.actual.layout_sha256': '实际布局',
  'cases.actual.native_episode_seed': '原生回合种子',
  'cases.actual.native_episode_id': '原生回合编号',
}
export const conditionLabel = (field: string) => conditionLabels[field] || field

export function comparisonLocation(params: URLSearchParams, planId: string) {
  const requestedSource = params.get('source') || 'libero_native'
  const source = requestedSource
  const historical = historicalSources.includes(source)
  const executionIds = (params.get('executions') || '').split(',').filter(Boolean)
  const reportId = params.get('report') || ''
  const offset = Number(params.get('offset') || 0)
  const error =
    !isCurrentComparisonSource(source) && !historical
      ? '链接中的执行来源无效。'
      : executionIds.length > 4 ||
          new Set(executionIds).size !== executionIds.length ||
          executionIds.some((id) => !/^[A-Za-z][A-Za-z0-9_.-]{0,127}$/.test(id))
        ? '链接须包含最多 4 个不同的有效执行 ID。'
        : reportId && !/^pcr-[0-9a-f]{64}$/.test(reportId)
          ? '链接中的比较快照 ID 无效。'
          : ''
  return {
    source,
    historical,
    executionIds,
    reportId,
    error,
    scope: params.get('scope') === 'all' || !planId ? ('all' as const) : ('current' as const),
    offset: Number.isSafeInteger(offset) && offset >= 0 ? offset : 0,
    area: params.get('area') === 'cases' ? ('cases' as const) : ('summary' as const),
    evidenceId: params.get('evidence') || '',
  }
}

export function comparisonTaskHref(item: { id: string; plan_id: string; source_kind?: unknown }) {
  const source = String(item.source_kind)
  if (!isCurrentComparisonSource(source)) return `#/evaluation/protocols?${new URLSearchParams({ plan: item.plan_id })}`
  return `#/evaluation/${comparisonSources[source].view}?${new URLSearchParams({ plan: item.plan_id, execution: item.id })}`
}

export const comparisonStatuses: Record<string, string> = {
  READY: '尚未发起',
  BLOCKED: '阻塞',
  INCOMPLETE: '结果未齐',
  COMPLETE: '全部完成',
  STOPPED: '已停止',
  queued: '排队中',
  running: '执行中',
  RUNNING: '执行中',
  succeeded: '执行完成',
  failed: '执行异常',
  cancelled: '已取消',
  counted: '已计分',
  rejected: '候选已拒绝',
  interrupted: '已中断',
  completed: '正常结束',
}

export const comparisonOutcomes: Record<string, string> = {
  success: '任务成功',
  failure: '任务失败',
  completed: '正常结束',
  rollout_success: '任务成功',
  rollout_failure: '任务失败',
  rollout_error: '动作执行异常',
  expert_failed: '专家检查失败',
  expert_error: '专家检查异常',
  reset_error: '初始化异常',
  zero_actions: '未返回动作',
  zero_action_limit: '连续无动作达到上限',
  expert_unstable: '专家检查不稳定',
  expert_invalid: '专家结果无效',
  setup_unstable: '环境配置不稳定',
  setup_error: '环境配置异常',
  zero_action_error: '未返回动作',
  prepare_error: '策略准备异常',
  instruction_error: '指令生成异常',
  worker_error: '执行进程异常',
  task_result: '任务计分结果',
  task_failure: '任务失败',
  error: '执行异常',
  budget_exhausted: '执行预算耗尽',
  seed_exhausted: '候选种子已耗尽',
  timeout: '执行超时',
  cancelled: '已取消',
  interrupted: '已中断',
}

export type CandidateAttempt = {
  ordinal: number
  candidate_id?: unknown
  candidate_seed?: unknown
  stream_id?: unknown
  attempt?: unknown
  metadata?: unknown
  events?: unknown
  outcome?: unknown
  [key: string]: unknown
}

export function attemptReasons(attempt: CandidateAttempt): string[] {
  const reasons: string[] = []
  const add = (value: unknown) => {
    if (typeof value === 'string' && value && !reasons.includes(value)) reasons.push(value)
  }
  if (attempt.metadata && typeof attempt.metadata === 'object') add((attempt.metadata as { reason?: unknown }).reason)
  if (Array.isArray(attempt.events))
    for (const event of attempt.events) {
      if (!event || typeof event !== 'object') continue
      add(event.reason)
      if (event.metadata && typeof event.metadata === 'object') add(event.metadata.reason)
    }
  return reasons
}
