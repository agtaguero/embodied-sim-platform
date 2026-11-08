import {BenchmarkContext, type BenchmarkContextValue} from './BenchmarkContext'
import {navigateWorkspace, registerWorkspaceGuard, workspaceHref} from './workspace-navigation'
import {useEffect, useRef, useState} from 'react'
import {ArrowLeft, Camera, FileCheck2, LoaderCircle, Play, Plus, RefreshCw, ShieldCheck, Square} from 'lucide-react'
import DeleteEvaluationDialog, {DeletedEvaluationNotice, evaluationActive, type EvaluationDeleteTarget} from './DeleteEvaluationDialog'
import {isRobotwinModel} from './external-models'
import {NativeAttemptMedia} from './NativeRunMedia'
import './RobotwinEvaluationsPanel.css'
import './task-workspace.css'

type Page<T> = {items: T[]; total: number; offset?: number; limit?: number}
type Plan = {id: string; name: string; protocol_id: string; plan_sha256: string; archived: boolean; executable: boolean; requested_cases?: number; requested_base_tasks?: number; selected_configurations?: number}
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
  benchmark_context?: BenchmarkContextValue | null
  plan_id: string; plan_name: string; model_id: string; model_name: string; protocol_id: string; classification: string
  requested_cases: number; official_denominator: number; ready: boolean; reasons: string[]; streams: Stream[]
  [key: string]: unknown
}
type Execution = {
  deleted?: boolean; deleted_at?: string | null
  dispatch?: {queued_stream_ids: string[]; skipped_stream_ids: string[]; skipped?: {stream_id: string; reason: 'complete' | 'active' | 'cleanup'}[]}
  benchmark_context?: BenchmarkContextValue | null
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

export function robotwinTaskRoute(params?: URLSearchParams) {
  const page = params?.get('page')
  return page === 'new' ? 'new' : page === 'list' ? 'list' : params?.get('execution') ? 'detail' : params?.get('plan') || params?.get('model') ? 'new' : 'list'
}
export function robotwinBudgetDefaults(value?: Record<string, unknown>) {
  return {candidate_budget: Number(value?.candidate_budget ?? 1000), wall_seconds: Number(value?.wall_seconds ?? 7200), candidate_wall_seconds: Number(value?.candidate_wall_seconds ?? 1800)}
}
const activeStatus = (value?: string) => ['QUEUED', 'RUNNING', 'CANCELLING', 'VALIDATING', 'SUCCEEDED', 'FAILED', 'CANCELLED', 'queued', 'running', 'cancelling'].includes(value || '')
const completedStream = (stream: Stream) => ['complete', 'completed'].includes(stream.status.toLowerCase())
const validBudget = (value: {candidate_budget: number; wall_seconds: number; candidate_wall_seconds: number}) => Number.isSafeInteger(value.candidate_budget) && value.candidate_budget >= 1 && value.candidate_budget <= 100000
  && Number.isSafeInteger(value.wall_seconds) && value.wall_seconds >= 10 && value.wall_seconds <= 2592000
  && Number.isSafeInteger(value.candidate_wall_seconds) && value.candidate_wall_seconds >= 10 && value.candidate_wall_seconds <= 7200
const taskBudgetDefaults = {candidate_budget: '1000', wall_seconds: '7200', candidate_wall_seconds: '1800'}
const pageOffset = (value?: string | null) => value && /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Math.floor(Number(value) / size) * size : 0
const createdTime = (value: string) => Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—'

export default function RobotwinEvaluationsPanel({refreshToken = 0, active = true, navigation, onNavigate: _onNavigate}: {refreshToken?: number; active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const mode = robotwinTaskRoute(navigation), locationKey = navigation?.toString() || ''
  const [deleteTarget, setDeleteTarget] = useState<EvaluationDeleteTarget | null>(null)
  useEffect(() => setDeleteTarget(null), [active, locationKey])
  const executionId = navigation?.get('execution') || '', explicitStreamId = navigation?.get('stream') || ''
  const candidateKey = navigation?.get('candidate') || ''
  const area = ['cases', 'evidence'].includes(navigation?.get('area') || '') ? navigation!.get('area')! : 'run'
  const executionOffset = pageOffset(navigation?.get('offset')), candidateOffset = pageOffset(navigation?.get('caseOffset'))
  const [options, setOptions] = useState<Options | null>(null), [optionsOffset, setOptionsOffset] = useState(0)
  const [optionsLoading, setOptionsLoading] = useState(false), [optionsError, setOptionsError] = useState('')
  const [planId, setPlanId] = useState(navigation?.get('plan') || ''), [modelId, setModelId] = useState(navigation?.get('model') || ''), [name, setName] = useState('Robotwin任务')
  const [step, setStep] = useState(1), [preview, setPreview] = useState<Preview | null>(null)
  const [executions, setExecutions] = useState<Page<Execution>>({items: [], total: 0}), [executionsLoading, setExecutionsLoading] = useState(true), [executionsError, setExecutionsError] = useState('')
  const [execution, setExecution] = useState<Execution | null>(null), [executionLoading, setExecutionLoading] = useState(false), [executionError, setExecutionError] = useState('')
  const [candidates, setCandidates] = useState<Page<Candidate>>({items: [], total: 0}), [candidatesLoading, setCandidatesLoading] = useState(false), [candidatesError, setCandidatesError] = useState('')
  const [candidateDetail, setCandidateDetail] = useState<CandidateDetail | null>(null), [candidateLoading, setCandidateLoading] = useState(false), [candidateError, setCandidateError] = useState('')
  const [budget, setBudget] = useState('1000'), [wallSeconds, setWallSeconds] = useState('7200'), [candidateWallSeconds, setCandidateWallSeconds] = useState('1800')
  const [taskBudget, setTaskBudget] = useState(taskBudgetDefaults)
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [revision, setRevision] = useState(0)
  const [linkedPlan, setLinkedPlan] = useState<Plan | null>(null), [planError, setPlanError] = useState(''), [planLoading, setPlanLoading] = useState(false)
  const [dirty, setDirty] = useState(false), dirtyRef = useRef(false)
  const actionController = useRef<AbortController | null>(null), requestKey = useRef({body: '', key: ''}), budgetIdentity = useRef('')
  const previousMode = useRef(mode)
  const selectedPlan = linkedPlan?.id === planId ? linkedPlan : options?.plans.items.find(item => item.id === planId)
  const selectedModel = options?.models.items.find(item => item.id === modelId)
  const executionMismatch = !!execution && !!navigation?.get('plan') && execution.plan_id !== navigation.get('plan')
  const selectedExecution = execution?.id === executionId && !executionMismatch ? execution : null
  const taskStreams = selectedExecution?.streams || []
  const completedStreams = taskStreams.filter(completedStream).length
  const waitingStreams = taskStreams.filter(item => !completedStream(item) && !activeStatus(item.status)).length
  const queuedStreams = taskStreams.filter(item => item.status.toLowerCase() === 'queued').length
  const runningStreams = taskStreams.filter(item => item.status.toLowerCase() === 'running').length
  const cleanupStreams = taskStreams.filter(item => activeStatus(item.status)).length - queuedStreams - runningStreams
  const taskPayload = {candidate_budget: Number(taskBudget.candidate_budget), wall_seconds: Number(taskBudget.wall_seconds), candidate_wall_seconds: Number(taskBudget.candidate_wall_seconds)}
  const canDispatch = !!selectedExecution && !selectedExecution.deleted && waitingStreams > 0 && !busy && !executionLoading && !executionError && validBudget(taskPayload)
  const stream = explicitStreamId ? selectedExecution?.streams.find(item => item.stream_id === explicitStreamId) : selectedExecution?.streams[0]
  const streamId = stream?.stream_id || ''
  const frozenBudget = robotwinBudgetDefaults(stream?.budget)
  const budgetKey = stream ? JSON.stringify([executionId, streamId, frozenBudget]) : ''
  const selectedCandidate = candidates.items.find(item => `${item.candidate_seed}/${item.attempt}` === candidateKey)
  const candidateRevision = selectedCandidate ? `${selectedCandidate.stage}:${selectedCandidate.status}:${selectedCandidate.outcome}:${selectedCandidate.returned_actions}` : ''
  const refresh = () => setRevision(value => value + 1)
  const markDirty = () => {dirtyRef.current = true; setDirty(true)}
  const go = (values: Record<string, string | undefined>) => navigateWorkspace('evaluation', 'robotwin', values)
  const askDelete = (record: Execution) => setDeleteTarget({id: record.id, name: record.name, kind: '任务', path: `${base}/${encode(record.id)}`, location: locationKey})
  const deleted = () => {setDeleteTarget(null); refresh(); setNotice('已删除任务；已有运行记录和录像保留。'); if (mode === 'detail') {setExecution(null); go({page: 'list'})} else if (executionOffset && executions.items.length === 1) go({page: 'list', offset: String(Math.max(0, executionOffset - size))})}
  const detailGo = (patch: Record<string, string | undefined>) => go({execution: executionId, plan: selectedExecution?.plan_id || navigation?.get('plan') || undefined, stream: streamId || explicitStreamId || undefined, area, candidate: candidateKey || undefined, caseOffset: candidateOffset ? String(candidateOffset) : undefined, ...patch})
  const openExecution = (id: string, savedPlanId?: string) => {setNotice(''); go({execution: id, plan: savedPlanId, area: 'run'})}
  const setSelection = (key: 'plan' | 'model', value: string) => {
    markDirty(); setPreview(null)
    if (key === 'plan') setPlanId(value); else setModelId(value)
    go({page: 'new', plan: key === 'plan' ? value : planId || undefined, model: key === 'model' ? value : modelId || undefined})
  }

  useEffect(() => {
    if (!active) return
    if (mode === 'new') {
      setPlanId(navigation?.get('plan') || ''); setModelId(navigation?.get('model') || '')
      if (previousMode.current !== 'new') {setStep(1); setPreview(null); setName('Robotwin任务'); dirtyRef.current = false; setDirty(false)}
    } else {dirtyRef.current = false; setDirty(false)}
    previousMode.current = mode; setError('')
  }, [active, locationKey, mode])
  useEffect(() => registerWorkspaceGuard(hash => {
    if (!dirtyRef.current || mode !== 'new' || !hash.startsWith('#/evaluation/robotwin')) return true
    const next = new URLSearchParams(hash.split('?')[1] || '')
    return robotwinTaskRoute(next) === 'new' || window.confirm('新任务尚未创建，离开将放弃当前草稿，是否继续？')
  }), [mode])
  useEffect(() => {
    if (!dirty) return
    const unload = (event: BeforeUnloadEvent) => {event.preventDefault(); event.returnValue = ''}
    window.addEventListener('beforeunload', unload); return () => window.removeEventListener('beforeunload', unload)
  }, [dirty])
  useEffect(() => {
    setPreview(null); setStep(previous => previous === 3 ? 2 : previous)
  }, [planId, modelId, selectedPlan?.plan_sha256, selectedModel?.status, selectedModel?.manifest_sha256, selectedModel?.identity_sha256])
  useEffect(() => {
    actionController.current?.abort(); actionController.current = null; setBusy(''); setError('')
    return () => {actionController.current?.abort(); actionController.current = null}
  }, [active, mode, executionId, streamId, planId, modelId, name])
  useEffect(() => {
    if (!stream || budgetIdentity.current === budgetKey) return
    budgetIdentity.current = budgetKey
    setBudget(String(frozenBudget.candidate_budget)); setWallSeconds(String(frozenBudget.wall_seconds)); setCandidateWallSeconds(String(frozenBudget.candidate_wall_seconds))
  }, [budgetKey])
  useEffect(() => setTaskBudget(taskBudgetDefaults), [executionId])

  useEffect(() => {
    if (!active || mode !== 'new') return
    const controller = new AbortController(); let timer = 0
    setOptionsLoading(true); setOptionsError('')
    const load = async () => {
      try {
        const value = await api<Options>(`${base}/options?offset=${optionsOffset}&limit=${size}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        const items = value.models.items.filter(item => item.algorithm === 'pi05-libero' && isRobotwinModel(item))
        setOptions({...value, models: {...value.models, items}}); setOptionsError('')
        if (items.some(item => item.status === 'VALIDATING')) timer = window.setTimeout(() => void load(), 5000)
      } catch (error) {if (!controller.signal.aborted) setOptionsError(failure(error))}
      finally {if (!controller.signal.aborted) setOptionsLoading(false)}
    }
    void load(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, mode, optionsOffset, revision, refreshToken])
  useEffect(() => {
    if (!active || mode !== 'new') return
    if (!planId) {setLinkedPlan(null); setPlanError(''); setPlanLoading(false); return}
    const controller = new AbortController(); setPlanLoading(true); setPlanError('')
    void api<{id: string; name: string; archived: boolean; deleted?: boolean; binding?: {catalog_status: string; planner_status: string}; plan: {sha256: string; protocol: {id: string}; requested_cases: number; requested_base_tasks: number; selected_configurations: number}}>(`/protocol-plans/${encode(planId)}`, {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return
      setLinkedPlan({id: value.id, name: value.name, archived: value.archived, plan_sha256: value.plan.sha256, protocol_id: value.plan.protocol.id, executable: value.plan.protocol.id === protocolV2 && !value.deleted && !value.archived && value.binding?.catalog_status === 'current' && value.binding?.planner_status === 'current', requested_cases: value.plan.requested_cases, requested_base_tasks: value.plan.requested_base_tasks, selected_configurations: value.plan.selected_configurations})
    }).catch(reason => {if (!controller.signal.aborted) {setLinkedPlan(null); setPlanError(failure(reason))}}).finally(() => {if (!controller.signal.aborted) setPlanLoading(false)})
    return () => controller.abort()
  }, [active, mode, planId, revision, refreshToken])
  useEffect(() => {
    if (!active || mode !== 'list') return
    const controller = new AbortController(); setExecutionsLoading(true); setExecutionsError('')
    void api<Page<Execution>>(`${base}?offset=${executionOffset}&limit=${size}`, {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) setExecutions(value)})
      .catch(error => {if (!controller.signal.aborted) setExecutionsError(failure(error))})
      .finally(() => {if (!controller.signal.aborted) setExecutionsLoading(false)})
    return () => controller.abort()
  }, [active, mode, executionOffset, revision, refreshToken])
  useEffect(() => {
    if (!active || mode !== 'detail') return
    const controller = new AbortController(); let timer = 0
    setExecution(old => old?.id === executionId ? old : null); setExecutionError(''); setExecutionLoading(true)
    const load = async () => {
      try {
        const value = await api<Execution>(`${base}/${encode(executionId)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        setExecution(value); setExecutionError('')
        if (activeStatus(value.status) || value.streams.some(item => activeStatus(item.status))) timer = window.setTimeout(() => void load(), 5000)
      } catch (error) {if (!controller.signal.aborted) setExecutionError(failure(error))}
      finally {if (!controller.signal.aborted) setExecutionLoading(false)}
    }
    void load(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, mode, executionId, revision, refreshToken])
  useEffect(() => {
    if (!active || mode !== 'detail' || !streamId || area === 'run' || executionMismatch) return
    const controller = new AbortController(); let timer = 0
    setCandidates({items: [], total: 0}); setCandidatesError(''); setCandidatesLoading(true)
    const load = async () => {
      try {
        const value = await api<Page<Candidate>>(`${base}/${encode(executionId)}/streams/${encode(streamId)}/candidates?offset=${candidateOffset}&limit=${size}`, {signal: controller.signal})
        if (!controller.signal.aborted) {setCandidates(value); setCandidatesError(''); if (activeStatus(stream?.status)) timer = window.setTimeout(() => void load(), 5000)}
      } catch (error) {if (!controller.signal.aborted) setCandidatesError(failure(error))}
      finally {if (!controller.signal.aborted) setCandidatesLoading(false)}
    }
    void load(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, mode, area, executionId, streamId, candidateOffset, revision, stream?.status, executionMismatch, refreshToken])
  useEffect(() => {
    if (!active || mode !== 'detail' || area !== 'evidence') return
    setCandidateDetail(null); setCandidateError('')
    if (!candidateKey || !streamId || executionMismatch) {setCandidateLoading(false); return}
    const controller = new AbortController(); setCandidateLoading(true)
    void api<CandidateDetail>(`${base}/${encode(executionId)}/streams/${encode(streamId)}/candidates/${candidateKey}`, {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) setCandidateDetail(value)})
      .catch(error => {if (!controller.signal.aborted) setCandidateError(failure(error))})
      .finally(() => {if (!controller.signal.aborted) setCandidateLoading(false)})
    return () => controller.abort()
  }, [active, mode, area, executionId, streamId, candidateKey, candidateRevision, revision, executionMismatch, refreshToken])

  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (actionController.current || !active) return
    const controller = new AbortController(); actionController.current = controller; setBusy(label); setError(''); setNotice('')
    try {await work(controller.signal)} catch (error) {if (!controller.signal.aborted) setError(failure(error))}
    finally {if (actionController.current === controller) {actionController.current = null; setBusy('')}}
  }
  const body = () => {
    if (!selectedPlan || selectedPlan.protocol_id !== protocolV2 || !selectedPlan.executable || selectedPlan.archived) throw new Error('请选择身份有效的 RoboTwin v2 方案；历史方案不能自动升级。')
    if (!selectedModel || selectedModel.algorithm !== 'pi05-libero' || !isRobotwinModel(selectedModel)) throw new Error('请选择 π0.5 的 RoboTwin 原生双臂模型版本。')
    return {plan_id: planId, model_id: modelId, name: name.trim(), capture: true}
  }
  const previewExecution = () => act('检查执行资格', async signal => {
    const value = await api<Preview>(`${base}/preview`, {method: 'POST', body: JSON.stringify(body()), signal})
    if (!signal.aborted) setPreview(value)
  })
  const createExecution = () => act('创建任务', async signal => {
    const payload = JSON.stringify(body())
    if (requestKey.current.body !== payload) requestKey.current = {body: payload, key: crypto.randomUUID()}
    const value = await api<Execution>(base, {method: 'POST', body: payload, headers: {'Idempotency-Key': requestKey.current.key}, signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; dirtyRef.current = false; setDirty(false); setExecution(value)
    openExecution(value.id, value.plan_id); setNotice('任务已创建。设置配置预算后即可启动。')
  })
  const validateModel = () => act('提交双臂模型真实前向验证', async signal => {
    const value = await api<{id: string; status: string}>(`${base}/models/validate`, {method: 'POST', body: '{}', signal})
    if (!signal.aborted) {setSelection('model', value.id); refresh(); setNotice('已提交模型验证，完成后重新检查执行资格。')}
  })
  const cancelValidation = (id: string) => act('取消双臂模型验证', async signal => {
    await api(`${base}/models/${encode(id)}/cancel`, {method: 'POST', signal})
    if (!signal.aborted) {refresh(); setNotice('已请求取消验证。')}
  })
  const command = (action: 'execute' | 'resume' | 'cancel') => act(action === 'cancel' ? '取消当前配置' : action === 'resume' ? '恢复当前配置' : '启动当前配置', async signal => {
    if (selectedExecution?.deleted) throw new Error('已删除任务不能再次执行')
    if (!stream || executionError || executionMismatch) throw new Error('请先读取有效的配置状态')
    const payload = {candidate_budget: Number(budget), wall_seconds: Number(wallSeconds), candidate_wall_seconds: Number(candidateWallSeconds)}
    if (action !== 'cancel' && (!Number.isSafeInteger(payload.candidate_budget) || payload.candidate_budget < 1 || payload.candidate_budget > 100000
      || !Number.isSafeInteger(payload.wall_seconds) || payload.wall_seconds < 10 || payload.wall_seconds > 2592000
      || !Number.isSafeInteger(payload.candidate_wall_seconds) || payload.candidate_wall_seconds < 10 || payload.candidate_wall_seconds > 7200)) throw new Error('候选总预算须为 1–100000；累计时间须为 10–2592000 秒；单候选时间须为 10–7200 秒，均填写整数。')
    if (action !== 'cancel' && stream.budget && (payload.candidate_budget < frozenBudget.candidate_budget || payload.wall_seconds < frozenBudget.wall_seconds || payload.candidate_wall_seconds !== frozenBudget.candidate_wall_seconds)) throw new Error('恢复只能提高累计上限，单候选时间保持已保存值。')
    await api(`${base}/${encode(executionId)}/streams/${encode(streamId)}/${action}`, {method: 'POST', ...(action === 'cancel' ? {} : {body: JSON.stringify(payload)}), signal})
    if (!signal.aborted) {refresh(); setNotice(action === 'cancel' ? '已请求取消；进程退出并完成清理后可恢复。' : '已提交当前配置，保留既有计分结果与累计预算。')}
  })
  const dispatchTask = () => {
    if (!canDispatch) return
    return act('提交全部未完成配置', async signal => {
      const value = await api<Execution>(`${base}/${encode(executionId)}/execute`, {method: 'POST', body: JSON.stringify(taskPayload), signal})
      if (signal.aborted) return
      setExecution(value); refresh()
      const dispatch = value.dispatch
      setNotice(dispatch ? dispatch.queued_stream_ids.length
        ? `已加入队列 ${dispatch.queued_stream_ids.length} 个配置，将串行执行；跳过 ${dispatch.skipped_stream_ids.length} 个已完成或活动配置。`
        : `本次没有新增配置入队；已跳过 ${dispatch.skipped_stream_ids.length} 个已完成或活动配置。`
        : '任务调度请求已返回，请查看各配置最新状态确认入队结果。')
    })
  }
  const canPreview = !!selectedPlan?.executable && !selectedPlan.archived && selectedPlan.protocol_id === protocolV2 && !!selectedModel && !optionsError && !planError && !planLoading
  const canCreate = canPreview && selectedModel?.status === 'READY' && preview?.ready && preview.plan_id === planId && preview.model_id === modelId
  const canValidate = options?.models.configured && options.models.items.some(item => item.can_validate) && !optionsError
  const feedback = <>{error && <p className="tw-error" role="alert">{error}</p>}{notice && <p className="tw-note" role="status">{notice}</p>}{busy && <p role="status"><LoaderCircle size={15} className="spin"/>{busy}…</p>}</>

  return <section id="robotwin-evaluations" className="task-workspace robotwin-evaluations rw-body" aria-label="Robotwin任务工作区">
    <div className="tw-toolbar"><div>{mode === 'list' ? <><h2>任务记录</h2><p>使用固定方案和双臂模型创建任务，按配置查看进度与结果。</p></> : <button className="text-button" onClick={() => go({page: 'list'})}><ArrowLeft size={15}/>返回任务列表</button>}</div><div className="tw-actions">{mode !== 'new' && <button className="button primary" onClick={() => go({page: 'new'})}><Plus size={15}/>新建任务</button>}<button className="button secondary" aria-label="刷新 Robotwin任务" disabled={!!busy} onClick={refresh}><RefreshCw size={15}/></button></div></div>
    {mode === 'list' && notice && <p className="tw-note" role="status">{notice}</p>}
    {active && deleteTarget?.location === locationKey && <DeleteEvaluationDialog key={deleteTarget.path} target={deleteTarget} onClose={() => setDeleteTarget(null)} onDeleted={deleted}/>}
    {mode === 'list' && <>{executionsError ? <p className="tw-error" role="alert">任务目录读取失败：{executionsError}</p> : executionsLoading ? <p role="status">正在读取任务记录…</p> : executions.items.length ? <div className="tw-table-scroll"><table className="tw-record-table"><thead><tr><th>任务 / 固定模型</th><th>进度</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>{executions.items.map(item => <tr key={item.id}><td><strong>{item.name}</strong><small>{item.model_name} · {item.model_id?.slice(0, 8)}</small><small>{item.id}</small></td><td>{count(item.scored)} / {count(item.requested_cases)} 已计分</td><td><Status value={item.status}/></td><td>{createdTime(item.created_at)}</td><td><button className="text-button" onClick={() => openExecution(item.id, item.plan_id)}>查看详情</button>{!item.deleted && <button className="text-button delete-run-button" aria-label={`删除任务 ${item.name}`} disabled={!!busy || evaluationActive(item)} title={evaluationActive(item) ? '任务正在执行或清理，结束后可删除' : undefined} onClick={() => askDelete(item)}>删除</button>}</td></tr>)}</tbody></table></div> : <div className="tw-empty"><h3>暂无任务记录</h3><p>新建任务，选择已保存的评测方案和固定模型版本。</p></div>}<Pager offset={executionOffset} total={executions.total} loading={executionsLoading} label="任务" onChange={offset => go({page: 'list', offset: String(offset)})}/></>}
    {mode === 'new' && <article className="tw-card" aria-label="新建 Robotwin任务"><h2>新建任务</h2><ol className="tw-steps">{['方案与模型', '检查资格', '确认创建'].map((title, index) => <li key={title}><button aria-current={step === index + 1 ? 'step' : undefined} disabled={!!busy || index === 1 && !canPreview || index === 2 && !canCreate} onClick={() => setStep(index + 1)}>{index + 1}. {title}</button></li>)}</ol>
      {optionsError ? <p className="tw-error" role="alert">目录读取失败：{optionsError}。请刷新重试。</p> : !options ? <p role="status">正在读取方案与模型…</p> : <>
      {step === 1 && <fieldset disabled={!!busy}><legend>方案与模型</legend><div className="rw-form"><label>评测方案<select aria-label="RoboTwin 固定计划" value={planId} onChange={event => setSelection('plan', event.target.value)}><option value="">选择已保存的 v2 方案</option>{planId && !selectedPlan && <option value={planId} disabled>指定方案不可用 · {planId}</option>}{linkedPlan?.id === planId && !options.plans.items.some(item => item.id === planId) && <option value={linkedPlan.id}>{linkedPlan.name}</option>}{options.plans.items.map(item => <option key={item.id} value={item.id} disabled={!item.executable || item.archived || item.protocol_id !== protocolV2}>{item.name}{item.archived ? ' · 已归档' : !item.executable || item.protocol_id !== protocolV2 ? ' · 不可执行' : ''}</option>)}</select></label><label>双臂模型版本<select aria-label="双臂模型版本" value={modelId} onChange={event => setSelection('model', event.target.value)}><option value="">选择固定模型版本</option>{modelId && !selectedModel && <option value={modelId} disabled>指定版本不可用 · {modelId}</option>}{options.models.items.filter(item => item.id).map(item => <option key={item.id} value={item.id}>{item.name} · {item.id?.slice(0, 8)} · {item.status === 'READY' ? '前向验证通过' : labels[item.status] || item.status}</option>)}</select></label></div>
        <Pager offset={optionsOffset} total={options.plans.total} loading={optionsLoading} label="方案" onChange={setOptionsOffset}/>
        {!options.plans.items.some(item => item.executable && !item.archived && item.protocol_id === protocolV2) && <p className="tw-empty">当前页没有可用方案。<a href={workspaceHref('evaluation', 'protocols', {page: 'new'})}>新建评测方案</a>，选择 RoboTwin v2；已有方案可翻页查找。</p>}
        {planLoading && <p role="status">正在核对方案身份…</p>}{planError && <p className="tw-error" role="alert">指定方案读取失败：{planError}</p>}
        {selectedPlan && <dl className="tw-facts"><div><dt>所选方案</dt><dd>{selectedPlan.name}</dd></div><div><dt>固定协议</dt><dd>{selectedPlan.protocol_id}</dd></div><div><dt>任务 / 配置 / 案例</dt><dd>{count(selectedPlan.requested_base_tasks)} / {count(selectedPlan.selected_configurations)} / {count(selectedPlan.requested_cases)}</dd></div><div><dt>固定模型</dt><dd>{selectedModel ? `${selectedModel.name} · ${selectedModel.id?.slice(0, 8)}` : '尚未选择'}</dd></div></dl>}
        <div className="tw-actions"><button className="button primary" disabled={!canPreview} onClick={() => setStep(2)}>下一步：检查资格</button></div>
        <details><summary>模型资格与管理</summary><p className="tw-note">使用 π0.5 Aloha-AgileX 双臂版本。模型前向验证与任务执行资格分别检查。</p><Reasons items={options.models.reasons}/>{!options.models.items.length && <p>没有已登记的双臂模型。</p>}{options.models.items.map((item, index) => <div key={item.id || index}><strong>{item.name}</strong><p>{item.id || '尚未登记'} · {item.status === 'READY' ? '前向验证通过' : labels[item.status] || item.status}</p><Reasons items={[...(item.reasons || []), ...(item.error ? [item.error] : [])]}/>{item.status === 'VALIDATING' && item.id && <button className="button secondary" onClick={() => void cancelValidation(item.id!)}>取消此模型验证</button>}</div>)}<button className="button secondary" disabled={!canValidate} onClick={() => void validateModel()}><ShieldCheck size={15}/>验证双臂模型</button></details>
      </fieldset>}
      {step === 2 && <>{options.capacity && <p className="tw-note">本机队列：{options.capacity.accepting ? '接受排队' : '暂停接单'} · 活动 {count(options.capacity.active_count)} · 等待 {count(options.capacity.waiting_count)}</p>}<p className="tw-note">检查所选方案与当前模型、环境的执行资格；此步骤不会启动任务。</p><div className="tw-actions"><button className="button secondary" disabled={!!busy} onClick={() => setStep(1)}>返回方案与模型</button><button className="button primary" disabled={!canPreview || !!busy} onClick={() => void previewExecution()}><FileCheck2 size={15}/>检查执行资格</button>{preview && <button className="button primary" disabled={!canCreate || !!busy} onClick={() => setStep(3)}>下一步：确认创建</button>}</div>{preview && <div aria-label="RoboTwin 执行预览"><div className="rw-heading"><h3>{preview.plan_name}</h3><Status value={preview.ready ? 'READY' : 'BLOCKED'}/></div><p>{preview.model_name} · {kinds[preview.classification] || preview.classification}</p><Metrics value={preview}/><BenchmarkContext value={preview.benchmark_context} historical={false}/><Reasons items={preview.reasons}/><JsonEvidence title="资格检查与固定身份" value={preview}/></div>}</>}
      {step === 3 && preview && <fieldset disabled={!!busy}><legend>确认创建</legend><BenchmarkContext value={preview.benchmark_context} historical={false}/><dl className="tw-facts"><div><dt>评测方案</dt><dd>{preview.plan_name}</dd></div><div><dt>固定模型</dt><dd>{preview.model_name} · {modelId.slice(0, 8)}</dd></div><div><dt>请求案例</dt><dd>{count(preview.requested_cases)}</dd></div><div><dt>采集画面</dt><dd><Camera size={14}/>主视角录像＋首尾三相机图像</dd></div></dl><label>任务名称<input aria-label="RoboTwin 执行名称" value={name} maxLength={100} onChange={event => {setName(event.target.value); markDirty()}}/></label><p className="tw-note">创建后进入任务详情；设置预算并启动配置才会运行仿真。</p><div className="tw-actions"><button className="button secondary" onClick={() => setStep(2)}>返回检查资格</button><button className="button primary" disabled={!canCreate || !name.trim()} onClick={() => void createExecution()}>创建任务记录</button></div></fieldset>}
      {feedback}
      </>}
    </article>}
    {mode === 'detail' && <article className="tw-card" aria-label="RoboTwin 执行详情">
      {executionLoading && !selectedExecution && <p role="status">正在读取任务详情…</p>}{executionMismatch && <p className="tw-error" role="alert">此任务不属于链接中的方案，请核对任务与方案 ID。</p>}{executionError && <p className="tw-error" role="alert">任务读取失败：{executionError}。运行操作已停用。</p>}
      {selectedExecution && <><div className="rw-heading"><div><h2>{selectedExecution.name}</h2><p>{selectedExecution.model_name} · {selectedExecution.model_id?.slice(0, 8)} · {kinds[selectedExecution.classification] || selectedExecution.classification}</p></div><Status value={selectedExecution.status}/></div><div className="tw-actions"><a className="text-button" href={workspaceHref('evaluation','comparisons',{plan:selectedExecution.plan_id,source:'robotwin_native',executions:selectedExecution.id})}>加入对比</a></div>
        {selectedExecution.deleted ? <DeletedEvaluationNotice deletedAt={selectedExecution.deleted_at}/> : <div className="tw-actions"><button className="button danger-outline" disabled={!!busy || executionLoading || !!executionError || evaluationActive(selectedExecution)} onClick={() => askDelete(selectedExecution)}>删除任务</button></div>}
        <BenchmarkContext value={selectedExecution.benchmark_context}/><nav className="tw-tabs" aria-label="任务详情区域">{[['run', '运行与进度'], ['cases', '案例与结果'], ['evidence', '身份与证据']].map(([value, title]) => <button key={value} aria-pressed={area === value} onClick={() => detailGo({area: value})}>{title}</button>)}</nav>
      {area === 'run' && <section className="rw-task-dispatch" aria-label="整个任务执行">
        <div className="rw-heading"><h3>整个任务进度</h3><strong>已计分 {count(selectedExecution.scored)} / {count(selectedExecution.requested_cases)} 个有效位置</strong></div>
        <progress aria-label="任务总体计分进度" value={selectedExecution.scored} max={selectedExecution.requested_cases || 1}/>
        <div className="rw-dispatch-counts"><span>完成配置 <b>{completedStreams} / {taskStreams.length}</b></span><span>排队 <b>{queuedStreams}</b></span><span>执行中 <b>{runningStreams}</b></span><span>待调度 <b>{waitingStreams}</b></span>{cleanupStreams > 0 && <span>清理中 <b>{cleanupStreams}</b></span>}</div>
        {!selectedExecution.deleted && <fieldset disabled={!!busy || executionLoading || !!executionError}>
          <p className="tw-note">一次提交全部未完成配置，按队列串行执行。已完成、已排队或正在执行的配置会跳过。</p>
          <details><summary>全部配置执行预算（每配置）</summary><div className="rw-form rw-budget">{([['candidate_budget','每配置候选总预算',1,100000],['wall_seconds','每配置累计时间上限（秒）',10,2592000],['candidate_wall_seconds','新配置单候选时限（秒）',10,7200]] as const).map(([key,label,min,max]) => <label key={key}>{label}<input aria-label={label} type="number" min={min} max={max} step="1" value={taskBudget[key]} onChange={event => setTaskBudget(old => ({...old,[key]:event.target.value}))}/></label>)}</div><p className="tw-note">预算分别应用于每个配置。恢复时累计候选和时间上限取本次请求与旧预算的较大值，单候选时限沿用旧值；已计分位置不会重跑。</p></details>
          {!validBudget(taskPayload) && <p className="tw-error" role="alert">请填写整数：候选 1–100000，累计时间 10–2592000 秒，单候选时限 10–7200 秒。</p>}
          <button className="button primary" disabled={!canDispatch} onClick={() => void dispatchTask()}><Play size={14}/>启动全部未完成配置</button>
          {!waitingStreams && <p className="tw-note">{completedStreams === taskStreams.length ? '全部配置已完成。' : '其余配置已入队或正在清理，无需重复提交。'}</p>}
        </fieldset>}
        {feedback}
      </section>}
      <label>任务配置<select aria-label="RoboTwin 配置" value={streamId || explicitStreamId} disabled={!!busy} onChange={event => detailGo({stream: event.target.value, candidate: undefined, caseOffset: undefined})}>{explicitStreamId && !stream && <option value={explicitStreamId} disabled>指定配置不可用</option>}{selectedExecution.streams.map(item => <option key={item.stream_id} value={item.stream_id}>{item.task_id} · {item.difficulty} · 种子 {item.eval_seed} · {labels[item.status] || item.status}</option>)}</select></label>
      {!stream && <p className="tw-warning">请明确选择属于此任务的配置。</p>}
      {area === 'run' && <>{stream && <div aria-label="RoboTwin 配置详情"><div className="tw-actions"><Status value={stream.status}/><span>已计分 {count(stream.scored)} / {count(stream.requested_slots)} · 成功 {count(stream.success)} · 失败 {count(stream.failure)}</span></div><Reasons items={stream.reasons}/>{!selectedExecution.deleted && <fieldset disabled={!!busy || !!executionError || executionLoading}><legend>配置预算</legend><div className="rw-form rw-budget"><label>候选总预算<input aria-label="候选总预算" type="number" min={stream.budget ? frozenBudget.candidate_budget : 1} max="100000" step="1" value={budget} onChange={event => setBudget(event.target.value)}/></label><label>配置累计时间上限（秒）<input aria-label="配置累计时间上限" type="number" min={stream.budget ? frozenBudget.wall_seconds : 10} max="2592000" step="1" value={wallSeconds} onChange={event => setWallSeconds(event.target.value)}/></label><label>单候选时间上限（秒）<input aria-label="单候选时间上限" type="number" disabled={!!stream.budget} min="10" max="7200" step="1" value={candidateWallSeconds} onChange={event => setCandidateWallSeconds(event.target.value)}/></label></div>{stream.budget && <p className="tw-note">已用候选 {count(Number(stream.budget.used_candidates ?? 0))} / 已保存上限 {count(frozenBudget.candidate_budget)}；累计计费时间 {count(Number(stream.budget.charged_wall_seconds ?? 0))} / {count(frozenBudget.wall_seconds)} 秒。恢复只可提高累计上限，单候选时间保持不变。</p>}<div className="tw-actions"><button className="button primary" disabled={!stream.can_execute} onClick={() => void command('execute')}><Play size={14}/>启动此配置</button><button className="button secondary" disabled={!stream.can_resume} onClick={() => void command('resume')}><RefreshCw size={14}/>恢复此配置</button><button className="button secondary" disabled={!stream.can_cancel} onClick={() => void command('cancel')}><Square size={14}/>取消此配置</button></div></fieldset>}<details><summary>计分与恢复规则</summary><p>拒绝候选不消耗有效位置。普通失败及首次动作返回后的策略异常计为失败；未执行位置保留在原分母中。五次连续零返回动作异常不能通过恢复绕过。取消后须等待旧进程退出。</p></details></div>}<Metrics value={selectedExecution}/><Reasons items={selectedExecution.reasons}/></>}
      {area === 'cases' && <><p className="tw-note">按当前配置查看候选与尝试。任务失败与执行异常分别记录。</p>{candidatesError ? <p className="tw-error" role="alert">候选读取失败：{candidatesError}</p> : candidatesLoading ? <p role="status">正在读取候选…</p> : <div className="rw-table-scroll"><table><thead><tr><th>种子 / 尝试</th><th>目标位置</th><th>状态</th><th>结果</th><th>动作数</th><th>证据</th></tr></thead><tbody>{candidates.items.map(item => <tr key={`${item.candidate_seed}/${item.attempt}`}><td>{item.candidate_seed}<small>尝试 {item.attempt}</small></td><td>{item.slot_index + 1}</td><td><Status value={item.status}/></td><td>{item.status === 'counted' ? item.success ? '任务成功' : '任务失败' : labels[item.outcome || ''] || item.outcome || '等待结果'}</td><td>{count(item.returned_actions)}</td><td><button className="text-button" aria-label={`查看种子 ${item.candidate_seed} 尝试 ${item.attempt} 证据`} onClick={() => detailGo({area: 'evidence', candidate: `${item.candidate_seed}/${item.attempt}`})}>查看证据</button></td></tr>)}</tbody></table></div>}{!candidatesLoading && !candidatesError && !candidates.items.length && <p className="tw-empty">当前配置暂无候选记录。</p>}<Pager offset={candidateOffset} total={candidates.total} loading={candidatesLoading} label="候选" onChange={offset => detailGo({caseOffset: String(offset), candidate: undefined})}/></>}
      {area === 'evidence' && <>
        <dl className="tw-facts">
          <div><dt>任务 ID</dt><dd><code>{selectedExecution.id}</code></dd></div>
          <div><dt>固定模型 ID</dt><dd><code>{selectedExecution.model_id}</code></dd></div>
          <div><dt>固定方案</dt><dd><a href={workspaceHref('evaluation', 'protocols', {plan: selectedExecution.plan_id})}>{selectedExecution.plan_id}</a></dd></div>
          <div><dt>配置 ID</dt><dd><code>{streamId || '尚未选择'}</code></dd></div>
        </dl>
        <JsonEvidence title="任务与固定身份" value={selectedExecution}/>
        {stream && <JsonEvidence title="配置预算与运行身份" value={stream}/>}
        {candidateLoading && <p role="status">正在读取候选证据…</p>}
        {candidateError && <p className="tw-error" role="alert">候选证据读取失败：{candidateError}</p>}
        {!candidateKey && <p className="tw-note">在“案例与结果”选择候选，即可查看录像、首尾相机与尝试证据。</p>}
        {candidateDetail && !candidateLoading && <div aria-label="RoboTwin 候选证据">
          <h3>种子 {candidateDetail.attempt.candidate_seed} · 尝试 {candidateDetail.attempt.attempt}</h3>
          <NativeAttemptMedia benchmark="robotwin" execution={selectedExecution.id} stream={streamId}
            caseId={`rw-${candidateDetail.attempt.candidate_seed}-${candidateDetail.attempt.attempt}`}
            running={candidateDetail.attempt.status === 'running'} active={active} refreshToken={`${refreshToken}:${revision}`}/>
          <JsonEvidence title="候选结果、来源和 RNG 状态" value={{attempt: candidateDetail.attempt, result: candidateDetail.result}}/>
          <JsonEvidence title="候选事件与阶段证据" value={candidateDetail.events}/>
        </div>}
      </>}
      </>}
    </article>}
  </section>
}
