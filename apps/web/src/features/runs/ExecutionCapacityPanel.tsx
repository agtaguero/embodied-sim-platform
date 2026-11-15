import {useCallback, useEffect, useRef, useState} from 'react'
import {Activity, Clock3, Cpu, LoaderCircle, RefreshCw, Save} from 'lucide-react'
import './ExecutionCapacityPanel.css'
import {parseCapacityDraft, type CapacityConfiguration, type CapacityDraft} from './executionCapacityConfig'

type CapacityTask = {id: string; scope: string; run_id: string; mode: 'cpu_shared' | 'exclusive' | 'gpu'; gpu_index?: number; state?: string}
type CapacitySnapshot = {
  status: 'ready' | 'paused' | 'draining' | 'unavailable'
  execution_gate?: {enabled: boolean; allowed: boolean; reason: string | null}
  accepting: boolean
  cpu_slots: number | null
  gpu_min_free_memory_mib: number | null
  owner_id: string | null
  configuration_version: number | null
  active: CapacityTask[]
  waiting: CapacityTask[]
  exclusive_mode: string
  multi_node: false
  gpu_parallelism: boolean
  gpu_devices?: Array<{index: number; uuid: string; name: string}>
}

class CapacityRequestError extends Error {
  constructor(public status: number) {
    super(status === 409 ? '已有活动或等待任务，或服务正在停止接单，暂时无法保存。请刷新状态后重试。'
      : status === 503 ? '本机执行服务暂不可用，请刷新状态后重试。'
      : `执行容量请求失败（HTTP ${status}），请稍后重试。`)
  }
}

async function requestCapacity(signal: AbortSignal, configuration?: CapacityConfiguration): Promise<CapacitySnapshot> {
  const response = await fetch(`/api/execution-capacity${configuration === undefined ? '' : '/config'}`, {
    method: configuration === undefined ? 'GET' : 'PUT',
    signal,
    cache: 'no-store',
    ...(configuration === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(configuration)}),
  })
  if (!response.ok) throw new CapacityRequestError(response.status)
  const value = await response.json() as CapacitySnapshot
  if (!value || !['ready', 'paused', 'draining', 'unavailable'].includes(value.status) || !Array.isArray(value.active) || !Array.isArray(value.waiting)
    || (value.status !== 'unavailable' && (!Number.isSafeInteger(value.cpu_slots) || value.cpu_slots! < 1
      || !Number.isSafeInteger(value.gpu_min_free_memory_mib) || value.gpu_min_free_memory_mib! < 0))) {
    throw new Error('执行容量状态无法读取，请刷新后重试。')
  }
  return value
}

const scopeLabels: Record<string, string> = {
  generation: '数据合成', resource_generation: '资源生成', resource_evaluation: '资源评测',
  model_generation: '模型生成', model_validation: '模型验证', model_evaluation: '模型评测',
  protocol_execution: '协议执行', training: '模型训练', capture: '示范采集', run: '运行任务',
}

function CapacityTasks({title, tasks, waiting}: {title: string; tasks: CapacityTask[]; waiting?: boolean}) {
  return <div className="capacity-task-group">
    <h3>{waiting ? <Clock3 size={15}/> : <Activity size={15}/>} {title}<span>{tasks.length}</span></h3>
    {tasks.length ? <ul>{tasks.map(task => <li key={task.id}>
      <div className="capacity-task-heading"><strong>{scopeLabels[task.scope] || task.scope}</strong><span className={`capacity-mode ${task.mode === 'exclusive' ? 'exclusive' : ''}`}>{task.mode === 'cpu_shared' ? 'CPU 共享' : task.mode === 'gpu' ? `GPU ${task.gpu_index ?? '待分配'}` : '排他'}</span></div>
      <div className="capacity-task-id"><span>任务 ID</span><code>{task.run_id}</code></div>
      <small>{task.scope} · {waiting ? '等待执行' : task.state === 'releasing' ? '正在回收，仍占用容量' : '执行中'}</small>
    </li>)}</ul> : <p className="capacity-empty">{waiting ? '暂无等待任务' : '暂无活动任务'}</p>}
  </div>
}

