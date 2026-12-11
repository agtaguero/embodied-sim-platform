import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { api } from '../../shared/api'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import { dataReturnParams, dataReturnTarget, useDataDraft } from '../data/data-workspace-state'
import './GenerationBatchWorkbench.css'
import ListPagination from '../../shared/Pagination'
import { shown } from '../../shared/display'

type Kind = 'generation' | 'model'
type Input = { kind: string; id: string; version_id?: string; sha256?: string }
type PlanOption = {
  kind: Kind
  plan_id: string
  expected_sha256: string
  name: string
  route: string
  task_id: string | null
  inputs: Input[]
  archived: boolean
  target_unit: string
  target_episodes: number
  initial_output_bytes: number
  initial_wall_seconds: number
  available: boolean
  reasons: string[]
  claimed_by: string | null
}
type Page<T> = { items: T[]; total: number; page: number; pages: number; page_size: number }
type Budgets = {
  max_inflight: number | null
  max_elapsed_seconds: number
  max_dispatches: number
  max_reserved_output_bytes: number
  initial_output_bytes?: number
}
type Preview = { status: string; reasons: string[]; members: PlanOption[]; budgets: Budgets; budget_notes: string[] }
type Output = { dataset_id?: string; asset_id?: string; asset_version_id?: string; sha256: string | null }
type Member = PlanOption & {
  status: string
  current_job_id?: string
  settled: boolean
  attempted_candidates: number
  accepted_episodes: number
  published_episodes: number
  shortfall: number
  reason?: string
  outcomes: Record<string, number>
  outputs: Output[]
  child_jobs: {
    id: string
    status: string
    retry_of?: string
    accepted_episodes?: number
    attempted_candidates?: number
  }[]
  attempts: {
    id: string
    run_id: string
    ordinal: number
    status: string
    outcome?: string
    asset_version_id?: string
    error?: string
  }[]
}
type Batch = {
  id: string
  name: string
  plan_sha256: string
  status: string
  archived: boolean
  created_at: string
  epoch: number
  reason?: string
  elapsed_seconds: number
  budgets: Budgets
  usage: { dispatches: number; reserved_output_bytes: number }
  members: Member[]
  totals: {
    by_unit: { unit: string; target: number; produced: number; shortfall: number }[]
    attempted_candidates: number
    outcomes: Record<string, number>
    unique_source_families: number
  }
  retired?: boolean
  available_actions: string[]
  capacity?: {
    status: string
    cpu_slots: number | null
    active_count: number
    waiting_count: number
    local_only: boolean
    multi_node: boolean
    gpu_parallelism: boolean
  }
}
type Action = 'start' | 'cancel' | 'resume' | 'archive'
const prefix = '/generation-batches'
const statuses = ['READY', 'RUNNING', 'CANCELLING', 'CANCELLED', 'COMPLETE', 'PARTIAL', 'BLOCKED', 'BUDGET_EXHAUSTED']
const labels: Record<string, string> = {
  READY: '已冻结，待启动',
  RUNNING: '执行中',
  CANCELLING: '取消收尾中',
  CANCELLED: '已取消',
  COMPLETE: '目标已完成',
  PARTIAL: '部分完成',
  BLOCKED: '需处理',
  BUDGET_EXHAUSTED: '预算耗尽',
  PENDING: '待派发',
  WAITING: '等待中',
  queued: '排队中',
  running: '执行中',
  succeeded: '已完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
  SUCCESS: '任务成功',
  TASK_FAILURE: '正常任务失败',
  EXECUTION_ERROR: '执行异常',
  NOT_EVALUATED: '未判定／预算停止',
  PUBLISHED: '已发布',
  DIAGNOSTIC: '仅诊断',
}
const actionLabels: Record<Action, string> = {
  start: '启动批次',
  cancel: '取消批次',
  resume: '恢复剩余预算',
  archive: '归档批次',
}
const units: Record<string, string> = {
  successful_demonstrations: '成功示范',
  complete_rollouts: '完整模型回合（含正常失败）',
  replayed_episodes: '回放轨迹（不增加原始示范）',
}
const routes: Record<string, string> = {
  expert: '专家生成',
  expert_generate: '专家生成',
  SCRIPT_PLANNER: '专家脚本／规划',
  POLICY_ROLLOUT: '专家策略',
  fixed_instance_expert: '固定实例专家',
  augmentation: '示范扩增',
  DEMO_AUGMENT: '示范扩增',
  replay: '示范回放',
  SOURCE_REPLAY: '示范回放',
  model: '真实模型采集',
  model_collection: '真实模型采集',
  MODEL_ROLLOUT: '真实模型采集',
}
const keyOf = (item: { kind: Kind; plan_id: string }) => `${item.kind}:${item.plan_id}`
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const mib = (bytes: number) => `${(bytes / 1024 ** 2).toFixed(2)} MiB`
const unitLabel = (unit: string) => units[unit] || unit
const statusLabel = (status: string) => labels[status] || status
const date = (value: string) => new Date(value).toLocaleString('zh-CN')

function ErrorNotice({ label, error, retry }: { label: string; error: string; retry: () => void }) {
  return (
    <p role="alert" className="generation-error">
      {label}：{error}。
      <button type="button" className="text-button" onClick={retry}>
        重试{label}
      </button>
    </p>
  )
}

function Pagination({
  data,
  label,
  busy,
  onPage,
}: {
  data: Page<unknown>
  label: string
  busy: boolean
  onPage: (page: number) => void
}) {
  return (
    <nav className="gb-pagination" aria-label={`${label}分页`}>
      <span aria-live="polite">
        共 {data.total} 项，第 {data.page} / {data.pages} 页
      </span>
      <div className="generation-actions">
        <button
          type="button"
          className="text-button"
          disabled={busy || data.page <= 1}
          onClick={() => onPage(data.page - 1)}
        >
          上一页{label}
        </button>
        <button
          type="button"
          className="text-button"
          disabled={busy || data.page >= data.pages}
          onClick={() => onPage(data.page + 1)}
        >
          下一页{label}
        </button>
      </div>
    </nav>
  )
}

