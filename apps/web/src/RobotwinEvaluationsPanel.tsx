import {workspaceHref} from './workspace-navigation'
import {useEffect, useRef, useState} from 'react'
import {Bot, Camera, FileCheck2, LoaderCircle, Play, RefreshCw, ShieldCheck, Square} from 'lucide-react'
import {isRobotwinModel} from './external-models'
import './RobotwinEvaluationsPanel.css'

type Page<T> = {items: T[]; total: number; offset?: number; limit?: number}
type Plan = {id: string; name: string; protocol_id: string; plan_sha256: string; archived: boolean; executable: boolean}
type BilateralModel = {id?: string; algorithm: string; io_profile_id?: string; manifest_sha256?: string; identity_sha256?: string; name: string; status: string; reasons: string[]; error?: string; execution_profile: string; can_validate?: boolean}
type Options = {
  protocol_id: string
  plans: Page<Plan>
  models: {items: BilateralModel[]; configured: boolean; reasons: string[]}
  capacity: {active_count: number; waiting_count: number; accepting: boolean; [key: string]: unknown}
}
type Stream = {
  stream_id: string; configuration_id: string; eval_seed: number; task_id: string; difficulty: string
  requested_slots: number; full_denominator: number; scored: number; success: number; failure: number; rejected: number; unexecuted: number
  status: string; can_execute: boolean; can_resume: boolean; can_cancel: boolean; reasons: string[]
  run_id?: string; next_seed?: number; zero_action_streak?: number; model_sha256?: string; runtime_sha256?: string; budget?: Record<string, unknown>
}
type Preview = {
  plan_id: string; plan_name: string; model_id: string; model_name: string; protocol_id: string; classification: string
  requested_cases: number; official_denominator: number; ready: boolean; reasons: string[]; streams: Stream[]
  [key: string]: unknown
}
type Execution = {
  id: string; name: string; plan_id: string; model_id: string; model_name: string; created_at: string; classification: string; status: string
  requested_cases: number; official_denominator: number; scored: number; success: number; failure: number; rejected: number; unexecuted: number
  reasons: string[]; streams: Stream[]; [key: string]: unknown
}
type Candidate = {candidate_seed: number; attempt: number; slot_index: number; run_id: string; stage: string; status: string; outcome: string | null; returned_actions: number | null; success: boolean | null}
type CandidateDetail = {attempt: Candidate; events: unknown[]; result: unknown; media: {name: string; url: string; sha256: string}[]}
const base = '/robotwin-executions', size = 20, protocolV2 = 'robotwin-easy-hard.v2'
const count = (value?: number | null) => value == null ? '—' : value.toLocaleString('zh-CN')
const failure = (error: unknown) => error instanceof Error ? error.message : '请求失败，请稍后重试'
const encode = encodeURIComponent
const errorText = (value: unknown): string => typeof value === 'string' ? value : Array.isArray(value) ? value.map(errorText).filter(Boolean).join('；')
  : value && typeof value === 'object' ? errorText((value as {message?: unknown; msg?: unknown; reasons?: unknown}).message ?? (value as {msg?: unknown}).msg ?? (value as {reasons?: unknown}).reasons) : ''
async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, {...init, cache: 'no-store', headers: {'Content-Type': 'application/json', ...init?.headers}})
  let value: unknown
  try {value = await response.json()} catch {throw new Error(`服务响应无法解析（HTTP ${response.status}）`)}
  if (!response.ok) throw new Error(errorText((value as {detail?: unknown})?.detail) || errorText(value) || `请求失败（HTTP ${response.status}）`)
  return value as T
}
const kinds: Record<string, string> = {complete: '完整协议', official_subset: '协议子集', custom: '自定义条件'}
const labels: Record<string, string> = {
  READY: '资格通过', BLOCKED: '待满足条件', VALIDATING: '真实前向验证中', REJECTED: '验证未通过', NOT_INSTALLED: '未完整安装', INSTALLED: '已安装 · 待验证',
  RUNNING: '执行中', QUEUED: '排队中', CANCELLING: '正在取消', COMPLETE: '已完成', STOPPED: '已停止', INCOMPLETE: '尚未完成',
  ready: '待执行', queued: '排队中', running: '执行中', cancelling: '正在取消', cancelled: '已取消', interrupted: '中断待恢复', halted: '配置已中止',
  complete: '已完成', completed: '已完成', succeeded: '已完成', failed: '执行异常', pending: '待执行', counted: '已计分', rejected: '候选已拒绝',
  expert_unstable: '专家场景不稳定', expert_error: '专家异常', expert_invalid: '专家判定无效', setup_unstable: '重建场景不稳定', setup_error: '场景重建异常',
  zero_action_error: '首次动作返回前异常', rollout_error: '动作返回后策略异常', task_result: '原生任务结果', prepare_error: '模型准备失败', reset_error: '模型重置失败',
  instruction_error: '指令生成失败', worker_error: '执行进程故障',
}

