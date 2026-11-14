import {useCallback, useEffect, useRef, useState} from 'react'
import {Activity, Clock3, Cpu, LoaderCircle, RefreshCw, Save} from 'lucide-react'
import './ExecutionCapacityPanel.css'

type CpuSlots = 1 | 2
type CapacityTask = {id: string; scope: string; run_id: string; mode: 'cpu_shared' | 'exclusive' | 'gpu'; gpu_index?: number; state?: string}
type CapacitySnapshot = {
  status: 'ready' | 'paused' | 'draining' | 'unavailable'
  execution_gate?: {enabled: boolean; allowed: boolean; reason: string | null}
  accepting: boolean
  cpu_slots: CpuSlots | null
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

async function requestCapacity(signal: AbortSignal, slots?: CpuSlots): Promise<CapacitySnapshot> {
  const response = await fetch(`/api/execution-capacity${slots === undefined ? '' : '/config'}`, {
    method: slots === undefined ? 'GET' : 'PUT',
    signal,
    cache: 'no-store',
    ...(slots === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify({cpu_slots: slots})}),
  })
  if (!response.ok) throw new CapacityRequestError(response.status)
  const value = await response.json() as CapacitySnapshot
  if (!value || !['ready', 'paused', 'draining', 'unavailable'].includes(value.status) || !Array.isArray(value.active) || !Array.isArray(value.waiting)
    || (value.status !== 'unavailable' && value.cpu_slots !== 1 && value.cpu_slots !== 2)) {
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
  const [draft, setDraft] = useState<CpuSlots | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [loadError, setLoadError] = useState('')
  const [saveMessage, setSaveMessage] = useState<{text: string; error?: boolean} | null>(null)
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null)
  const draftRef = useRef<CpuSlots | null>(null)
  const savingRef = useRef(false)
  const readController = useRef<AbortController | null>(null)
  const saveController = useRef<AbortController | null>(null)

  const applySnapshot = useCallback((value: CapacitySnapshot) => {
    setSnapshot(value)
    setUpdatedAt(new Date())
    setLoadError('')
    // A background read must not replace an unsaved choice, including after a conflict.
    if (draftRef.current === value.cpu_slots) draftRef.current = null
    if (draftRef.current === null) setDraft(value.cpu_slots)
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
  const dirty = draft !== null && draft !== snapshot?.cpu_slots
  const save = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!ready || busy || loading || savingRef.current || !dirty || draft === null) return
    savingRef.current = true
    readController.current?.abort()
    const controller = new AbortController()
    saveController.current = controller
    setSaving(true)
    setSaveMessage(null)
    let refreshAfterSave = false
    try {
      const value = await requestCapacity(controller.signal, draft)
      if (controller.signal.aborted) return
      if (value.status !== 'ready' || !value.accepting) throw new CapacityRequestError(503)
      draftRef.current = null
      applySnapshot(value)
      setSaveMessage({text: `已保存：本机 CPU 并发预算为 ${value.cpu_slots}。`})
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

  const changeDraft = (slots: CpuSlots) => {
    draftRef.current = slots === snapshot?.cpu_slots ? null : slots
    setDraft(slots)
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
          <legend>本机 CPU 并发预算{dirty && <span className="unsaved-label">有未保存更改</span>}</legend>
          <div className="capacity-options">{([1, 2] as const).map(slots => <label key={slots} className={draft === slots ? 'selected' : ''}>
            <input type="radio" name="execution-cpu-slots" value={slots} checked={draft === slots} onChange={() => changeDraft(slots)}/>
            <span><strong>{slots} 个任务</strong><small>{slots === 1 ? '按顺序执行' : '允许符合条件的 CPU 任务共享'}</small></span>
          </label>)}</div>
        </fieldset>
        <p id="capacity-budget-help" className="capacity-help">CPU 共享任务遵循上述预算。已验证设备隔离的 ManiSkill 环境检查、原生 PPO 评测和 PPO 生成可各占一张 GPU 并行；其他任务继续排他执行。仅支持本机调度。</p>
        <div className="capacity-save-row">
          <p>{draining ? '正在停止接单，执行容量已锁定。' : busy ? '有活动或等待任务时无法修改，请等待队列空闲。' : !ready ? '容量状态可用后才能修改。' : dirty ? '刷新状态会保留尚未保存的选择。' : '队列空闲时可调整预算。'}</p>
          <button className="button primary" type="submit" disabled={!ready || busy || loading || saving || !dirty}>{saving ? <LoaderCircle size={15} className="spin"/> : <Save size={15}/>} {saving ? '保存中…' : '保存容量'}</button>
        </div>
        {saveMessage && <p className={`capacity-message ${saveMessage.error ? 'error' : 'success'}`} role={saveMessage.error ? 'alert' : 'status'}>{saveMessage.text}</p>}
      </form>
      {hasTaskStatus && snapshot && <div className="capacity-tasks"><CapacityTasks title="活动任务" tasks={snapshot.active}/><CapacityTasks title="等待任务" tasks={snapshot.waiting} waiting/></div>}
      <p className="capacity-updated">{updatedAt ? `最近读取 ${updatedAt.toLocaleTimeString('zh-CN', {hour12: false})}` : '尚未取得容量状态'}{busy || paused ? ' · 活动、等待或资源暂停期间每 5 秒刷新' : ' · 可手动刷新查看新任务'}</p>
    </div>
  </section>
}
