export type RecordKind = 'plan' | 'task_set'
export type Blocker = { code: string; detail: string }
export type Page<T> = { items: T[]; total: number }

export type Configuration = {
  id: string
  task_id: string
  groups: Record<string, string>
  robot_id: string | null
  max_steps: number | null
  episodes: number
  eval_seeds: (number | null)[]
  max_time_seconds?: number | null
  warmup_steps?: number | null
  controller?: string | null
  initial_state_indices?: number[]
  initial_states?: { path: string; sha256: string; count: number }
  [field: string]: unknown
}
export type ProtocolSummary = {
  id: string
  name: string
  sha256: string
  benchmark_id: string
  expected_cases: number
  blockers: Blocker[]
  scope_basis?: string
  version?: number
  executable?: boolean
  expected_base_tasks?: number
  expected_configurations?: number
}
export type Protocol = ProtocolSummary & {
  configurations: Configuration[]
  defaults?: Record<string, unknown>
  allowed_overrides?: string[]
  initialization?: { kind: string; state_indices?: number[]; [field: string]: unknown }
}
export type Selection = {
  protocol_id: string
  expected_sha256: string
  configuration_ids?: string[]
  overrides?: Record<string, unknown>
}
export type PlanSource = {
  kind: RecordKind
  id: string
  name?: string
  plan_sha256?: string
  protocol_id?: string
  protocol_sha256?: string
  planner_sha256?: string
  relationship?: 'derived'
  plan_changed?: boolean
  planner_changed?: boolean
}
export type PlanSummary = {
  blockers: Blocker[]
  sha256?: string
  protocol: { id: string; sha256: string; benchmark_id?: string; version?: number; scope_basis?: string }
  classification: string
  protocol_expected_cases: number
  reference_selected_cases: number
  requested_cases: number
  blocked_cases: number
  selected_configurations: number
  requested_base_tasks: number
  case_set_sha256: string
  deviations: { configuration_id: string; field: string; reference: unknown; requested: unknown }[]
  incomplete_aggregation_groups: { task_id: string; missing_configuration_ids: string[] }[]
  configurations?: Configuration[]
  effective_case_denominator?: number
  execution_available?: boolean
  request?: {
    configuration_ids: string[]
    overrides: Record<string, unknown>
    dependency_blockers?: Record<string, string[]>
  }
}
export type SavedPlan = {
  deleted?: boolean
  deleted_at?: string | null
  binding?: {
    catalog_status: string
    planner_status: string
    snapshot_preserved?: boolean
    execution_available?: boolean
  }
  id: string
  name: string
  created_at: string
  archived: boolean
  selection: Selection
  plan: PlanSummary
  kind?: RecordKind
  source_plan_id?: string | null
  source_task_set_id?: string | null
  source?: PlanSource | null
}
export type PlanCase = {
  case_id: string
  task_id: string
  configuration_id: string
  episode_index: number
  eval_seed: number | null
  scenario: Record<string, unknown>
  blockers: Blocker[]
  groups?: Record<string, string>
  status?: string
}

export const recordEndpoint = (kind: RecordKind) => (kind === 'plan' ? '/protocol-plans' : '/protocol-task-sets')
export const displayValue = (value: unknown): string =>
  value == null
    ? '由协议原生规则确定'
    : Array.isArray(value)
      ? value.map((item) => (item == null ? '待绑定' : String(item))).join(', ')
      : typeof value === 'object'
        ? JSON.stringify(value)
        : String(value)
// Coverage is independent of the protocol's scientific/experimental nature and
// parameter deviations. In particular an adapter can cover the entire catalog.
export const coverageLabel = (plan: PlanSummary) =>
  plan.reference_selected_cases === plan.protocol_expected_cases ? '完整协议目录' : '协议子集'

export const parameterFields = [
  ['episodes', '每配置回合数'],
  ['max_steps', '评分步数上限'],
  ['max_time_seconds', '执行时间上限（秒）'],
  ['warmup_steps', '初始化等待步数'],
  ['eval_seeds', '评测种子'],
  ['initial_state_indices', '保存初态索引'],
  ['use_mp', '并行环境（true/false）'],
  ['num_procs', '最大并行环境数'],
  ['robot_id', '机器人本体'],
  ['controller', '控制方式'],
] as const

export function buildSelection(
  protocol: Protocol,
  coverage: 'complete' | 'subset',
  selected: string[],
  adjust: boolean,
  values: Record<string, string>,
): Selection {
  if (coverage === 'subset' && !selected.length) throw new Error('请至少选择一个配置。')
  const overrides: Record<string, unknown> = {}
  if (adjust)
    for (const [field, raw] of Object.entries(values)) {
      const value = raw.trim()
      if (!value) continue
      if (protocol.allowed_overrides && !protocol.allowed_overrides.includes(field))
        throw new Error('该协议不允许调整此参数：' + field)
      if (field === 'use_mp') {
        if (!['true', 'false'].includes(value)) throw new Error('并行环境请填写true或false。')
        overrides[field] = value === 'true'
        continue
      }
      if (field === 'robot_id' || field === 'controller') {
        overrides[field] = value
        continue
      }
      if (field === 'eval_seeds' || field === 'initial_state_indices') {
        const parts = value.split(',').map((item) => item.trim())
        if (parts.some((item) => !/^\d+$/.test(item))) throw new Error('种子与初态索引请填写以逗号分隔的非负整数。')
        const numbers = parts.map(Number)
        if (numbers.some((item) => !Number.isSafeInteger(item)) || new Set(numbers).size !== numbers.length)
          throw new Error('种子与初态索引必须是互不重复的有效整数。')
        overrides[field] = numbers
      } else {
        if (!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value)))
          throw new Error('数值参数必须为有效非负整数。')
        overrides[field] = Number(value)
      }
    }
  return {
    protocol_id: protocol.id,
    expected_sha256: protocol.sha256,
    ...(coverage === 'subset' ? { configuration_ids: [...selected] } : {}),
    ...(Object.keys(overrides).length ? { overrides } : {}),
  }
}

export function configurationGroups(configurations: Configuration[]): [string, string[]][] {
  const groups = new Map<string, Set<string>>()
  for (const configuration of configurations)
    for (const [key, value] of Object.entries(configuration.groups)) {
      if (!groups.has(key)) groups.set(key, new Set())
      groups.get(key)!.add(value)
    }
  return [...groups].map(([key, values]) => [key, [...values].sort()])
}

export function filterConfigurations(
  configurations: Configuration[],
  query: string,
  groups: Record<string, string>,
): Configuration[] {
  const term = query.trim().toLowerCase()
  return configurations.filter(
    (item) =>
      `${item.id} ${item.task_id} ${Object.values(item.groups).join(' ')}`.toLowerCase().includes(term) &&
      Object.entries(groups).every(([key, value]) => !value || item.groups[key] === value),
  )
}