function Status({value}: {value: string}) {
  const style = ['READY', 'COMPLETE', 'complete', 'completed', 'succeeded', 'counted'].includes(value) ? 'succeeded'
    : ['BLOCKED', 'REJECTED', 'failed', 'halted'].includes(value) ? 'failed'
      : ['RUNNING', 'CANCELLING', 'running', 'VALIDATING', 'cancelling'].includes(value) ? 'running' : 'queued'
  return <span className={`badge status-${style}`}>{labels[value] || value}</span>
}
function Reasons({items, title = '待满足条件'}: {items?: string[]; title?: string}) {
  return items?.length ? <div className="rw-reasons"><strong>{title}</strong><ul>{[...new Set(items)].map((reason, index) => <li key={index}>{reason}</li>)}</ul></div> : null
}
function Pager({offset, total, loading, label, onChange}: {offset: number; total: number; loading?: boolean; label: string; onChange: (value: number) => void}) {
  return <div className="rw-pagination"><button className="text-button" disabled={loading || !offset} onClick={() => onChange(Math.max(0, offset - size))}>上一页{label}</button><span>{total ? offset + 1 : 0}–{Math.min(offset + size, total)} / {count(total)}</span><button className="text-button" disabled={loading || offset + size >= total} onClick={() => onChange(offset + size)}>下一页{label}</button></div>
}
function Metrics({value, full}: {value: {requested_cases?: number; official_denominator?: number; requested_slots?: number; full_denominator?: number; scored?: number; success?: number; failure?: number; rejected?: number; unexecuted?: number}; full?: boolean}) {
  const items = [
    [full ? '此配置完整分母' : '所选配置完整分母', value.full_denominator ?? value.official_denominator],
    ['请求有效位置', value.requested_slots ?? value.requested_cases], ['已计分', value.scored], ['计分成功', value.success], ['计分失败', value.failure], ['拒绝候选', value.rejected], ['请求内未执行', value.unexecuted],
  ] as const
  return <dl className="rw-metrics">{items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{count(value)}</dd></div>)}</dl>
}
function JsonEvidence({title, value}: {title: string; value: unknown}) {
  return <details className="rw-evidence"><summary>{title}</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>
}

