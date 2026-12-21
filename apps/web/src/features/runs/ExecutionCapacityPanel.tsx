import { useCallback, useEffect, useEffectEvent, useRef, useState } from 'react'
import { fetchApi, type Benchmark, type SystemInfo } from '../../shared/api'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import RuntimeInspectionNotice from './RuntimeInspectionNotice'
import { SystemPanel } from './SystemPanel'
import { LoaderCircle, Settings2, Save } from 'lucide-react'
import './ExecutionCapacityPanel.css'
import { parseCapacityDraft, type CapacityConfiguration, type CapacityDraft } from './executionCapacityConfig'
import { shown } from '../../shared/display'

type CapacityTask = {
  id: string
  scope: string
  run_id: string
  mode: 'cpu_shared' | 'exclusive' | 'gpu'
  gpu_index?: number
  cpu_slots: number
  memory_mib: number
  gpu_memory_mib: number
  ephemeral_storage_mib: number
  gpu_memory_policy?: string
  state?: string
}
type CapacitySnapshot = {
  schema_version?: 'local-execution-capacity.v1'
  execution_backend?: 'local' | 'kubernetes'
  status: 'ready' | 'paused' | 'draining' | 'unavailable'
  execution_gate?: { enabled: boolean; allowed: boolean; reason: string | null }
  accepting: boolean
  cpu_slots: number | null
  configured_cpu_slots: number | null
  cpu_policy: 'auto' | 'manual'
  gpu_policy: 'auto' | 'manual'
  task_cpu_slots: number
  execution_cpu_slots: number | null
  configured_execution_cpu_slots: number | null
  cpu_used: number
  cpu_available: number
  gpu_min_free_memory_mib: number | null
  memory_mib: number | null
  memory_used_mib: number
  configured_memory_mib: number | null
  ephemeral_storage_mib: number | null
  ephemeral_storage_used_mib: number
  configured_ephemeral_storage_mib: number | null
  task_memory_mib: number | 'auto'
  task_ephemeral_storage_mib: number | 'auto'
  task_gpu_memory_mib: number | 'whole_device'
  owner_id: string | null
  configuration_version: number | null
  active: CapacityTask[]
  waiting: CapacityTask[]
  exclusive_mode: string
  multi_node: false
  gpu_parallelism: boolean
  gpu_discovery_error?: string | null
  gpu_devices?: Array<{
    index: number
    uuid: string
    name: string
    memory_total_mib: number
    memory_reserved_mib: number
  }>
}

type ClusterCapacity = {
  schema_version: 'cluster-admission.v1'
  status: 'ready' | 'paused'
  pause_reason?: 'ADMISSION_PAUSED' | 'STORAGE_ADMISSION_PAUSED' | null
  queue_limits: { category: string; name: string; capacity: number; queued: number; queue_wait_seconds: number }[]
  pools: { id: string; active_capacity: number }[]
  active: { task_id: string; scope: string; run_id: string; attempt_id: string; state: string }[]
  waiting: { task_id: string | null; scope: string; run_id: string; queue_deadline_at: string }[]
  waiting_count: number
}