export default function ExecutionCapacityPanel() {
  const [snapshot, setSnapshot] = useState<CapacitySnapshot | null>(null)
  const [draft, setDraft] = useState<CapacityDraft | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [saveMessage, setSaveMessage] = useState<{text: string; error?: boolean} | null>(null)
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null)
  const draftRef = useRef<CapacityDraft | null>(null)
  const savingRef = useRef(false)
  const readController = useRef<AbortController | null>(null)
  const saveController = useRef<AbortController | null>(null)

  const applySnapshot = useCallback((value: CapacitySnapshot) => {
    setSnapshot(value)
    setUpdatedAt(new Date())
    setLoadError('')
    // A background read must not replace an unsaved choice, including after a conflict.
    const saved = {cpuSlots: String(value.cpu_slots ?? ''),
      gpuMinFreeMemoryMiB: String(value.gpu_min_free_memory_mib ?? ''),
      gpuDevices: value.gpu_devices?.map(device => device.uuid).join(', ') ?? ''}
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
      if (!controller.signal.aborted) setLoadError(error instanceof CapacityRequestError ? error.message : '无法读取执行容量，请检查本机服务后刷新。')
    } finally {
      if (!controller.signal.aborted) setLoading(false)
    }
  }, [applySnapshot])

  useEffect(() => {
    void refresh()
    return () => {readController.current?.abort(); saveController.current?.abort()}
  }, [refresh])

  const busy = !!snapshot && (snapshot.active.length > 0 || snapshot.waiting.length > 0)
  const paused = snapshot?.status === 'paused'
  useEffect(() => {
    if (!busy && !paused) return
    const timer = window.setInterval(() => {
      if (!readController.current || readController.current.signal.aborted || !loading) void refresh()
    }, 5000)
    return () => window.clearInterval(timer)
  }, [busy, paused, loading, refresh])

  const draining = snapshot?.status === 'draining'
  const hasTaskStatus = snapshot?.status === 'ready' || paused || draining
  const ready = snapshot?.status === 'ready' && snapshot.accepting && !loadError
  const configuration = draft ? parseCapacityDraft(draft) : null
  const dirty = draft !== null && (draft.cpuSlots !== String(snapshot?.cpu_slots ?? '')
    || draft.gpuMinFreeMemoryMiB !== String(snapshot?.gpu_min_free_memory_mib ?? '')
    || draft.gpuDevices !== (snapshot?.gpu_devices?.map(device => device.uuid).join(', ') ?? ''))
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
      if (value.status !== 'ready' || !value.accepting) throw new CapacityRequestError(503)
      draftRef.current = null
      applySnapshot(value)
      setSaveMessage({text: `已保存：CPU 并发预算 ${value.cpu_slots}，GPU 池 ${value.gpu_devices?.length ?? 0} 张，空闲显存门槛 ${value.gpu_min_free_memory_mib} MiB。`})
    } catch (error) {
      if (controller.signal.aborted) return
      setSaveMessage({text: error instanceof CapacityRequestError ? error.message : '保存结果尚未确认，请刷新状态后核对。', error: true})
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
    const next = {...draft, [field]: value}
    draftRef.current = next
    setDraft(next)
    setSaveMessage(null)
  }
  const exclusiveActive = snapshot?.active.some(task => task.mode === 'exclusive')

  return <section className="section-panel execution-capacity-panel" aria-labelledby="execution-capacity-title">
    <div className="section-heading">
      <div><h2 id="execution-capacity-title"><Cpu size={18}/>执行容量</h2><p>配置本机并发预算，查看活动与等待任务</p></div>
      <button type="button" className="button secondary" disabled={loading || saving} onClick={() => {setSaveMessage(null); void refresh()}}><RefreshCw size={14} className={loading ? 'spin' : ''}/>刷新容量</button>
    </div>
    <div className="capacity-content">
      {loadError && <p className="capacity-message error" role="alert">{loadError}{snapshot ? ' 下方显示上次读取的状态，暂时无法修改。' : ''}</p>}
      {!snapshot && !loadError && <p className="capacity-loading" role="status"><LoaderCircle size={16} className="spin"/>正在读取执行容量…</p>}
      {snapshot?.status === 'unavailable' && <p className="capacity-message error" role="status">本机执行服务暂不可用。服务就绪后，请刷新容量。</p>}
      {draining && <p className="capacity-message error" role="status">正在停止接单，等待任务收尾。当前不接受新任务，也无法修改执行容量。</p>}
      {paused && <p className="capacity-message" role="status">资源保护已暂停任务执行，网页和结果查询仍可使用。条件恢复后自动继续排队任务。{snapshot?.execution_gate?.reason && <>原因：{snapshot.execution_gate.reason}</>}</p>}
      <div className="capacity-summary">
        <div><span>已保存 CPU 并发预算</span><strong>{snapshot?.cpu_slots ?? '—'}<small>个任务</small></strong></div>
        <div><span>活动任务</span><strong>{hasTaskStatus && snapshot ? snapshot.active.length : '—'}<small>{exclusiveActive ? '排他占用中' : '个任务'}</small></strong></div>
        <div><span>等待任务</span><strong>{hasTaskStatus && snapshot ? snapshot.waiting.length : '—'}<small>个任务</small></strong></div>
      </div>
      <p className="capacity-help">{snapshot?.gpu_devices?.length ? `GPU 设备池：${snapshot.gpu_devices.map(device => `GPU ${device.index} (${device.name})`).join('、')}。每张卡同时分配一个任务。` : 'GPU 设备池尚未启用，GPU 任务保持串行。'}</p>
      <form onSubmit={event => void save(event)}>
        <fieldset className="capacity-budget" disabled={!ready || busy || saving || loading} aria-describedby="capacity-budget-help">
          <legend>本机执行预算{dirty && <span className="unsaved-label">有未保存更改</span>}</legend>
          <div className="capacity-options">
            <label><span>CPU 并发任务数</span><input type="number" min="1" step="1" required
              value={draft?.cpuSlots ?? ''} onChange={event => changeDraft('cpuSlots', event.target.value)}/></label>
            <label><span>GPU 空闲显存门槛（MiB）</span><input type="number" min="0" step="1" required
              value={draft?.gpuMinFreeMemoryMiB ?? ''} onChange={event => changeDraft('gpuMinFreeMemoryMiB', event.target.value)}/></label>
            <label className="capacity-gpu-input"><span>GPU 池（逗号分隔 UUID 或设备索引；留空关闭）</span>
              <input type="text" value={draft?.gpuDevices ?? ''} placeholder="GPU-… 或 0, 1, 2"
                onChange={event => changeDraft('gpuDevices', event.target.value)}/></label>
          </div>
        </fieldset>
        <p id="capacity-budget-help" className="capacity-help">CPU 共享任务遵循上述预算。支持设备隔离的 ManiSkill 环境检查、原生 PPO 评测和 PPO 生成可各占一张 GPU 并行；其他任务继续排他执行。显存门槛只筛选当前空闲设备，不预留任务显存。仅支持本机调度。</p>
        {dirty && !configuration && <p className="capacity-message error" role="alert">CPU 数量须为正整数，显存门槛须为非负整数，GPU 列表须使用不重复的 UUID 或非负设备索引。</p>}
        <div className="capacity-save-row">
          <p>{draining ? '正在停止接单，执行容量已锁定。' : busy ? '有活动或等待任务时无法修改，请等待队列空闲。' : !ready ? '容量状态可用后才能修改。' : dirty ? '刷新状态会保留尚未保存的选择。' : '队列空闲时可调整预算。'}</p>
          <button className="button primary" type="submit" disabled={!ready || busy || loading || saving || !dirty || !configuration}>{saving ? <LoaderCircle size={15} className="spin"/> : <Save size={15}/>} {saving ? '保存中…' : '保存容量'}</button>
        </div>
        {saveMessage && <p className={`capacity-message ${saveMessage.error ? 'error' : 'success'}`} role={saveMessage.error ? 'alert' : 'status'}>{saveMessage.text}</p>}
      </form>
      {hasTaskStatus && snapshot && <div className="capacity-tasks"><CapacityTasks title="活动任务" tasks={snapshot.active}/><CapacityTasks title="等待任务" tasks={snapshot.waiting} waiting/></div>}
      <p className="capacity-updated">{updatedAt ? `最近读取 ${updatedAt.toLocaleTimeString('zh-CN', {hour12: false})}` : '尚未取得容量状态'}{busy || paused ? ' · 活动、等待或资源暂停期间每 5 秒刷新' : ' · 可手动刷新查看新任务'}</p>
    </div>
  </section>
}