export default function RobotwinEvaluationsPanel({active = true, navigation, onNavigate}: {active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const [options, setOptions] = useState<Options | null>(null), [optionsOffset, setOptionsOffset] = useState(0)
  const [optionsLoading, setOptionsLoading] = useState(true), [optionsError, setOptionsError] = useState('')
  const [planId, setPlanId] = useState(''), [modelId, setModelId] = useState(''), [name, setName] = useState('RoboTwin 双臂评测')
  const [preview, setPreview] = useState<Preview | null>(null)
  const [executions, setExecutions] = useState<Page<Execution>>({items: [], total: 0}), [executionOffset, setExecutionOffset] = useState(0)
  const [executionsLoading, setExecutionsLoading] = useState(true), [executionsError, setExecutionsError] = useState('')
  const [executionId, setExecutionId] = useState(''), [execution, setExecution] = useState<Execution | null>(null)
  const [executionLoading, setExecutionLoading] = useState(false), [executionError, setExecutionError] = useState('')
  const [streamId, setStreamId] = useState(''), [candidateOffset, setCandidateOffset] = useState(0)
  const [candidates, setCandidates] = useState<Page<Candidate>>({items: [], total: 0}), [candidatesLoading, setCandidatesLoading] = useState(false), [candidatesError, setCandidatesError] = useState('')
  const [candidateKey, setCandidateKey] = useState(''), [candidateDetail, setCandidateDetail] = useState<CandidateDetail | null>(null), [candidateLoading, setCandidateLoading] = useState(false), [candidateError, setCandidateError] = useState('')
  const [budget, setBudget] = useState('1000'), [wallSeconds, setWallSeconds] = useState('7200'), [candidateWallSeconds, setCandidateWallSeconds] = useState('1800')
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [revision, setRevision] = useState(0)
  const actionController = useRef<AbortController | null>(null), requestKey = useRef({body: '', key: ''}), detailRef = useRef<HTMLDivElement>(null)
  const [linkedPlan, setLinkedPlan] = useState<Plan | null>(null)
  const selectedPlan = options?.plans.items.find(item => item.id === planId) || (linkedPlan?.id === planId ? linkedPlan : undefined)
  const selectedModel = options?.models.items.find(item => item.id === modelId)
  const executionMismatch = !!execution && !!navigation?.get('plan') && execution.plan_id !== navigation.get('plan')
  const selectedExecution = execution?.id === executionId && !executionMismatch ? execution : null
  const stream = selectedExecution?.streams.find(item => item.stream_id === streamId)
  const selectedCandidate = candidates.items.find(item => `${item.candidate_seed}/${item.attempt}` === candidateKey)
  const candidateRevision = selectedCandidate ? `${selectedCandidate.stage}:${selectedCandidate.status}:${selectedCandidate.outcome}:${selectedCandidate.returned_actions}` : ''
  const refresh = () => setRevision(value => value + 1)
  const locationKey = navigation?.toString()
  useEffect(() => {
    if (!active || !navigation) return
    setPlanId(navigation.get('plan') || '')
    setModelId(navigation.get('model') || '')
    setExecutionId(navigation.get('execution') || '')
    setStreamId(navigation.get('stream') || '')
    setCandidateKey(navigation.get('candidate') || '')
  }, [active, locationKey])
  const [workspaceMode, setWorkspaceMode] = useState<'create' | 'history'>(navigation?.get('execution') ? 'history' : 'create')
  useEffect(() => {if (active && navigation?.get('execution')) setWorkspaceMode('history')}, [active, locationKey])

  useEffect(() => {
    if (!active || !planId) return
    const controller = new AbortController()
    void api<{id: string; name: string; archived: boolean; plan: {sha256: string; protocol: {id: string}}}>(`/protocol-plans/${encode(planId)}`, {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted) setLinkedPlan({id: value.id, name: value.name, archived: value.archived, plan_sha256: value.plan.sha256, protocol_id: value.plan.protocol.id, executable: value.plan.protocol.id === protocolV2 && !value.archived})
    }).catch(reason => {if (!controller.signal.aborted) {setLinkedPlan(null); setError('指定计划读取失败：' + failure(reason))}})
    return () => controller.abort()
  }, [active, planId, revision])

  useEffect(() => () => actionController.current?.abort(), [])
  useEffect(() => {setPreview(null)}, [planId, modelId, name, selectedPlan?.plan_sha256, selectedModel?.status, selectedModel?.manifest_sha256, selectedModel?.identity_sha256])

  useEffect(() => {
    if (!active) return
    const controller = new AbortController(); let timer = 0
    setOptionsLoading(true)
    const poll = async () => {
      try {
        const value = await api<Options>(`${base}/options?offset=${optionsOffset}&limit=${size}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        const items = value.models.items.filter(item => item.algorithm === 'pi05-libero' && isRobotwinModel(item))
        setOptions({...value, models: {...value.models, items}}); setOptionsError('')
        setPlanId(old => old || value.plans.items.find(item => item.executable && !item.archived && item.protocol_id === protocolV2)?.id || '')
        setModelId(old => old || items.find(item => item.id && item.status === 'READY')?.id || '')
      } catch (error) {if (!controller.signal.aborted) setOptionsError(failure(error))}
      finally {
        if (!controller.signal.aborted) {setOptionsLoading(false); timer = window.setTimeout(() => void poll(), 5000)}
      }
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, optionsOffset, revision])
  useEffect(() => {
    if (!active) return
    const controller = new AbortController(); setExecutionsLoading(true)
    void api<Page<Execution>>(`${base}?offset=${executionOffset}&limit=${size}`, {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) {setExecutions(value); setExecutionsError('')}})
      .catch(error => {if (!controller.signal.aborted) setExecutionsError(failure(error))})
      .finally(() => {if (!controller.signal.aborted) setExecutionsLoading(false)})
    return () => controller.abort()
  }, [active, executionOffset, revision])
  useEffect(() => {
    if (!active) return
    setExecution(null); setExecutionError('')
    if (!executionId) {setExecutionLoading(false); return}
    const controller = new AbortController(); let timer = 0; setExecutionLoading(true)
    const poll = async () => {
      try {
        const value = await api<Execution>(`${base}/${encode(executionId)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        setExecution(value); setExecutionError('')
        setStreamId(old => old || value.streams[0]?.stream_id || '')
        setExecutions(old => ({...old, items: old.items.map(item => item.id === value.id ? value : item)}))
      } catch (error) {if (!controller.signal.aborted) setExecutionError(failure(error))}
      finally {if (!controller.signal.aborted) {setExecutionLoading(false); timer = window.setTimeout(() => void poll(), 5000)}}
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, executionId, revision])
  useEffect(() => {
    if (!active) return
    setCandidates({items: [], total: 0}); setCandidatesError('')
    if (!executionId || !streamId) {setCandidatesLoading(false); return}
    const controller = new AbortController(); let timer = 0; setCandidatesLoading(true)
    const poll = async () => {
      try {
        const value = await api<Page<Candidate>>(`${base}/${encode(executionId)}/streams/${encode(streamId)}/candidates?offset=${candidateOffset}&limit=${size}`, {signal: controller.signal})
        if (!controller.signal.aborted) {setCandidates(value); setCandidatesError('')}
      } catch (error) {if (!controller.signal.aborted) setCandidatesError(failure(error))}
      finally {if (!controller.signal.aborted) {setCandidatesLoading(false); timer = window.setTimeout(() => void poll(), 5000)}}
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, executionId, streamId, candidateOffset, revision])
  useEffect(() => {
    if (!active) return
    setCandidateDetail(null); setCandidateError('')
    if (!candidateKey || !executionId || !streamId) {setCandidateLoading(false); return}
    const controller = new AbortController(); setCandidateLoading(true)
    void api<CandidateDetail>(`${base}/${encode(executionId)}/streams/${encode(streamId)}/candidates/${candidateKey}`, {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) setCandidateDetail(value)})
      .catch(error => {if (!controller.signal.aborted) setCandidateError(failure(error))})
      .finally(() => {if (!controller.signal.aborted) setCandidateLoading(false)})
    return () => controller.abort()
  }, [active, executionId, streamId, candidateKey, candidateRevision, revision])

  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (actionController.current) return
    const controller = new AbortController(); actionController.current = controller; setBusy(label); setError(''); setNotice('')
    try {await work(controller.signal)} catch (error) {if (!controller.signal.aborted) setError(failure(error))}
    finally {if (!controller.signal.aborted) setBusy(''); if (actionController.current === controller) actionController.current = null}
  }
  const openExecution = (id: string) => {setWorkspaceMode('history'); onNavigate?.({plan: executions.items.find(item => item.id === id)?.plan_id || planId || undefined, execution: id, stream: undefined, attempt: undefined, candidate: undefined}); setExecutionId(id); setStreamId(''); setCandidateOffset(0); setCandidateKey(''); setNotice('')}
  const chooseStream = (id: string) => {onNavigate?.({stream: id, attempt: undefined, candidate: undefined}); setStreamId(id); setCandidateOffset(0); setCandidateKey(''); setCandidateDetail(null)}
  const body = () => {
    if (!selectedPlan || selectedPlan.protocol_id !== protocolV2 || !selectedPlan.executable || selectedPlan.archived) throw new Error('请选择可用的 v2 固定计划；v1 历史不会自动转换。')
    if (!selectedModel || selectedModel.algorithm !== 'pi05-libero' || !isRobotwinModel(selectedModel)) throw new Error('请选择 π0.5 的 RoboTwin 原生双臂模型版本。')
    return {plan_id: planId, model_id: modelId, name: name.trim(), capture: true}
  }
  const previewExecution = () => act('核对计划与执行身份', async signal => {
    const value = await api<Preview>(`${base}/preview`, {method: 'POST', body: JSON.stringify(body()), signal})
    if (!signal.aborted) {setPreview(value); setNotice('已核对固定计划与当前身份。此操作没有加载模型或启动仿真。')}
  })
  const createExecution = () => act('创建双臂执行记录', async signal => {
    const payload = JSON.stringify(body())
    if (requestKey.current.body !== payload) requestKey.current = {body: payload, key: crypto.randomUUID()}
    const value = await api<Execution>(base, {method: 'POST', body: payload, headers: {'Idempotency-Key': requestKey.current.key}, signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; openExecution(value.id); setExecution(value); setExecutionOffset(0); refresh()
    setNotice('执行记录已创建。请在配置详情中设置预算并显式启动。')
  })
  const validateModel = () => act('提交双臂模型真实前向验证', async signal => {
    const value = await api<{id: string; status: string}>(`${base}/models/validate`, {method: 'POST', body: '{}', signal})
    if (!signal.aborted) {setModelId(value.id); setPreview(null); refresh(); setNotice('已提交真实前向验证。任务经排他队列获得容量后加载模型，验证通过前不开放执行。')}
  })
  const cancelValidation = (id: string) => act('取消双臂模型验证', async signal => {
    await api(`${base}/models/${encode(id)}/cancel`, {method: 'POST', signal})
    if (!signal.aborted) {refresh(); setNotice('已请求取消验证；执行容量释放后状态会更新。')}
  })
  const command = (action: 'execute' | 'resume' | 'cancel') => act(action === 'cancel' ? '取消当前配置' : action === 'resume' ? '恢复当前配置' : '启动当前配置', async signal => {
    if (!stream) throw new Error('请选择配置')
    const payload = {candidate_budget: Number(budget), wall_seconds: Number(wallSeconds), candidate_wall_seconds: Number(candidateWallSeconds)}
    if (action !== 'cancel' && (!Number.isSafeInteger(payload.candidate_budget) || payload.candidate_budget < 1 || payload.candidate_budget > 100000
      || !Number.isSafeInteger(payload.wall_seconds) || payload.wall_seconds < 10 || payload.wall_seconds > 2592000
      || !Number.isSafeInteger(payload.candidate_wall_seconds) || payload.candidate_wall_seconds < 10 || payload.candidate_wall_seconds > 7200)) throw new Error('候选总预算须为 1–100000；配置累计时间须为 10–2592000 秒；单候选时间须为 10–7200 秒，均填写整数。')
    await api(`${base}/${encode(executionId)}/streams/${encode(stream.stream_id)}/${action}`, {method: 'POST', ...(action === 'cancel' ? {} : {body: JSON.stringify(payload)}), signal})
    if (!signal.aborted) {refresh(); setNotice(action === 'cancel' ? '已请求取消当前配置。等待旧进程退出并完成清理后才能恢复。' : action === 'resume' ? '已提交恢复。保留已计分结果、实际种子与 RNG 链；恢复不会刷新累计预算。' : '已提交当前配置。实际执行状态与候选账本会自动更新。')}
  })
  const canPreview = !!selectedPlan?.executable && !selectedPlan.archived && selectedPlan.protocol_id === protocolV2 && !!selectedModel && !optionsError
  const canCreate = canPreview && selectedModel?.status === 'READY' && preview?.ready && preview.plan_id === planId && preview.model_id === modelId
  const canValidate = options?.models.configured && options.models.items.some(item => item.can_validate) && !optionsError
  const capacity = options?.capacity

  return <section id="robotwin-evaluations" className="section-panel robotwin-evaluations" aria-label="RoboTwin 原生双臂工作台">
    <div className="section-heading"><div><h2><Bot size={18}/>π0.5 · RoboTwin 原生双臂工作台</h2><p>π0.5 的独立 checkpoint 与执行 profile · 三路相机 · 双臂 14 维关节动作</p></div><button className="icon-button" aria-label="刷新 RoboTwin 工作台" disabled={!!busy} onClick={refresh}><RefreshCw size={16}/></button></div>
    <div className="rw-body">
      <p className="rw-profile-note">此版本仅用于 RoboTwin Aloha-AgileX 双臂执行，单独完成真实前向验证；LIBERO 单臂版本的验证状态不适用于此版本。</p>
      <p className="rw-note">完整协议为 50 任务 × Easy / Hard × 每配置 100 个有效位置，共 10,000 个位置。专家先筛选候选，再用同种子重建评测场景；候选种子与位置序号分别记录。</p>
      {error && <p className="rw-error" role="alert">{error}</p>}{notice && <p className="rw-notice" role="status">{notice}</p>}
      {busy && <p className="rw-loading" role="status"><LoaderCircle size={15} className="spin"/>{busy}…</p>}
      <nav className="evaluation-local-tabs" aria-label="Robotwin 工作台区域"><button type="button" aria-pressed={workspaceMode === 'create'} onClick={() => setWorkspaceMode('create')}>创建执行</button><button type="button" aria-pressed={workspaceMode === 'history'} onClick={() => setWorkspaceMode('history')}>已有执行与结果</button></nav>
      <div hidden={workspaceMode !== 'create'}>
      <fieldset disabled={!!busy}><legend>1 · 固定计划与双臂模型资格</legend>
        {optionsError && <p className="rw-error" role="alert">目录读取失败：{optionsError}。请刷新后再操作。</p>}
        {optionsLoading && !options ? <p className="rw-loading"><LoaderCircle size={15} className="spin"/>正在读取计划与资格…</p> : <>
          <div className="rw-capacity" role="status"><strong>本机执行容量</strong>{capacity ? <span>{capacity.accepting ? '接受排队' : '暂停接单'} · 活动 {count(capacity.active_count)} · 等待 {count(capacity.waiting_count)}</span> : <span>状态尚未读取</span>}<small>真实前向验证和双臂运行使用排他容量；浏览与刷新只读取状态。</small></div>
          {capacity && <JsonEvidence title="查看当前容量详情" value={capacity}/>}
          <div className="rw-form">
            <label>RoboTwin 固定计划<select aria-label="RoboTwin 固定计划" value={planId} onChange={event => {setPlanId(event.target.value); onNavigate?.({plan: event.target.value})}}><option value="">选择已保存的 v2 计划</option>{planId && !selectedPlan && <option value={planId} disabled>指定计划不可用 · {planId}</option>}{linkedPlan?.id === planId && !options?.plans.items.some(item => item.id === planId) && <option value={linkedPlan.id}>{linkedPlan.name} · 指定计划</option>}{options?.plans.items.map(item => <option key={item.id} value={item.id} disabled={!item.executable || item.archived || item.protocol_id !== protocolV2}>{item.name} · {item.protocol_id}{item.archived ? ' · 已归档' : item.protocol_id !== protocolV2 ? ' · 仅历史' : !item.executable ? ' · 不可执行' : ''}</option>)}</select></label>
            <label>双臂模型版本<select aria-label="双臂模型版本" value={modelId} onChange={event => {setModelId(event.target.value); onNavigate?.({model: event.target.value})}}><option value="">选择已登记的双臂模型</option>{modelId && !options?.models.items.some(item => item.id === modelId) && <option value={modelId} disabled>指定版本不可用 · {modelId}</option>}{options?.models.items.filter(item => item.id).map(item => <option key={item.id} value={item.id}>{item.name} · {labels[item.status] || item.status} · {item.id}</option>)}</select></label>
            <label>执行名称<input aria-label="RoboTwin 执行名称" value={name} maxLength={100} onChange={event => setName(event.target.value)}/></label>
            <div className="rw-capture-note"><Camera size={17}/><span>候选首尾图像已开启<small>保留 head、left wrist、right wrist 三路相机。</small></span></div>
          </div>
          <Pager offset={optionsOffset} total={options?.plans.total || 0} loading={optionsLoading} label="计划" onChange={setOptionsOffset}/>
          {!options?.plans.items.length && <p className="rw-empty">暂无可选计划。请在<a href={workspaceHref('evaluation', 'protocols')}>“版本化评测协议与任务集”</a>选择 RoboTwin Easy / Hard v2，预览并保存计划，再刷新此工作台。</p>}
          <p className="rw-muted">当前目录仅提供 v2；旧 v1 记录保留原始身份，不能转换或重新执行。执行前需完成本版本的真实前向与原生场景检查。</p>
          {selectedPlan && <details><summary>固定计划身份</summary><p>协议：<code>{selectedPlan.protocol_id}</code><br/>计划 ID：<code>{selectedPlan.id}</code><br/>计划 SHA256：<code>{selectedPlan.plan_sha256}</code></p></details>}
          <Reasons items={options?.models.reasons} title="双臂模型配置状态"/>
          {!options?.models.items.length && <p className="rw-empty">没有已登记的双臂模型；当前不具备可执行模型资格。</p>}
          {!!options?.models.items.length && <div className="rw-models">{options.models.items.map((item, index) => <article className="rw-model" key={item.id || `installation-${index}`}><div className="rw-heading"><strong>{item.name}</strong><Status value={item.status}/></div><p className="rw-muted">算法：π0.5 · 本体：Aloha-AgileX 双臂<br/>{item.id || '尚未登记'}<br/>{item.execution_profile}</p><Reasons items={[...(item.reasons || []), ...(item.error ? [item.error] : [])]}/>{item.status === 'VALIDATING' && item.id && <button className="button secondary" onClick={() => void cancelValidation(item.id!)}><Square size={13}/>取消此模型验证</button>}</article>)}</div>}
          <div className="rw-actions"><button className="button secondary" disabled={!canValidate} onClick={() => void validateModel()}><ShieldCheck size={15}/>显式验证双臂模型</button><span className="rw-muted">点击后排队加载此双臂 checkpoint；浏览与刷新不会加载模型。</span></div>
          {selectedModel?.status !== 'READY' && modelId && <p className="rw-warning">所选模型尚未通过真实前向验证。执行资格以预览返回的阻塞原因为准。</p>}
          <div className="rw-actions"><button className="button primary" disabled={!canPreview || !name.trim()} onClick={() => void previewExecution()}><FileCheck2 size={15}/>预览双臂执行资格</button><button className="button secondary" disabled={!canCreate || !name.trim()} onClick={() => void createExecution()}>创建固定执行记录</button></div>
        </>}
      </fieldset>

      {preview && <div className="rw-preview" aria-label="RoboTwin 执行预览"><div className="rw-heading"><h3>{preview.plan_name} · {kinds[preview.classification] || preview.classification}</h3><Status value={preview.ready ? 'READY' : 'BLOCKED'}/></div><p>{preview.model_name} · <code>{preview.protocol_id}</code></p><Metrics value={preview}/><Reasons items={preview.reasons}/><p className="rw-muted">创建记录固定计划与模型绑定；只有明确启动配置后才进入真实候选执行。</p><JsonEvidence title="预览中的配置、来源与冻结身份" value={preview}/></div>}

      </div>
      <div hidden={workspaceMode !== 'history'}>
      <div className="rw-history"><h3>2 · 已保存的双臂执行</h3>{executionsError && <p className="rw-error" role="alert">执行列表读取失败：{executionsError}</p>}<label>选择双臂执行<select aria-label="选择双臂执行" value={executionId} disabled={!!busy} onChange={event => openExecution(event.target.value)}><option value="">选择执行记录</option>{selectedExecution?.id === executionId && !executions.items.some(item => item.id === executionId) && <option value={executionId}>指定执行 · {executionId}</option>}{executions.items.map(item => <option key={item.id} value={item.id}>{item.name} · {labels[item.status] || item.status} · {item.id}</option>)}</select></label><Pager offset={executionOffset} total={executions.total} loading={executionsLoading} label="执行" onChange={setExecutionOffset}/>{!executionsLoading && !executions.total && !executionsError && <p className="rw-empty">尚无双臂执行记录。</p>}</div>
      {executionLoading && <p className="rw-loading"><LoaderCircle size={15} className="spin"/>正在读取执行记录…</p>}
      {executionMismatch && <p className="rw-error" role="alert">指定执行不属于链接中的固定计划，请重新选择记录或核对计划 ID。</p>}
      {executionError && <p className="rw-error" role="alert">执行详情读取失败：{executionError}。当前运行按钮已停用，请刷新。</p>}
      {selectedExecution && <div className="rw-execution" aria-label="RoboTwin 执行详情"><div className="rw-heading"><h3>{selectedExecution.name}</h3><Status value={selectedExecution.status}/></div><p>{selectedExecution.model_name} · {kinds[selectedExecution.classification] || selectedExecution.classification}</p><Metrics value={selectedExecution}/><Reasons items={selectedExecution.reasons}/>
        <p className="rw-muted">拒绝候选不消耗有效位置。普通失败及首次动作返回后的策略异常计为失败；未执行位置保留在原分母中，不将子集成绩外推为完整协议成绩。</p>
        <JsonEvidence title="执行记录与来源身份" value={{...selectedExecution, streams: selectedExecution.streams.map(item => ({...item}))}}/>
        <label>配置<select aria-label="RoboTwin 配置" value={streamId} disabled={!!busy} onChange={event => chooseStream(event.target.value)}>{selectedExecution.streams.map(item => <option key={item.stream_id} value={item.stream_id}>{item.task_id} · {item.difficulty} · eval seed {item.eval_seed} · {labels[item.status] || item.status}</option>)}</select></label>
        {stream && <div className="rw-stream" aria-label="RoboTwin 配置详情"><div className="rw-heading"><h3>{stream.task_id} · {stream.difficulty}</h3><Status value={stream.status}/></div><Metrics value={stream} full/><Reasons items={stream.reasons}/><div className="rw-seed"><span>评测种子 <strong>{stream.eval_seed}</strong></span><span>下一候选种子 <strong>{count(stream.next_seed)}</strong></span><span>连续零返回动作异常 <strong>{count(stream.zero_action_streak)} / 5</strong></span></div>
          <fieldset disabled={!!busy || !!executionError}><legend>3 · 配置运行与累计预算</legend><div className="rw-form rw-budget"><label>候选总预算<input aria-label="候选总预算" type="number" min="1" max="100000" step="1" value={budget} onChange={event => setBudget(event.target.value)}/></label><label>配置累计时间上限（秒）<input aria-label="配置累计时间上限" type="number" min="10" max="2592000" step="1" value={wallSeconds} onChange={event => setWallSeconds(event.target.value)}/></label><label>单候选时间上限（秒）<input aria-label="单候选时间上限" type="number" min="10" max="7200" step="1" value={candidateWallSeconds} onChange={event => setCandidateWallSeconds(event.target.value)}/></label></div><p className="rw-muted">预算是累计上限。恢复不会清零，确需继续时须显式增大；五次连续零返回动作异常不能通过恢复绕过。取消后等待旧进程退出，才能重试同种子及恢复 RNG。</p><div className="rw-actions"><button className="button primary" disabled={!stream.can_execute} onClick={() => void command('execute')}><Play size={14}/>启动此配置</button><button className="button secondary" disabled={!stream.can_resume} onClick={() => void command('resume')}><RefreshCw size={14}/>恢复此配置</button><button className="button secondary" disabled={!stream.can_cancel} onClick={() => void command('cancel')}><Square size={14}/>取消此配置</button></div></fieldset>
          <JsonEvidence title="配置预算、模型与运行身份" value={stream}/>
          <h4>候选账本</h4>{candidatesError && <p className="rw-error" role="alert">候选读取失败：{candidatesError}</p>}
          <div className="rw-table-scroll"><table><thead><tr><th>实际种子 / 尝试</th><th>目标位置</th><th>阶段与状态</th><th>原生结果</th><th>返回动作数</th><th>证据</th></tr></thead><tbody>{candidates.items.map(item => <tr key={`${item.candidate_seed}/${item.attempt}`}><td><strong>{item.candidate_seed}</strong><small>attempt {item.attempt}</small></td><td>{item.slot_index + 1}<small>{item.status === 'counted' ? '已占用计分位置' : '尚未计分'}</small></td><td><Status value={item.status}/><small>{item.stage}</small></td><td>{item.outcome ? labels[item.outcome] || item.outcome : '结果待返回'}{item.status === 'counted' && <small>{item.success ? '计分成功' : '计分失败'}</small>}</td><td>{count(item.returned_actions)}</td><td><button className="text-button" aria-label={`查看种子 ${item.candidate_seed} 尝试 ${item.attempt} 证据`} onClick={() => {setCandidateKey(`${item.candidate_seed}/${item.attempt}`); onNavigate?.({candidate: `${item.candidate_seed}/${item.attempt}`}); window.setTimeout(() => detailRef.current?.scrollIntoView({behavior: 'smooth', block: 'nearest'}), 0)}}>首尾图 / 身份</button></td></tr>)}</tbody></table></div>
          {!candidatesLoading && !candidates.items.length && !candidatesError && <p className="rw-empty">此配置尚无候选记录。</p>}<Pager offset={candidateOffset} total={candidates.total} loading={candidatesLoading} label="候选" onChange={setCandidateOffset}/>
          <div ref={detailRef}>{candidateLoading && <p className="rw-loading">正在读取候选证据…</p>}{candidateError && <p className="rw-error" role="alert">候选详情读取失败：{candidateError}</p>}{candidateDetail && <div className="rw-candidate" aria-label="RoboTwin 候选证据"><h4>种子 {candidateDetail.attempt.candidate_seed} · 尝试 {candidateDetail.attempt.attempt}</h4><p className="rw-muted">图像直接来自本候选的三路真实相机。缺失图像保留缺失状态，不补造观测。</p>{candidateDetail.media.length ? <div className="rw-media">{candidateDetail.media.map(item => <figure key={item.name}><a href={item.url} target="_blank" rel="noreferrer"><img src={item.url} alt={`候选 ${candidateDetail.attempt.candidate_seed} ${item.name}`} loading="lazy"/></a><figcaption><strong>{item.name}</strong><code>{item.sha256}</code></figcaption></figure>)}</div> : <p className="rw-empty">此候选尚无可读取的首尾图像。</p>}<JsonEvidence title="候选结果、来源和 RNG 状态" value={{attempt: candidateDetail.attempt, result: candidateDetail.result}}/><JsonEvidence title="候选事件与阶段证据" value={candidateDetail.events}/></div>}</div>
        </div>}
      </div>}
      </div>
    </div>
  </section>
}