function PlanIdentity({ item, onBatch }: { item: PlanOption; onBatch: (id: string) => void }) {
  return (
    <div className="gb-plan-identity">
      <div className="gb-tags">
        <span>{routes[item.route] || item.route || '路线不可读取'}</span>
        <span>{item.kind === 'model' ? '模型计划' : '生成计划'}</span>
        <span>{typeof item.archived === 'boolean' ? (item.archived ? '已归档' : '未归档') : '归档状态不可读取'}</span>
      </div>
      <strong>{item.name || item.plan_id}</strong>
      <p>任务：{item.task_id || '未提供任务 ID'}</p>
      <p>
        计划 <code>{item.plan_id}</code>
        <br />
        SHA-256 <code>{item.expected_sha256 || '不可读取'}</code>
      </p>
      <p>
        目标 {item.target_episodes ?? '不可读取'} / {unitLabel(item.target_unit) || '计量单位不可读取'}
        <br />
        首次输出预留 {typeof item.initial_output_bytes === 'number' ? mib(item.initial_output_bytes) : '不可读取'}，
        子计划时间上限 {typeof item.initial_wall_seconds === 'number' ? `${item.initial_wall_seconds} 秒` : '不可读取'}
      </p>
      <details>
        <summary>固定输入（{item.inputs?.length || 0}）</summary>
        {item.inputs?.length ? (
          <ul>
            {item.inputs.map((input, index) => (
              <li key={`${input.kind}:${input.id}:${index}`}>
                {input.kind === 'instance'
                  ? '实例'
                  : input.kind === 'model'
                    ? '模型'
                    : input.kind === 'dataset'
                      ? '数据集'
                      : input.kind}{' '}
                <code>{input.id}</code>
                {input.version_id && (
                  <>
                    <br />
                    版本 <code>{input.version_id}</code>
                  </>
                )}
                {input.sha256 && (
                  <>
                    <br />
                    摘要 <code>{input.sha256}</code>
                  </>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <p>该计划未列出独立输入引用；执行身份由冻结计划摘要绑定。</p>
        )}
      </details>
      {item.claimed_by && (
        <p>
          所属批次：
          <button type="button" className="text-button" onClick={() => onBatch(item.claimed_by!)}>
            {item.claimed_by}
          </button>
        </p>
      )}
      {!!item.reasons?.length && (
        <ul className="gb-reasons">
          {item.reasons.map((reason, index) => (
            <li key={index}>{reason}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

export default function GenerationBatchWorkbench({
  showNotice,
  refreshToken = 0,
}: {
  refreshToken?: number
  showNotice: (message: string, error?: boolean) => void
  onOpenDataset: (id: string) => void
}) {
  const route = useWorkspaceRoute()
  const returnTarget = dataReturnTarget(route.params)
  const routeBatchId = route.params.get('batch_id') || ''
  const creating =
    (route.view === 'create' && route.params.get('method') === 'batch') || route.params.get('action') === 'new'
  const [options, setOptions] = useState<Page<PlanOption> | null>(null),
    [optionsLoading, setOptionsLoading] = useState(true),
    [optionsError, setOptionsError] = useState('')
  const [optionPage, setOptionPage] = useState(1),
    [optionKind, setOptionKind] = useState(''),
    [optionQuery, setOptionQuery] = useState(''),
    [optionSearch, setOptionSearch] = useState(''),
    [optionRevision, setOptionRevision] = useState(0)
  const [members, setMembers] = useDataDraft<PlanOption[]>('batch:members', []),
    [name, setName] = useDataDraft('batch:name', '本地数据生产批次')
  const [inflight, setInflight] = useDataDraft<number | null>('batch:inflight', null),
    [seconds, setSeconds] = useDataDraft('batch:seconds', 3600),
    [dispatches, setDispatches] = useDataDraft('batch:dispatches', 1),
    [outputMiB, setOutputMiB] = useDataDraft('batch:outputMiB', 1)
  const [budgetEdits, setBudgetEdits] = useDataDraft('batch:budget-edits', { dispatches: false, output: false })
  const editedBudgets = useRef(budgetEdits)
  const [preview, setPreview] = useState<{ body: string; value: Preview } | null>(null),
    [draftError, setDraftError] = useState(''),
    [draftBusy, setDraftBusy] = useState('')
  const [history, setHistory] = useState<Page<Batch> | null>(null),
    [historyLoading, setHistoryLoading] = useState(true),
    [historyError, setHistoryError] = useState('')
  const [historyPage, setHistoryPage] = useState(1),
    [historyQuery, setHistoryQuery] = useState(''),
    [historySearch, setHistorySearch] = useState(''),
    [historyStatus, setHistoryStatus] = useState(''),
    [historyArchived, setHistoryArchived] = useState(''),
    [historyRevision, setHistoryRevision] = useState(0)
  const [selectedId, setSelectedId] = useState(''),
    [detail, setDetail] = useState<Batch | null>(null),
    [detailLoading, setDetailLoading] = useState(false),
    [detailError, setDetailError] = useState(''),
    [actionError, setActionError] = useState(''),
    [actionBusy, setActionBusy] = useState(''),
    [detailRevision, setDetailRevision] = useState(0)
  const [createStep, setCreateStep] = useState(1),
    [detailTab, setDetailTab] = useState('overview'),
    [memberIndex, setMemberIndex] = useState(0),
    [recordPage, setRecordPage] = useState(1)
  // One stable object: unmount cleanup invalidates every in-flight sequence.
  const mounted = useRef(true),
    sequences = useRef({ selection: 0, draft: 0, action: 0 })
  const detailAbort = useRef<AbortController | null>(null),
    draftAbort = useRef<AbortController | null>(null),
    keys = useRef(new Map<string, string>())
  const memberReturnParams = () =>
    dataReturnParams({
      ...route,
      params: new URLSearchParams({
        ...Object.fromEntries(route.params),
        detail_tab: 'members',
        member: String(memberIndex),
        record_page: String(recordPage),
      }),
    })
  const body = JSON.stringify({
    name,
    members: members.map(({ kind, plan_id, expected_sha256 }) => ({ kind, plan_id, expected_sha256 })),
    max_inflight: inflight,
    max_elapsed_seconds: seconds,
    max_dispatches: dispatches,
    max_reserved_output_bytes: Math.round(outputMiB * 1024 ** 2),
  })
  const currentPreview = preview?.body === body ? preview.value : null
  const valid =
    name.trim().length > 0 &&
    name.length <= 160 &&
    members.length > 0 &&
    members.length <= 32 &&
    (inflight === null || (Number.isInteger(inflight) && inflight >= 1 && inflight <= 32)) &&
    Number.isInteger(seconds) &&
    seconds >= 1 &&
    seconds <= 604800 &&
    Number.isInteger(dispatches) &&
    dispatches >= 1 &&
    dispatches <= 1024 &&
    Number.isFinite(outputMiB) &&
    outputMiB * 1024 ** 2 >= 1024 &&
    outputMiB <= 1024 ** 2
  const requestBody = useRef(body)
  requestBody.current = body
  useEffect(() => {
    mounted.current = true
    const counters = sequences.current
    return () => {
      mounted.current = false
      counters.selection++
      counters.draft++
      counters.action++
      detailAbort.current?.abort()
      draftAbort.current?.abort()
    }
  }, [])
  const refreshLists = () => {
    setOptionRevision((value) => value + 1)
    setHistoryRevision((value) => value + 1)
  }
  const selectBatch = (id: string, known?: Batch, updateRoute = true) => {
    sequences.current.selection++
    detailAbort.current?.abort()
    if (updateRoute)
      navigateWorkspace('data', 'batches', {
        ...Object.fromEntries(route.params),
        batch_id: id || undefined,
        action: undefined,
      })
    setMemberIndex(updateRoute ? 0 : Math.max(0, Math.trunc(Number(route.params.get('member'))) || 0))
    setRecordPage(updateRoute ? 1 : Math.max(1, Math.trunc(Number(route.params.get('record_page'))) || 1))
    setDetailTab(!updateRoute && route.params.get('detail_tab') === 'members' ? 'members' : 'overview')
    setSelectedId(id)
    setDetail(known || null)
    setDetailLoading(!!id && !known)
    setDetailError('')
    setActionError('')
    setDetailRevision((value) => value + 1)
  }
  // Internal selection updates the route itself; only a route change re-selects.
  const followRoute = useEffectEvent((id: string) => {
    if (id !== selectedId) selectBatch(id, undefined, false)
  })
  useEffect(() => followRoute(routeBatchId), [routeBatchId])
  useEffect(() => {
    if (!creating) return
    const controller = new AbortController(),
      params = new URLSearchParams({ page: String(optionPage), page_size: '8' })
    if (optionKind) params.set('kind', optionKind)
    if (optionSearch) params.set('q', optionSearch)
    setOptionsLoading(true)
    setOptionsError('')
    setOptions(null)
    void api<Page<PlanOption>>(`${prefix}/options?${params}`, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return
        setOptions(value)
        if (value.page !== optionPage) setOptionPage(value.page)
      })
      .catch((error) => {
        if (!controller.signal.aborted) setOptionsError(failure(error))
      })
      .finally(() => {
        if (!controller.signal.aborted) setOptionsLoading(false)
      })
    return () => controller.abort()
  }, [optionPage, optionKind, optionSearch, optionRevision, creating, refreshToken])
  useEffect(() => {
    if (creating || routeBatchId) return
    const controller = new AbortController(),
      params = new URLSearchParams({ page: String(historyPage), page_size: '10' })
    if (historySearch) params.set('q', historySearch)
    if (historyStatus) params.set('status', historyStatus)
    if (historyArchived) params.set('archived', historyArchived)
    setHistoryLoading(true)
    setHistoryError('')
    setHistory(null)
    void api<Page<Batch>>(`${prefix}?${params}`, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return
        setHistory(value)
        if (value.page !== historyPage) setHistoryPage(value.page)
      })
      .catch((error) => {
        if (!controller.signal.aborted) setHistoryError(failure(error))
      })
      .finally(() => {
        if (!controller.signal.aborted) setHistoryLoading(false)
      })
    return () => controller.abort()
  }, [
    historyPage,
    historySearch,
    historyStatus,
    historyArchived,
    historyRevision,
    creating,
    routeBatchId,
    refreshToken,
  ])
  useEffect(() => {
    if (!selectedId || actionBusy) return
    const controller = new AbortController(),
      sequence = sequences.current.selection
    detailAbort.current = controller
    let timer: ReturnType<typeof setTimeout> | undefined, observedStatus: string | undefined
    const poll = async () => {
      try {
        const value = await api<Batch>(`${prefix}/${encodeURIComponent(selectedId)}`, { signal: controller.signal })
        if (controller.signal.aborted || sequences.current.selection !== sequence) return
        setDetail(value)
        setDetailError('')
        setDetailLoading(false)
        if (observedStatus && observedStatus !== value.status) setHistoryRevision((revision) => revision + 1)
        observedStatus = value.status
        // The server owns settlement. Poll while cancellation or any child cleanup remains.
        if (['RUNNING', 'CANCELLING'].includes(value.status) || value.members.some((member) => !member.settled))
          timer = setTimeout(() => void poll(), 2000)
      } catch (error) {
        if (controller.signal.aborted || sequences.current.selection !== sequence) return
        setDetailError(failure(error))
        setDetailLoading(false)
        timer = setTimeout(() => void poll(), 5000)
      }
    }
    void poll()
    return () => {
      controller.abort()
      if (timer) clearTimeout(timer)
    }
  }, [selectedId, detailRevision, actionBusy, refreshToken])
  const changeMembers = (next: PlanOption[]) => {
    setMembers(next)
    setPreview(null)
    setDraftError('')
    if (!editedBudgets.current.dispatches) setDispatches(Math.max(1, next.length))
    if (!editedBudgets.current.output)
      setOutputMiB(
        Math.max(
          1024,
          next.reduce((sum, item) => sum + item.initial_output_bytes, 0),
        ) /
          1024 ** 2,
      )
  }
  const moveMember = (index: number, offset: number) => {
    const next = [...members]
    ;[next[index], next[index + offset]] = [next[index + offset], next[index]]
    changeMembers(next)
  }
  const stableKey = (signature: string) => {
    let key = keys.current.get(signature)
    if (!key) {
      key = crypto.randomUUID()
      keys.current.set(signature, key)
    }
    return key
  }
  const draftAction = async (operation: 'preview' | 'create') => {
    if (!valid || draftBusy) return
    const sentBody = body,
      sequence = ++sequences.current.draft,
      selectedSequence = sequences.current.selection
    const controller = new AbortController()
    draftAbort.current?.abort()
    draftAbort.current = controller
    setDraftBusy(operation)
    setDraftError('')
    try {
      if (operation === 'preview') {
        const value = await api<Preview>(`${prefix}/preview`, {
          method: 'POST',
          body: sentBody,
          signal: controller.signal,
        })
        if (mounted.current && sequence === sequences.current.draft && requestBody.current === sentBody)
          setPreview({ body: sentBody, value })
      } else {
        const value = await api<Batch>(prefix, {
          method: 'POST',
          body: sentBody,
          headers: { 'Idempotency-Key': stableKey(`create:${sentBody}`) },
          signal: controller.signal,
        })
        if (!mounted.current || sequence !== sequences.current.draft) return
        refreshLists()
        showNotice(`批次 ${shown(value.name)} 已冻结，尚未启动`)
        if (selectedSequence === sequences.current.selection) selectBatch(value.id, value)
      }
    } catch (error) {
      if (mounted.current && sequence === sequences.current.draft) setDraftError(failure(error))
    } finally {
      if (mounted.current && sequence === sequences.current.draft) setDraftBusy('')
    }
  }
  const operate = async (action: Action) => {
    if (!detail || actionBusy || !detail.available_actions.includes(action)) return
    const batch = detail,
      sequence = sequences.current.selection,
      operationSequence = ++sequences.current.action
    detailAbort.current?.abort()
    setActionBusy(`${batch.id}:${action}`)
    setActionError('')
    try {
      const value = await api<Batch>(`${prefix}/${encodeURIComponent(batch.id)}/${action}`, {
        method: 'POST',
        headers: { 'Idempotency-Key': stableKey(`${batch.id}:${batch.epoch}:${action}`) },
      })
      if (!mounted.current || operationSequence !== sequences.current.action) return
      refreshLists()
      showNotice(action === 'cancel' ? '已请求取消批次；请等待子任务收尾' : `${actionLabels[action]}请求已处理`)
      if (sequence === sequences.current.selection) {
        setDetail(value)
        setDetailError('')
      }
    } catch (error) {
      if (mounted.current && sequence === sequences.current.selection) setActionError(failure(error))
    } finally {
      if (mounted.current && operationSequence === sequences.current.action) setActionBusy('')
    }
  }
  return (
    <section
      id="generation-batch-workbench"
      className="section-panel generation-section generation-batch-workbench"
      aria-label="统一批次工作台"
    >
      <div className="section-heading">
        <div>
          <h2>统一批次工作台</h2>
          <p>组合已冻结计划，核对预算后显式启动；跨任务保留各自的生成方式和来源。</p>
        </div>
      </div>
      <div className="generation-body">
        <div className="data-workspace-actions">
          <a
            className="button secondary"
            href={
              returnTarget?.href ??
              workspaceHref('data', 'tasks', {
                kind: 'batch',
                list_page: route.params.get('list_page') || undefined,
                q: route.params.get('q') || undefined,
                status: route.params.get('status') || undefined,
              })
            }
          >
            {`返回${returnTarget?.label ?? '生成任务'}`}
          </a>
          {creating ? (
            <a className="text-button" href={workspaceHref('data', 'create')}>
              重新选择生成方式
            </a>
          ) : (
            <a className="text-button" href={workspaceHref('data', 'batches', { action: 'new' })}>
              配置新批次
            </a>
          )}
        </div>
        {creating && (
          <>
            <p className="data-draft-note">成员与预算草稿在本次页面会话内保留；批次仅在明确启动后执行。</p>
            <p className="gb-note">
              先在<a href={workspaceHref('data', 'recipes')}>原生生成表单</a>
              冻结计划，再返回这里刷新并选择。仅接纳原生专家、示范扩增和示范回放计划。
            </p>
            <nav className="generation-stepper" aria-label="新建批次步骤">
              <button
                type="button"
                aria-current={createStep === 1 ? 'step' : undefined}
                onClick={() => setCreateStep(1)}
              >
                1. 选择计划（{members.length}）
              </button>
              <button
                type="button"
                aria-current={createStep === 2 ? 'step' : undefined}
                disabled={!members.length}
                onClick={() => setCreateStep(2)}
              >
                2. 核对预算并冻结
              </button>
            </nav>
            {createStep === 1 && (
              <section aria-label="选择批次子计划">
                <div className="gb-heading">
                  <h3>1. 选择已冻结计划</h3>
                  <button
                    type="button"
                    className="text-button"
                    disabled={optionsLoading}
                    onClick={() => setOptionRevision((value) => value + 1)}
                  >
                    刷新可选计划
                  </button>
                </div>
                <form
                  className="gb-filters"
                  onSubmit={(event) => {
                    event.preventDefault()
                    setOptionSearch(optionQuery.trim())
                    setOptionPage(1)
                  }}
                >
                  <label>
                    搜索子计划
                    <input
                      aria-label="搜索批次子计划"
                      value={optionQuery}
                      maxLength={200}
                      onChange={(event) => setOptionQuery(event.target.value)}
                      placeholder="计划名称、ID 或任务"
                    />
                  </label>
                  <label>
                    计划类型
                    <select
                      aria-label="批次子计划类型"
                      value={optionKind}
                      onChange={(event) => {
                        setOptionKind(event.target.value)
                        setOptionPage(1)
                      }}
                    >
                      <option value="">全部类型</option>
                      <option value="generation">专家／扩增／回放</option>
                    </select>
                  </label>
                  <button type="submit" className="button secondary">
                    查询子计划
                  </button>
                </form>
                {optionsLoading && <p role="status">正在读取已冻结子计划…</p>}
                {optionsError && (
                  <ErrorNotice
                    label="可选计划读取"
                    error={optionsError}
                    retry={() => setOptionRevision((value) => value + 1)}
                  />
                )}
                {options && (
                  <>
                    <div className="gb-options">
                      {options.items.map((item) => {
                        const chosen = members.some((member) => keyOf(member) === keyOf(item)),
                          changed =
                            members.find((member) => keyOf(member) === keyOf(item))?.expected_sha256 !==
                            item.expected_sha256
                        return (
                          <article className={`gb-option ${chosen ? 'is-selected' : ''}`} key={keyOf(item)}>
                            <label className="gb-select">
                              <input
                                type="checkbox"
                                aria-label={`选择子计划 ${item.plan_id}`}
                                checked={chosen}
                                disabled={!!draftBusy || (!chosen && (!item.available || members.length >= 32))}
                                onChange={(event) =>
                                  changeMembers(
                                    event.target.checked
                                      ? [...members, item]
                                      : members.filter((member) => keyOf(member) !== keyOf(item)),
                                  )
                                }
                              />
                              <span>{chosen ? '已选择' : item.available ? '加入批次' : '当前不可加入'}</span>
                            </label>
                            <PlanIdentity item={item} onBatch={selectBatch} />
                            {chosen && changed && (
                              <p className="gb-reasons">
                                当前摘要已变化，已选项仍保留原摘要。请移除后重新选择；不会自动替换。
                              </p>
                            )}
                          </article>
                        )
                      })}
                    </div>
                    {!options.items.length && (
                      <p className="generation-empty">没有匹配的已保存计划。可调整筛选，或先通过现有表单冻结计划。</p>
                    )}
                    <Pagination data={options} label="子计划" busy={optionsLoading} onPage={setOptionPage} />
                  </>
                )}
                <button
                  type="button"
                  className="button secondary"
                  disabled={!members.length || !!draftBusy}
                  onClick={() => setCreateStep(2)}
                >
                  下一步：核对 {members.length} 项计划与预算
                </button>
              </section>
            )}
            {createStep === 2 && (
              <section aria-label="批次配置">
                <h3>2. 核对成员与父批次预算</h3>
                <p>已选 {members.length} / 32 项。选择顺序会被冻结；翻页和刷新不替换已选计划，预检会重新核对原摘要。</p>
                <ol className="gb-selected">
                  {members.map((item, index) => (
                    <li key={keyOf(item)}>
                      <div>
                        <strong>
                          {index + 1}. {shown(item.name)}
                        </strong>
                        <code>{item.plan_id}</code>
                        <span>
                          {item.target_episodes} / {unitLabel(item.target_unit)}
                        </span>
                        <details>
                          <summary>已选计划身份和输入</summary>
                          <PlanIdentity item={item} onBatch={selectBatch} />
                        </details>
                      </div>
                      <div className="generation-actions">
                        <button
                          type="button"
                          className="text-button"
                          aria-label={`上移子计划 ${item.plan_id}`}
                          disabled={!!draftBusy || index === 0}
                          onClick={() => moveMember(index, -1)}
                        >
                          上移
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          aria-label={`下移子计划 ${item.plan_id}`}
                          disabled={!!draftBusy || index === members.length - 1}
                          onClick={() => moveMember(index, 1)}
                        >
                          下移
                        </button>
                        <button
                          type="button"
                          className="text-button"
                          aria-label={`移除子计划 ${item.plan_id}`}
                          disabled={!!draftBusy}
                          onClick={() => changeMembers(members.filter((member) => keyOf(member) !== keyOf(item)))}
                        >
                          移除
                        </button>
                      </div>
                    </li>
                  ))}
                </ol>
                <form
                  onSubmit={(event) => {
                    event.preventDefault()
                    void draftAction('preview')
                  }}
                >
                  <fieldset className="gb-budget-fields" disabled={!!draftBusy}>
                    <legend className="gb-sr-only">冻结批次预算</legend>
                    <div className="gb-budget-grid">
                      <label className="gb-wide">
                        批次名称
                        <input
                          aria-label="批次名称"
                          value={name}
                          required
                          maxLength={160}
                          onChange={(event) => setName(event.target.value)}
                        />
                      </label>
                      <label>
                        最多在途成员
                        <input
                          aria-label="最多在途成员"
                          type="number"
                          min={1}
                          max={32}
                          step={1}
                          placeholder="自动"
                          value={inflight ?? ''}
                          onChange={(event) =>
                            setInflight(event.target.value === '' ? null : Number(event.target.value))
                          }
                        />
                        <small>留空按资源池自动派发；实际并发受 CPU 和 GPU 预算约束。</small>
                      </label>
                      <label>
                        累计活动时间上限（秒）
                        <input
                          aria-label="批次累计活动时间上限（秒）"
                          type="number"
                          min={1}
                          max={604800}
                          step={1}
                          required
                          value={seconds}
                          onChange={(event) => setSeconds(Number(event.target.value))}
                        />
                        <small>父批次截止预算，恢复沿用已消耗时间。</small>
                      </label>
                      <label>
                        累计派发次数上限
                        <input
                          aria-label="批次累计派发次数上限"
                          type="number"
                          min={1}
                          max={1024}
                          step={1}
                          required
                          value={dispatches}
                          onChange={(event) => {
                            editedBudgets.current.dispatches = true
                            setBudgetEdits({ ...editedBudgets.current })
                            setDispatches(Number(event.target.value))
                          }}
                        />
                        <small>首次派发和显式恢复所需派发均计入。</small>
                      </label>
                      <label>
                        累计输出预留上限（MiB）
                        <input
                          aria-label="批次累计输出预留上限（MiB）"
                          type="number"
                          min={0.0009765625}
                          max={1048576}
                          step="any"
                          required
                          value={outputMiB}
                          onChange={(event) => {
                            editedBudgets.current.output = true
                            setBudgetEdits({ ...editedBudgets.current })
                            setOutputMiB(Number(event.target.value))
                          }}
                        />
                        <small>每次生成重试再预留 max_bytes；模型同一账本只预留一次。</small>
                      </label>
                    </div>
                    <p className="gb-note">
                      输出预留不等于全部物理磁盘占用；环境、缓存、模型和其他副本仍需独立空间。预算在冻结后不能通过恢复增加。成功示范、扩增、回放、完整模型回合分别计数，正常失败不会计为成功示范，回放不会计为新原始示范。
                    </p>
                    <div className="generation-actions">
                      <button className="button secondary" type="submit" disabled={!valid}>
                        只读预检批次
                      </button>
                      <button
                        className="button"
                        type="button"
                        disabled={!valid || currentPreview?.status !== 'READY'}
                        onClick={() => void draftAction('create')}
                      >
                        冻结批次（不启动）
                      </button>
                    </div>
                  </fieldset>
                </form>
                {draftBusy && (
                  <p role="status">{draftBusy === 'preview' ? '正在核对成员与预算…' : '正在冻结批次；不会自动启动…'}</p>
                )}
                {draftError && (
                  <p role="alert" className="generation-error">
                    批次请求失败：{draftError}。可核对配置后重试同一操作；不会自动派发。
                  </p>
                )}
                {currentPreview && (
                  <div className={`gb-preview ${currentPreview.status === 'READY' ? 'is-ready' : ''}`} role="status">
                    <strong>{currentPreview.status === 'READY' ? '预检通过，可冻结批次' : '预检未通过'}</strong>
                    <ul>
                      {currentPreview.reasons?.map((reason, index) => (
                        <li key={index}>{reason}</li>
                      ))}
                    </ul>
                    <p>
                      首次输出预留 {mib(currentPreview.budgets.initial_output_bytes || 0)}，冻结上限{' '}
                      {mib(currentPreview.budgets.max_reserved_output_bytes)}，最多{' '}
                      {currentPreview.budgets.max_dispatches} 次派发
                    </p>
                    <ul>
                      {currentPreview.budget_notes?.map((note, index) => (
                        <li key={index}>{note}</li>
                      ))}
                    </ul>
                    {currentPreview.members
                      ?.filter((item) => item.reasons?.length)
                      .map((item) => (
                        <p key={keyOf(item)}>
                          <code>{item.plan_id}</code>：{item.reasons.join('；')}
                        </p>
                      ))}
                  </div>
                )}
              </section>
            )}
          </>
        )}
        {!creating && !selectedId && (
          <section aria-label="生成批次历史">
            <div className="gb-heading">
              <h3>3. 已保存批次</h3>
              <button
                type="button"
                className="text-button"
                disabled={historyLoading}
                onClick={() => setHistoryRevision((value) => value + 1)}
              >
                刷新批次历史
              </button>
            </div>
            <form
              className="gb-filters"
              onSubmit={(event) => {
                event.preventDefault()
                setHistorySearch(historyQuery.trim())
                setHistoryPage(1)
              }}
            >
              <label>
                搜索批次
                <input
                  aria-label="搜索生成批次"
                  value={historyQuery}
                  maxLength={200}
                  onChange={(event) => setHistoryQuery(event.target.value)}
                  placeholder="批次名称或 ID"
                />
              </label>
              <label>
                批次状态
                <select
                  aria-label="生成批次状态"
                  value={historyStatus}
                  onChange={(event) => {
                    setHistoryStatus(event.target.value)
                    setHistoryPage(1)
                  }}
                >
                  <option value="">全部状态</option>
                  {statuses.map((status) => (
                    <option key={status} value={status}>
                      {statusLabel(status)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                归档范围
                <select
                  aria-label="生成批次归档范围"
                  value={historyArchived}
                  onChange={(event) => {
                    setHistoryArchived(event.target.value)
                    setHistoryPage(1)
                  }}
                >
                  <option value="">全部批次</option>
                  <option value="false">未归档</option>
                  <option value="true">已归档</option>
                </select>
              </label>
              <button type="submit" className="button secondary">
                查询批次
              </button>
            </form>
            {historyLoading && <p role="status">正在读取批次历史…</p>}
            {historyError && (
              <ErrorNotice
                label="批次历史读取"
                error={historyError}
                retry={() => setHistoryRevision((value) => value + 1)}
              />
            )}
            {history && (
              <>
                <div className="gb-history">
                  {history.items.map((item) => (
                    <button
                      type="button"
                      key={item.id}
                      className={`gb-history-item ${selectedId === item.id ? 'is-selected' : ''}`}
                      aria-pressed={selectedId === item.id}
                      onClick={() => selectBatch(item.id)}
                    >
                      <strong>{shown(item.name)}</strong>
                      <span>
                        {statusLabel(item.status)} / {item.archived ? '已归档' : '未归档'}
                      </span>
                      <code>{item.id}</code>
                      <small>{date(item.created_at)}</small>
                    </button>
                  ))}
                </div>
                {!history.items.length && <p className="generation-empty">没有匹配的批次；已选详情仍保留。</p>}
                <Pagination data={history} label="批次" busy={historyLoading} onPage={setHistoryPage} />
              </>
            )}
          </section>
        )}
        {selectedId && !creating && (
          <section className="gb-detail" aria-label="生成批次详情">
            <div className="gb-heading">
              <div>
                <h3>批次详情</h3>
                <code>{selectedId}</code>
              </div>
              <button
                type="button"
                className="text-button"
                disabled={!!actionBusy}
                onClick={() => {
                  sequences.current.selection++
                  detailAbort.current?.abort()
                  setDetailRevision((value) => value + 1)
                }}
              >
                刷新当前批次
              </button>
            </div>
            {detailLoading && <p role="status">正在读取所选批次…</p>}
            {detailError && (
              <ErrorNotice
                label="批次详情读取"
                error={detailError}
                retry={() => {
                  sequences.current.selection++
                  detailAbort.current?.abort()
                  setDetailRevision((value) => value + 1)
                }}
              />
            )}
            {actionError && (
              <p role="alert" className="generation-error">
                批次操作失败：{actionError}。状态可能已改变，请刷新核对；重试沿用同一幂等键。
              </p>
            )}
            {detail && (
              <>
                <h4>
                  {shown(detail.name)} / {statusLabel(detail.status)}
                  {detail.archived ? '，已归档' : ''}
                </h4>
                <p>
                  冻结摘要 <code>{detail.plan_sha256}</code>
                </p>
                {detail.reason && (
                  <p className="gb-reasons" role="status">
                    {detail.reason}
                  </p>
                )}
                {detail.status === 'CANCELLING' && (
                  <p className="gb-note" role="status">
                    取消请求已保存，正在等待子任务进程、输入和数据发布收尾。此状态不表示子进程已经停止。
                  </p>
                )}
                <nav className="generation-view-tabs" aria-label="批次详情区域">
                  <button
                    type="button"
                    aria-pressed={detailTab === 'overview'}
                    onClick={() => setDetailTab('overview')}
                  >
                    总体进度与操作
                  </button>
                  <button type="button" aria-pressed={detailTab === 'members'} onClick={() => setDetailTab('members')}>
                    成员与产物（{detail.members.length}）
                  </button>
                </nav>
                {detailTab === 'overview' && (
                  <>
                    <div className="gb-metrics">
                      <div>
                        <span>累计活动时间</span>
                        <strong>
                          {detail.elapsed_seconds.toFixed(1)} / {detail.budgets.max_elapsed_seconds} 秒
                        </strong>
                      </div>
                      <div>
                        <span>累计派发</span>
                        <strong>
                          {detail.usage.dispatches} / {detail.budgets.max_dispatches}
                        </strong>
                      </div>
                      <div>
                        <span>累计输出预留</span>
                        <strong>
                          {mib(detail.usage.reserved_output_bytes)} / {mib(detail.budgets.max_reserved_output_bytes)}
                        </strong>
                      </div>
                      <div>
                        <span>在途上限</span>
                        <strong>{detail.budgets.max_inflight ?? '按资源池自动'}</strong>
                      </div>
                    </div>
                    {detail.capacity && (
                      <p>
                        本机容量：
                        {detail.capacity.cpu_slots === null
                          ? '当前不可用'
                          : `${detail.capacity.cpu_slots} 个 CPU 槽位`}{' '}
                        ，活动 {detail.capacity.active_count}，等待 {detail.capacity.waiting_count}
                        {detail.capacity.status === 'draining'
                          ? '，正在停止接单'
                          : detail.capacity.status === 'paused'
                            ? '，资源保护已暂停执行，网页仍可使用'
                            : ''}
                        。模型、合成和其他任务共享统一资源池。
                      </p>
                    )}
                    <div className="gb-production" aria-label="批次按路线产量">
                      {['expert', 'augmentation', 'replay', 'model'].map((route) => {
                        const items = detail.members.filter((member) => member.route === route)
                        if (!items.length) return null
                        const target = items.reduce((sum, member) => sum + member.target_episodes, 0),
                          produced = items.reduce(
                            (sum, member) =>
                              sum + (member.kind === 'model' ? member.published_episodes : member.accepted_episodes),
                            0,
                          )
                        return (
                          <p key={route}>
                            <strong>
                              {routes[route]} / {unitLabel(items[0].target_unit)}
                            </strong>
                            ：{produced} / {target}，缺口 {items.reduce((sum, member) => sum + member.shortfall, 0)}
                          </p>
                        )
                      })}
                      <p>
                        尝试 {detail.totals.attempted_candidates}，唯一来源家族 {detail.totals.unique_source_families}
                      </p>
                      <p>
                        任务成功 {detail.totals.outcomes.SUCCESS || 0}，正常任务失败{' '}
                        {detail.totals.outcomes.TASK_FAILURE || 0}，执行异常{' '}
                        {detail.totals.outcomes.EXECUTION_ERROR || 0}，未判定／预算停止{' '}
                        {detail.totals.outcomes.NOT_EVALUATED || 0}
                      </p>
                    </div>
                    <>
                      {detail.retired && (
                        <p role="alert" className="gb-reasons">
                          此历史批次含已退役的模型采集成员，仅保留记录和数据引用，不能继续执行或修改。
                        </p>
                      )}
                    </>
                    <div className="generation-actions">
                      {(['start', 'cancel', 'resume', 'archive'] as Action[])
                        .filter((action) => detail.available_actions.includes(action))
                        .map((action) => (
                          <button
                            type="button"
                            key={action}
                            className={`button ${action === 'start' ? '' : 'secondary'}`}
                            disabled={!!actionBusy || !!detailError}
                            onClick={() => void operate(action)}
                          >
                            {actionLabels[action]}
                          </button>
                        ))}
                      {actionBusy && <span role="status">正在处理批次操作…</span>}
                    </div>
                    <p className="gb-note">
                      恢复只消费剩余冻结预算，不从半回合继续；生成重试链中的继承轨迹只计一次。历史和产物不会因归档批次而删除。
                    </p>
                  </>
                )}
                {detailTab === 'members' && (
                  <>
                    <label className="generation-detail-select">
                      选择批次成员
                      <select
                        aria-label="选择批次成员"
                        value={Math.min(memberIndex, Math.max(0, detail.members.length - 1))}
                        onChange={(event) => {
                          setMemberIndex(Number(event.target.value))
                          setRecordPage(1)
                        }}
                      >
                        {detail.members.map((member, index) => (
                          <option key={keyOf(member)} value={index}>
                            {index + 1}. {shown(member.name)} / {statusLabel(member.status)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <div className="gb-members">
                      {detail.members
                        .slice(
                          Math.min(memberIndex, Math.max(0, detail.members.length - 1)),
                          Math.min(memberIndex, Math.max(0, detail.members.length - 1)) + 1,
                        )
                        .map((member) => (
                          <article className="gb-member" key={keyOf(member)}>
                            <div className="gb-heading">
                              <h4>
                                成员 {memberIndex + 1} / {shown(member.name)}
                              </h4>
                              <span>
                                {statusLabel(member.status)} / {member.settled ? '无待收尾进程' : '尚未完成收尾'}
                              </span>
                            </div>
                            <p>
                              <code>{member.plan_id}</code>
                            </p>
                            <p>
                              {unitLabel(member.target_unit)}：
                              {member.kind === 'model' ? member.published_episodes : member.accepted_episodes} /{' '}
                              {member.target_episodes}，缺口 {member.shortfall}，尝试 {member.attempted_candidates}
                            </p>
                            {member.reason && <p className="gb-reasons">{member.reason}</p>}
                            <details>
                              <summary>成员冻结身份、任务与输入</summary>
                              <PlanIdentity item={member} onBatch={selectBatch} />
                            </details>
                            {!!member.child_jobs?.length && (
                              <details>
                                <summary>生成作业与重试链（{member.child_jobs.length}）</summary>
                                <ol className="gb-attempts">
                                  {member.child_jobs.slice((recordPage - 1) * 10, recordPage * 10).map((job) => (
                                    <li key={job.id}>
                                      <a
                                        href={workspaceHref('data', 'jobs', {
                                          ...memberReturnParams(),
                                          job_id: job.id,
                                        })}
                                      >
                                        <code>{job.id}</code>
                                      </a>
                                      <span>
                                        {statusLabel(job.status)}，成功 {job.accepted_episodes ?? 0}，尝试{' '}
                                        {job.attempted_candidates ?? 0}
                                      </span>
                                      {job.retry_of && (
                                        <span>
                                          继承自 <code>{job.retry_of}</code>
                                        </span>
                                      )}
                                    </li>
                                  ))}
                                </ol>
                              </details>
                            )}
                            {!!member.attempts?.length && (
                              <details>
                                <summary>模型候选与运行（{member.attempts.length}）</summary>
                                <ol className="gb-attempts">
                                  {member.attempts.slice((recordPage - 1) * 10, recordPage * 10).map((attempt) => (
                                    <li key={attempt.id}>
                                      <span>
                                        候选 {attempt.ordinal + 1} / {statusLabel(attempt.status)}
                                        {attempt.outcome ? ` / ${statusLabel(attempt.outcome)}` : ''}
                                      </span>
                                      <code>{attempt.id}</code>
                                      <span>
                                        运行 <code>{attempt.run_id}</code>
                                      </span>
                                      {attempt.error && <p className="gb-reasons">{attempt.error}</p>}
                                    </li>
                                  ))}
                                </ol>
                              </details>
                            )}
                            {!!member.outputs?.length && (
                              <div className="gb-outputs">
                                <h5>发布产物</h5>
                                {member.outputs
                                  .slice((recordPage - 1) * 10, recordPage * 10)
                                  .map((output, outputIndex) => (
                                    <div key={`${output.dataset_id || output.asset_version_id}:${outputIndex}`}>
                                      <p>
                                        {output.dataset_id && (
                                          <>
                                            数据集 <code>{output.dataset_id}</code>
                                            <br />
                                          </>
                                        )}
                                        {output.asset_id && (
                                          <>
                                            数据资产 <code>{output.asset_id}</code>
                                            <br />
                                          </>
                                        )}
                                        {output.asset_version_id && (
                                          <>
                                            资产版本 <code>{output.asset_version_id}</code>
                                            <br />
                                          </>
                                        )}
                                        摘要 <code>{output.sha256 || '未提供'}</code>
                                      </p>
                                      <div className="generation-actions">
                                        {output.dataset_id && (
                                          <>
                                            <button
                                              type="button"
                                              className="text-button"
                                              onClick={() =>
                                                navigateWorkspace('data', 'datasets', {
                                                  ...memberReturnParams(),
                                                  dataset_id: output.dataset_id,
                                                })
                                              }
                                            >
                                              查看轨迹与导出
                                            </button>
                                            <a
                                              href={`/api/datasets/${encodeURIComponent(output.dataset_id)}/download`}
                                              className="text-button"
                                            >
                                              下载数据集 ZIP
                                            </a>
                                          </>
                                        )}
                                        {member.kind === 'model' && output.asset_version_id && (
                                          <button
                                            type="button"
                                            className="text-button"
                                            onClick={() =>
                                              navigateWorkspace('data', 'versions', {
                                                ...memberReturnParams(),
                                                asset_id: output.asset_id,
                                                version_id: output.asset_version_id,
                                              })
                                            }
                                          >
                                            查看模型轨迹、预览与下载
                                          </button>
                                        )}
                                      </div>
                                    </div>
                                  ))}
                              </div>
                            )}
                            <ListPagination
                              page={recordPage}
                              total={Math.max(
                                member.outputs?.length || 0,
                                member.child_jobs?.length || 0,
                                member.attempts?.length || 0,
                              )}
                              pageSize={10}
                              onPageChange={setRecordPage}
                            />
                          </article>
                        ))}
                    </div>
                  </>
                )}
              </>
            )}
          </section>
        )}
      </div>
    </section>
  )
}