function ClusterCapacityView({ value }: { value: ClusterCapacity }) {
  return (
    <section className="capacity-panel">
      <div className="capacity-content">
        <p className="capacity-counts">
          执行中 <strong>{value.active.length}</strong> 排队 <strong>{value.waiting_count}</strong>
        </p>
        <details className="capacity-details">
          <summary>队列限额与资源池</summary>
          <table className="run-table">
            <caption>排队限额</caption>
            <thead>
              <tr>
                <th>范围</th>
                <th>已用 / 上限</th>
                <th>排队期限</th>
              </tr>
            </thead>
            <tbody>
              {value.queue_limits.map((l) => (
                <tr key={l.category + l.name}>
                  <td>{l.category === 'global' ? '全局' : '项目 ' + l.name}</td>
                  <td>
                    {l.queued} / {l.capacity}
                  </td>
                  <td>{l.queue_wait_seconds} 秒</td>
                </tr>
              ))}
            </tbody>
          </table>
          <p>{value.pools.map((p) => p.id.toUpperCase() + ' 活动上限 ' + p.active_capacity).join(' · ')}</p>
        </details>
        {value.waiting.length > 0 && (
          <table className="run-table">
            <caption>等待执行</caption>
            <thead>
              <tr>
                <th>业务</th>
                <th>任务</th>
                <th>排队截止</th>
              </tr>
            </thead>
            <tbody>
              {value.waiting.map((v) => (
                <tr key={v.scope + v.run_id}>
                  <td>{scopeLabels[v.scope] || v.scope}</td>
                  <td>{v.run_id}</td>
                  <td>{new Date(v.queue_deadline_at).toLocaleString()}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {value.active.length > 0 && (
          <table className="run-table">
            <caption>执行中的任务</caption>
            <thead>
              <tr>
                <th>业务</th>
                <th>任务</th>
                <th>Attempt</th>
                <th>状态</th>
              </tr>
            </thead>
            <tbody>
              {value.active.map((v) => (
                <tr key={v.attempt_id}>
                  <td>{scopeLabels[v.scope] || v.scope}</td>
                  <td>{v.run_id}</td>
                  <td>{v.attempt_id}</td>
                  <td>{v.state}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  )
}

class CapacityRequestError extends Error {
  constructor(public status: number) {
    super(
      status === 409
        ? '已有活动或等待任务，或服务正在停止接单，暂时无法保存。请刷新状态后重试。'
        : status === 503
          ? '本机执行服务暂不可用，请刷新状态后重试。'
          : `执行容量请求失败（HTTP ${status}），请稍后重试。`,
    )
  }
}

async function requestCapacity(
  signal: AbortSignal,
  configuration?: CapacityConfiguration,
): Promise<CapacitySnapshot | ClusterCapacity> {
  const response = await fetchApi(`/api/execution-capacity${configuration === undefined ? '' : '/config'}`, {
    method: configuration === undefined ? 'GET' : 'PUT',
    signal,
    cache: 'no-store',
    ...(configuration === undefined
      ? {}
      : { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(configuration) }),
  })
  if (!response.ok) throw new CapacityRequestError(response.status)
  const value = (await response.json()) as CapacitySnapshot | ClusterCapacity
  if (value?.schema_version === 'cluster-admission.v1') {
    if (
      Number.isSafeInteger(value.waiting_count) &&
      Array.isArray(value.active) &&
      Array.isArray(value.waiting) &&
      Array.isArray(value.queue_limits) &&
      Array.isArray(value.pools)
    )
      return value
    throw new Error('集群准入状态无法读取，请刷新后重试。')
  }
  if (
    !value ||
    (value.schema_version !== undefined && value.schema_version !== 'local-execution-capacity.v1') ||
    !['ready', 'paused', 'draining', 'unavailable'].includes(value.status) ||
    !Array.isArray(value.active) ||
    !Array.isArray(value.waiting) ||
    (value.status !== 'unavailable' &&
      (!Number.isSafeInteger(value.cpu_slots) ||
        value.cpu_slots! < 1 ||
        !Number.isSafeInteger(value.gpu_min_free_memory_mib) ||
        value.gpu_min_free_memory_mib! < 0))
  ) {
    throw new Error('执行容量状态无法读取，请刷新后重试。')
  }
  return value
}

const formatMemory = (mib: number | null | undefined) =>
  mib == null ? '—' : `${(mib / 1024).toLocaleString('zh-CN', { maximumFractionDigits: 1 })} GiB`

const scopeLabels: Record<string, string> = {
  generation: '数据合成',
  resource_generation: '资源生成',
  resource_evaluation: '资源评测',
  model_generation: '模型生成',
  model_validation: '模型验证',
  model_evaluation: '模型评测',
  protocol_execution: '协议执行',
  capture: '遥操采集',
  run: '运行任务',
}

const leaseMode = (task: CapacityTask) =>
  task.mode === 'cpu_shared' ? 'CPU 共享' : task.mode === 'gpu' ? `GPU ${task.gpu_index ?? '待分配'}` : '排他'

function CapacityLeases({ active, waiting }: { active: CapacityTask[]; waiting: CapacityTask[] }) {
  const rows = [
    ...active.map((task) => ({ task, waiting: false })),
    ...waiting.map((task) => ({ task, waiting: true })),
  ]
  return (
    <section className="section-panel capacity-leases" aria-labelledby="capacity-leases-title">
      <h2 id="capacity-leases-title" className="sr-only">
        当前任务
      </h2>
      <div className="table-scroll">
        <table className="run-table">
          <thead>
            <tr>
              <th>任务</th>
              <th>方式</th>
              <th>预留</th>
              <th>状态</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(({ task, waiting: queued }) => (
              <tr key={task.scope + '/' + task.run_id}>
                <td>
                  <strong className="lease-scope">{scopeLabels[task.scope] || task.scope}</strong>
                  <code className="lease-id">{task.run_id}</code>
                </td>
                <td>{leaseMode(task)}</td>
                <td className="mono">
                  {task.cpu_slots} CPU / RAM {formatMemory(task.memory_mib)}，存储{' '}
                  {formatMemory(task.ephemeral_storage_mib)}
                  {task.mode === 'gpu' &&
                    `，显存 ${queued && task.gpu_memory_policy === 'whole_device' ? '整卡' : formatMemory(task.gpu_memory_mib)}`}
                </td>
                <td>
                  {queued ? (
                    <span className="badge status-queued">等待执行</span>
                  ) : task.state === 'releasing' ? (
                    <span className="badge tone-warning" title="正在回收，仍占用容量">
                      回收中
                    </span>
                  ) : (
                    <span className="badge status-running">
                      <span className="status-dot" />
                      执行中
                    </span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  )
}

type ExecutionResourceProps = {
  refreshToken: number
  system: SystemInfo
  benchmarks: Benchmark[]
  refreshOverview: () => Promise<void>
  onProbe: (saved?: boolean, cluster?: boolean) => Promise<void>
  probing: boolean
  showNotice: (message: string, error?: boolean) => void
}

export default function ExecutionCapacityPanel({
  refreshToken,
  system,
  benchmarks,
  refreshOverview,
  onProbe,
  probing,
  showNotice,
}: ExecutionResourceProps) {
  const { params } = useWorkspaceRoute()
  const maintenance = params.get('panel') === 'maintenance'
  const budgetOpen = params.get('tool') === 'budget'
  const runtimeId = params.get('runtime')

  const [capacity, setSnapshot] = useState<CapacitySnapshot | ClusterCapacity | null>(null)
  const cluster = capacity?.schema_version === 'cluster-admission.v1' ? capacity : null
  const snapshot = capacity && capacity.schema_version !== 'cluster-admission.v1' ? capacity : null
  const [draft, setDraft] = useState<CapacityDraft | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [saveMessage, setSaveMessage] = useState<{ text: string; error?: boolean } | null>(null)
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null)
  const draftRef = useRef<CapacityDraft | null>(null)
  const savingRef = useRef(false)
  const readController = useRef<AbortController | null>(null)
  const saveController = useRef<AbortController | null>(null)

  const applySnapshot = useCallback((value: CapacitySnapshot | ClusterCapacity) => {
    setSnapshot(value)
    setUpdatedAt(new Date())
    setLoadError('')
    if (value.schema_version === 'cluster-admission.v1') return
    // A background read must not replace an unsaved choice, including after a conflict.
    const saved = {
      cpuSlots: value.cpu_policy === 'auto' ? 'auto' : String(value.configured_cpu_slots ?? value.cpu_slots ?? ''),
      gpuMinFreeMemoryMiB: String(value.gpu_min_free_memory_mib ?? ''),
      gpuDevices:
        value.gpu_policy === 'auto' ? 'auto' : (value.gpu_devices?.map((device) => device.uuid).join(', ') ?? ''),
      taskCpuSlots: String(value.task_cpu_slots ?? ''),
      executionCpuSlots:
        value.configured_execution_cpu_slots === null ? 'auto' : String(value.configured_execution_cpu_slots),
      memoryMiB: value.configured_memory_mib == null ? 'auto' : String(value.configured_memory_mib),
      ephemeralStorageMiB:
        value.configured_ephemeral_storage_mib == null ? 'auto' : String(value.configured_ephemeral_storage_mib),
      taskMemoryMiB: String(value.task_memory_mib),
      taskEphemeralStorageMiB: String(value.task_ephemeral_storage_mib),
      taskGpuMemoryMiB: String(value.task_gpu_memory_mib),
    }
    if (JSON.stringify(draftRef.current) === JSON.stringify(saved)) draftRef.current = null
    if (draftRef.current === null) setDraft(saved)
  }, [])

  const refresh = useCallback(async () => {
    if (savingRef.current) return
    readController.current?.abort()
    const controller = new AbortController()
    readController.current = controller
    setLoading(true)
    try {
      const value = await requestCapacity(controller.signal)
      if (!controller.signal.aborted) applySnapshot(value)
    } catch (error) {
      if (!controller.signal.aborted)
        setLoadError(error instanceof CapacityRequestError ? error.message : '无法读取执行容量，请检查本机服务后刷新。')
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }, [applySnapshot])

  useEffect(() => {
    void refresh()
    return () => {
      readController.current?.abort()
      saveController.current?.abort()
    }
  }, [refresh])

  // The page-level refresh reloads capacity; mounting already loads it once.
  const loadedToken = useRef(refreshToken)
  const refreshFromPage = useEffectEvent(() => {
    setSaveMessage(null)
    void refresh()
  })
  useEffect(() => {
    if (refreshToken === loadedToken.current) return
    loadedToken.current = refreshToken
    refreshFromPage()
  }, [refreshToken])

  const busy = !!capacity && (capacity.active.length > 0 || capacity.waiting.length > 0)
  const paused = capacity?.status === 'paused'
  useEffect(() => {
    if (loading || saving) return
    const timer = window.setTimeout(() => void refresh(), 5000)
    return () => window.clearTimeout(timer)
  }, [refresh, loading, saving])

  const draining = snapshot?.status === 'draining'
  const hasTaskStatus = snapshot?.status === 'ready' || paused || draining
  const ready = snapshot?.status === 'ready' && snapshot.accepting && !loadError
  const configuration = draft ? parseCapacityDraft(draft) : null
  const dirty =
    draft !== null &&
    (draft.cpuSlots !==
      (snapshot?.cpu_policy === 'auto'
        ? 'auto'
        : String(snapshot?.configured_cpu_slots ?? snapshot?.cpu_slots ?? '')) ||
      draft.gpuMinFreeMemoryMiB !== String(snapshot?.gpu_min_free_memory_mib ?? '') ||
      draft.gpuDevices !==
        (snapshot?.gpu_policy === 'auto'
          ? 'auto'
          : (snapshot?.gpu_devices?.map((device) => device.uuid).join(', ') ?? '')) ||
      draft.taskCpuSlots !== String(snapshot?.task_cpu_slots ?? '') ||
      draft.executionCpuSlots !==
        (snapshot?.configured_execution_cpu_slots == null ? 'auto' : String(snapshot.configured_execution_cpu_slots)) ||
      draft.memoryMiB !== (snapshot?.configured_memory_mib == null ? 'auto' : String(snapshot.configured_memory_mib)) ||
      draft.ephemeralStorageMiB !==
        (snapshot?.configured_ephemeral_storage_mib == null
          ? 'auto'
          : String(snapshot.configured_ephemeral_storage_mib)) ||
      draft.taskMemoryMiB !== String(snapshot?.task_memory_mib) ||
      draft.taskEphemeralStorageMiB !== String(snapshot?.task_ephemeral_storage_mib) ||
      draft.taskGpuMemoryMiB !== String(snapshot?.task_gpu_memory_mib))
  const save = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!ready || busy || loading || savingRef.current || !dirty || configuration === null) return
    savingRef.current = true
    readController.current?.abort()
    const controller = new AbortController()
    saveController.current = controller
    setSaving(true)
    setSaveMessage(null)
    let refreshAfterSave = false
    try {
      const value = await requestCapacity(controller.signal, configuration)
      if (controller.signal.aborted) return
      if (value.schema_version === 'cluster-admission.v1') {
        applySnapshot(value)
        throw new CapacityRequestError(409)
      }
      if (value.status !== 'ready' || !value.accepting) throw new CapacityRequestError(503)
      draftRef.current = null
      applySnapshot(value)
      setSaveMessage({
        text: `已保存：CPU 总预算 ${value.cpu_slots}，原生执行每任务 ${value.execution_cpu_slots} CPU，服务任务每任务 ${value.task_cpu_slots} CPU，RAM ${formatMemory(value.memory_mib)}，临时存储 ${formatMemory(value.ephemeral_storage_mib)}，GPU 池 ${value.gpu_devices?.length ?? 0} 张。`,
      })
    } catch (error) {
      if (controller.signal.aborted) return
      setSaveMessage({
        text: error instanceof CapacityRequestError ? error.message : '保存结果尚未确认，请刷新状态后核对。',
        error: true,
      })
      // A request may lose a race with a newly queued task or reach a restarting service.
      setLoadError('正在重新确认当前容量状态，尚未保存的选择会保留。')
      refreshAfterSave = true
    } finally {
      if (!controller.signal.aborted) {
        savingRef.current = false
        setSaving(false)
        if (refreshAfterSave) void refresh()
      }
    }
  }

  const changeDraft = (field: keyof CapacityDraft, value: string) => {
    if (!draft) return
    const next = { ...draft, [field]: value }
    draftRef.current = next
    setDraft(next)
    setSaveMessage(null)
  }
  const gpuDevices = snapshot?.gpu_devices ?? []
  const gpuBusy = snapshot?.active.filter((task) => task.mode === 'gpu').length ?? 0

  const controllerOnly = snapshot?.execution_backend === 'kubernetes'
  const local = !!snapshot && !controllerOnly
  const inspected = system.runtime_inspection
  const problems = inspected?.checked_at
    ? benchmarks.flatMap((benchmark) => {
        const backend = benchmark.backends.find((item) => !item.available && item.runtime_id)
        if (!backend?.runtime_id || benchmark.backends.some((item) => item.available)) return []
        return [{ id: backend.runtime_id, name: benchmark.name, reason: backend.reason || '运行时不可用' }]
      })
    : []
  const showProblem = (item: (typeof problems)[number]) => (
    <div className="capacity-problem" key={item.id}>
      <span>
        <strong>{item.name}</strong> · {item.reason}
      </span>
      <a href={workspaceHref('system', 'capacity', { panel: 'maintenance', runtime: item.id })}>查看配置</a>
    </div>
  )
  const state = capacity?.status
  const statusLabel =
    state === 'ready'
      ? '接收任务'
      : state === 'paused'
        ? '暂停接单'
        : state === 'draining'
          ? '正在停止接单'
          : '容量不可用'
  return (
    <section className="execution-capacity-panel" aria-label="执行资源">
      <div className="capacity-toolbar">
        {capacity && !controllerOnly && (
          <strong className={'availability ' + (state === 'ready' && !loadError ? 'available' : '')}>
            <span />
            {statusLabel}
          </strong>
        )}
        {capacity && <span>{local ? '本机执行' : '集群执行'}</span>}
        <p className="capacity-updated">
          {updatedAt ? '最近读取 ' + updatedAt.toLocaleTimeString('zh-CN', { hour12: false }) : '等待读取容量'}
        </p>
        {capacity && (
          <a
            className="button secondary compact"
            href={workspaceHref('system', 'capacity', maintenance ? {} : { panel: 'maintenance' })}
            aria-expanded={maintenance}
            aria-controls={local ? 'local-maintenance' : 'cluster-inspection'}
          >
            <Settings2 size={15} />
            {maintenance && '收起'}
            {local ? '本机维护' : '运行时检查'}
          </a>
        )}
      </div>
      {loadError && (
        <p className="capacity-message error" role="alert">
          {loadError} {capacity && '显示上次读取的状态。'}
        </p>
      )}
      {!capacity && !loadError && (
        <p className="capacity-loading" role="status">
          <LoaderCircle size={15} className="spin" />
          正在读取执行资源…
        </p>
      )}
      {cluster?.status === 'paused' && cluster.pause_reason === 'STORAGE_ADMISSION_PAUSED' && (
        <p className="capacity-message" role="status">
          存储检查未通过，请检查数据盘挂载、可用空间和监测心跳。已接收的任务仍可查询或取消。
        </p>
      )}
      {cluster && <ClusterCapacityView value={cluster} />}
      {controllerOnly && (
        <p className="capacity-message">
          任务由 Kubernetes 资源池分配。当前接口仅提供控制器本机预算，集群队列数据暂不可用。
        </p>
      )}
      {(cluster || controllerOnly) && maintenance && (
        <section
          id="cluster-inspection"
          className="section-panel local-maintenance capacity-details"
          aria-label="集群运行时检查"
        >
          <h2>集群运行时检查</h2>
          <RuntimeInspectionNotice status={inspected} busy={probing} onCheck={() => void onProbe(false, true)} />
          {system.hardware_scope === 'controller' && (
            <dl>
              {benchmarks.map((item) => {
                const state = item.runtime_inspection
                const ready =
                  item.backends.some((backend) => backend.available) &&
                  item.tasks.some((task) => task.available !== false)
                const reason = item.backends[0]?.reason || item.tasks.find((task) => task.reason)?.reason
                return (
                  <div className="capacity-device" key={item.id}>
                    <dt>{item.name}</dt>
                    <dd>
                      {state?.refreshing
                        ? state.phase === 'QUEUED'
                          ? '排队中'
                          : '检查中'
                        : state?.error || (!state?.checked_at ? '尚未检查' : ready ? '就绪' : reason || '未就绪')}
                      {state?.stale && ' · 保留结果'}
                      {state?.task_id && <small> · 任务 {state.task_id}</small>}
                    </dd>
                  </div>
                )
              })}
            </dl>
          )}
        </section>
      )}
      {local && snapshot && (
        <div className="capacity-content">
          {maintenance && (
            <section id="local-maintenance" className="section-panel local-maintenance" aria-label="本机维护">
              <h2>本机维护</h2>
              <RuntimeInspectionNotice status={inspected} busy={probing} onCheck={() => void onProbe()} />
              <nav aria-label="本机维护工具" className="capacity-actions">
                <a
                  className={'button ' + (!budgetOpen ? 'primary' : 'secondary')}
                  aria-current={!budgetOpen ? 'page' : undefined}
                  href={workspaceHref('system', 'capacity', { panel: 'maintenance', runtime: runtimeId || undefined })}
                >
                  运行时路径
                </a>
                <a
                  className={'button ' + (budgetOpen ? 'primary' : 'secondary')}
                  aria-current={budgetOpen ? 'page' : undefined}
                  href={workspaceHref('system', 'capacity', {
                    panel: 'maintenance',
                    tool: 'budget',
                    runtime: runtimeId || undefined,
                  })}
                >
                  调度预算
                </a>
              </nav>
              <div hidden={budgetOpen}>
                <SystemPanel
                  system={system}
                  benchmarks={benchmarks}
                  runtimeId={runtimeId}
                  selectRuntime={(runtime) =>
                    navigateWorkspace('system', 'capacity', { panel: 'maintenance', runtime }, true)
                  }
                  refresh={refreshOverview}
                  onProbe={onProbe}
                  showNotice={showNotice}
                />
              </div>
              {budgetOpen && hasTaskStatus && (
                <div className="capacity-budget-panel">
                  {dirty && <p className="unsaved-label">有未保存更改</p>}
                  <form onSubmit={(event) => void save(event)}>
                    <fieldset
                      className="capacity-budget"
                      disabled={!ready || busy || saving}
                      aria-describedby="capacity-budget-help"
                    >
                      <legend className="sr-only">本机执行预算</legend>
                      <div className="capacity-options">
                        <label>
                          <span>自动发现 CPU</span>
                          <input
                            type="checkbox"
                            checked={draft?.cpuSlots === 'auto'}
                            onChange={(event) =>
                              changeDraft(
                                'cpuSlots',
                                event.target.checked
                                  ? 'auto'
                                  : String(snapshot?.configured_cpu_slots ?? snapshot?.cpu_slots ?? ''),
                              )
                            }
                          />
                        </label>
                        <label>
                          <span>CPU 总预算</span>
                          <input
                            type="number"
                            min="1"
                            step="1"
                            required
                            disabled={draft?.cpuSlots === 'auto'}
                            value={draft?.cpuSlots === 'auto' ? (snapshot?.cpu_slots ?? '') : (draft?.cpuSlots ?? '')}
                            onChange={(event) => changeDraft('cpuSlots', event.target.value)}
                          />
                        </label>
                        <label>
                          <span>原生执行每任务 CPU 自动</span>
                          <input
                            type="checkbox"
                            checked={draft?.executionCpuSlots === 'auto'}
                            onChange={(event) =>
                              changeDraft(
                                'executionCpuSlots',
                                event.target.checked ? 'auto' : String(snapshot?.execution_cpu_slots ?? ''),
                              )
                            }
                          />
                        </label>
                        <label>
                          <span>原生执行每任务 CPU（评测、合成、模型验证、采集）</span>
                          <input
                            type="number"
                            min="1"
                            step="1"
                            required
                            disabled={draft?.executionCpuSlots === 'auto'}
                            value={
                              draft?.executionCpuSlots === 'auto'
                                ? (snapshot?.execution_cpu_slots ?? '')
                                : (draft?.executionCpuSlots ?? '')
                            }
                            onChange={(event) => changeDraft('executionCpuSlots', event.target.value)}
                          />
                        </label>
                        <label>
                          <span>服务任务每任务 CPU（导入导出、资源检查）</span>
                          <input
                            type="number"
                            min="1"
                            step="1"
                            required
                            value={draft?.taskCpuSlots ?? ''}
                            onChange={(event) => changeDraft('taskCpuSlots', event.target.value)}
                          />
                        </label>
                        {(
                          [
                            ['memoryMiB', 'RAM 总预算（MiB）', 'auto', snapshot?.memory_mib],
                            ['ephemeralStorageMiB', '临时存储总预算（MiB）', 'auto', snapshot?.ephemeral_storage_mib],
                            ['taskMemoryMiB', '每任务 RAM（MiB）', 'auto', null],
                            ['taskEphemeralStorageMiB', '每任务临时存储（MiB）', 'auto', null],
                            ['taskGpuMemoryMiB', '每 GPU 任务最低显存（MiB）', 'whole_device', null],
                          ] as const
                        ).map(([field, label, automatic, effective]) => (
                          <label key={field}>
                            <span>{label}</span>
                            <select
                              aria-label={`${label}模式`}
                              value={draft?.[field] === automatic ? automatic : 'manual'}
                              onChange={(event) =>
                                changeDraft(
                                  field,
                                  event.target.value === automatic ? automatic : String(effective ?? ''),
                                )
                              }
                            >
                              <option value={automatic}>
                                {automatic === 'whole_device'
                                  ? '预留整卡显存'
                                  : effective == null
                                    ? '按 CPU 比例自动分配'
                                    : '自动发现'}
                              </option>
                              <option value="manual">手动预算</option>
                            </select>
                            <input
                              type="number"
                              min="1"
                              step="1"
                              required
                              disabled={draft?.[field] === automatic}
                              aria-label={label}
                              value={draft?.[field] === automatic ? (effective ?? '') : (draft?.[field] ?? '')}
                              onChange={(event) => changeDraft(field, event.target.value)}
                            />
                          </label>
                        ))}
                        <label>
                          <span>GPU 空闲显存门槛（MiB）</span>
                          <input
                            type="number"
                            min="0"
                            step="1"
                            required
                            value={draft?.gpuMinFreeMemoryMiB ?? ''}
                            onChange={(event) => changeDraft('gpuMinFreeMemoryMiB', event.target.value)}
                          />
                        </label>
                        <label>
                          <span>自动发现 GPU</span>
                          <input
                            type="checkbox"
                            checked={draft?.gpuDevices === 'auto'}
                            onChange={(event) =>
                              changeDraft(
                                'gpuDevices',
                                event.target.checked
                                  ? 'auto'
                                  : (snapshot?.gpu_devices?.map((device) => device.uuid).join(', ') ?? ''),
                              )
                            }
                          />
                        </label>
                        <label className="capacity-gpu-input">
                          <span>手动 GPU 池（逗号分隔 UUID 或设备索引；留空关闭）</span>
                          <input
                            type="text"
                            disabled={draft?.gpuDevices === 'auto'}
                            value={draft?.gpuDevices === 'auto' ? '' : (draft?.gpuDevices ?? '')}
                            placeholder={
                              draft?.gpuDevices === 'auto' ? '使用当前获分配的全部可见设备' : 'GPU-… 或 0, 1, 2'
                            }
                            onChange={(event) => changeDraft('gpuDevices', event.target.value)}
                          />
                        </label>
                      </div>
                    </fieldset>
                    <details id="capacity-budget-help" className="capacity-help">
                      <summary>预算规则</summary>
                      <p>
                        每个任务同时预留 CPU、RAM、临时存储和所需整卡 GPU。原生 CPU 自动预算按 GPU 池数量均分；无 GPU
                        时每任务一个 CPU。自动内存预算按任务 CPU 占比划分，属于调度预算，并非模型实测峰值；可信执行
                        profile 和模型最低需求不能被这里的较小配置覆盖。GPU 空闲显存门槛仅检查启动条件。RAM
                        与临时存储在本机采用合作式记账，不强制限制进程使用量，也不保证不会 OOM。
                      </p>
                    </details>
                    {dirty && !configuration && (
                      <p className="capacity-message error" role="alert">
                        CPU、RAM、临时存储和最低显存预算须为正整数，每任务预算不能超过手动总预算；显存门槛可为 0，GPU
                        列表须使用不重复的 UUID 或非负设备索引。
                      </p>
                    )}
                    <div className="capacity-save-row">
                      <p>
                        {draining
                          ? '正在停止接单，执行容量已锁定。'
                          : busy
                            ? '有活动或等待任务时无法修改，请等待队列空闲。'
                            : !ready
                              ? '容量状态可用后才能修改。'
                              : null}
                      </p>
                      <button
                        className="button primary"
                        type="submit"
                        disabled={!ready || busy || loading || saving || !dirty || !configuration}
                      >
                        {saving ? <LoaderCircle size={16} className="spin" /> : <Save size={16} />}{' '}
                        {saving ? '保存中…' : '保存容量'}
                      </button>
                    </div>
                    {saveMessage && (
                      <p
                        className={`capacity-message ${saveMessage.error ? 'error' : 'success'}`}
                        role={saveMessage.error ? 'alert' : 'status'}
                      >
                        {saveMessage.text}
                      </p>
                    )}
                  </form>
                </div>
              )}
            </section>
          )}
          {snapshot.status === 'unavailable' && (
            <p className="capacity-message error" role="status">
              本机执行服务暂不可用。
            </p>
          )}
          {draining && (
            <p className="capacity-message" role="status">
              正在等待已接收的任务收尾。
            </p>
          )}
          {paused && (
            <p className="capacity-message" role="status">
              {snapshot.execution_gate?.reason || '资源保护已暂停任务执行。'}
            </p>
          )}
          {snapshot.gpu_discovery_error && (
            <p className="capacity-message error" role="status">
              GPU 探测失败：{snapshot.gpu_discovery_error}
            </p>
          )}
          {inspected?.error && !maintenance && (
            <p className="capacity-message error" role="status">
              运行时探测未完成 · {inspected.error}{' '}
              <a href={workspaceHref('system', 'capacity', { panel: 'maintenance' })}>查看探测</a>
            </p>
          )}
          {!!problems.length && (
            <div className="capacity-problems">
              <p className="runtime-reason">
                上次探测 ·{' '}
                {inspected?.checked_at && new Date(inspected.checked_at).toLocaleString('zh-CN', { hour12: false })}
                {inspected?.stale && ' · 保留结果'}
              </p>
              {showProblem(problems[0])}
              {problems.length > 1 && (
                <details>
                  <summary>另有 {problems.length - 1} 个运行时需处理</summary>
                  {problems.slice(1).map(showProblem)}
                </details>
              )}
            </div>
          )}
          {hasTaskStatus && (
            <>
              <p className="capacity-counts">
                执行中 <strong>{snapshot.active.length}</strong> 排队 <strong>{snapshot.waiting.length}</strong>
              </p>
              {busy && <CapacityLeases active={snapshot.active} waiting={snapshot.waiting} />}
              <p className="capacity-allocation">
                CPU 槽位已预留 {snapshot.cpu_used} / {snapshot.cpu_slots} · GPU 已分配 {gpuBusy} / {gpuDevices.length}
              </p>
              <details className="capacity-details">
                <summary>资源明细</summary>
                <dl>
                  <dt>内存预留</dt>
                  <dd>
                    {formatMemory(snapshot.memory_used_mib)} / {formatMemory(snapshot.memory_mib)}
                  </dd>
                  <dt>临时空间预留</dt>
                  <dd>
                    {formatMemory(snapshot.ephemeral_storage_used_mib)} / {formatMemory(snapshot.ephemeral_storage_mib)}
                  </dd>
                  {gpuDevices.map((device) => (
                    <div className="capacity-device" key={device.uuid}>
                      <dt>
                        GPU {device.index} · {shown(device.name)}
                      </dt>
                      <dd>
                        {snapshot.active.find((task) => task.mode === 'gpu' && task.gpu_index === device.index)
                          ?.run_id || '空闲'}{' '}
                        · 显存预留 {formatMemory(device.memory_reserved_mib)} / {formatMemory(device.memory_total_mib)}
                      </dd>
                    </div>
                  ))}
                  {system.platform && (
                    <>
                      <dt>操作系统</dt>
                      <dd>{system.platform}</dd>
                    </>
                  )}
                  {system.python_version && (
                    <>
                      <dt>控制面 Python</dt>
                      <dd>{system.python_version}</dd>
                    </>
                  )}
                </dl>
              </details>
            </>
          )}
        </div>
      )}
    </section>
  )
}
