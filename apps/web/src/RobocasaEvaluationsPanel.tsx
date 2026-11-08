import {BenchmarkContext, type BenchmarkContextValue} from './BenchmarkContext'
import {workspaceHref, navigateWorkspace, registerWorkspaceGuard} from './workspace-navigation'
import {useEffect, useRef, useState} from 'react'
import {ArrowLeft, ArrowRight, Camera, FileCheck2, LoaderCircle, Play, Plus, RefreshCw, ShieldCheck, Square} from 'lucide-react'
import {api} from './api'
import DeleteEvaluationDialog, {DeletedEvaluationNotice, evaluationActive, type EvaluationDeleteTarget} from './DeleteEvaluationDialog'
import {isRobocasaModel, requestError} from './external-models'
import './RobotwinEvaluationsPanel.css'
import './RobocasaEvaluationsPanel.css'
import './task-workspace.css'

type Page<T> = {items: T[]; total: number}
type Plan = {id: string; name: string; protocol_id: string; plan_sha256: string; executable: boolean; archived: boolean; requested_cases?: number; requested_base_tasks?: number}
type NativeModel = {id?: string; name: string; algorithm: string; execution_profile?: string; io_profile_id?: string; status: string; identity_sha256?: string; qualification_sha256?: string; can_validate?: boolean; reasons?: string[]; error?: string}
type Options = {plans: Page<Plan>; models: {items: NativeModel[]; configured: boolean; reasons: string[]}; capacity: {active_count: number; waiting_count: number; accepting: boolean}}
type Counts = {requested_cases: number; official_denominator: number; scored?: number; success?: number; failure?: number; interrupted?: number; unexecuted?: number; official_unexecuted?: number}
type Stream = Counts & {stream_id: string; eval_seed: number; task_count: number; status: string; reasons: string[]; can_execute: boolean; can_resume: boolean; can_cancel: boolean; state: {cursor: number}; run_id?: string; budget?: unknown}
type Preview = Counts & {benchmark_context?: BenchmarkContextValue | null; plan_id: string; plan_name: string; model_id: string; model_name: string; protocol_id: string; classification: string; ready: boolean; reasons: string[]; streams: {eval_seed: number; task_count: number; requested_cases: number}[]}
type Execution = Counts & {deleted?: boolean; deleted_at?: string | null; benchmark_context?: BenchmarkContextValue | null; id: string; plan_id?: string; model_id?: string; created_at?: string; name: string; protocol_id: string; model_name: string; classification: string; status: string; reasons: string[]; streams: Stream[]}
type Attempt = {attempt_id: string; case_id: string; case_index: number; status: string; completed: boolean; outcome: string | null; steps: number | null; success: boolean | null; error?: string | null}
type Boundary = {native?: {steps?: number; simulation_time?: number; sim_state_length?: number; sim_state_preview?: number[]; sim_state_sha256?: string; rng_sha256?: string}; policy_before?: {forward_count?: number; rng?: unknown}; policy_after?: {forward_count?: number; rng?: unknown}; [key: string]: unknown}
type AttemptDetail = {attempt: Attempt; initial: Boundary | null; final: Boundary | null; observations: unknown; trajectory: unknown; media: {phase: string; camera: string; name: string; url: string}[]}
const base = '/robocasa-executions', size = 20, encode = encodeURIComponent
const protocols = ['robocasa-target50-pretrain.v2', 'robocasa-target50-target.v2']
const labels: Record<string, string> = {READY: '待执行', BLOCKED: '条件待满足', VALIDATING: '真实前向验证中', NOT_INSTALLED: '未完整安装', REJECTED: '验证未通过', RUNNING: '执行中', QUEUED: '排队中', CANCELLING: '取消与清理中', COMPLETE: '已完成', STOPPED: '已停止', INCOMPLETE: '尚未完成', ready: '待执行', running: '执行中', completed: '已完成', interrupted: '中断待重试', success: '任务成功', task_failure: '任务失败', error: '执行异常', cancelled: '已取消', budget_exhausted: '达到本次预算', SUCCEEDED: '执行结束 · 清理中', FAILED: '异常结束 · 清理中', CANCELLED: '取消结束 · 清理中'}
const count = (value?: number | null) => value == null ? '—' : value.toLocaleString('zh-CN')
const activeStream = (stream: Stream) => !['READY', 'STOPPED', 'BLOCKED', 'COMPLETE'].includes(stream.status)
const cameras: Record<string, string> = {'video.robot0_agentview_left': '左视角', 'video.robot0_agentview_right': '右视角', 'video.robot0_eye_in_hand': '腕部相机'}

async function request<T>(path: string, init: RequestInit = {}, timeout = 30000): Promise<T> {
  const controller = new AbortController(), abort = () => controller.abort()
  if (init.signal?.aborted) controller.abort()
  init.signal?.addEventListener('abort', abort, {once: true})
  const timer = window.setTimeout(abort, timeout)
  try {return await api<T>(path, {...init, cache: 'no-store', signal: controller.signal})}
  catch (error) {if (controller.signal.aborted && !init.signal?.aborted) throw new Error('请求超时，请刷新核对状态后重试'); throw error}
  finally {window.clearTimeout(timer); init.signal?.removeEventListener('abort', abort)}
}

/** GET polling runs only while the returned state is active. Path changes fence old responses. */
function useRead<T>(path: string | null, revision: string | number, pollWhen: (value: T) => boolean = () => false, enabled = true) {
  const [state, setState] = useState<{path: string | null; data: T | null; loading: boolean; error: string}>({path, data: null, loading: !!path, error: ''})
  const poll = useRef(pollWhen); poll.current = pollWhen
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController(); let timer = 0
    setState(old => ({path, data: old.path === path ? old.data : null, loading: !!path, error: ''}))
    if (!path) return () => controller.abort()
    const load = async () => {
      try {
        const data = await request<T>(path, {signal: controller.signal})
        if (controller.signal.aborted) return
        setState({path, data, loading: false, error: ''})
        if (poll.current(data)) timer = window.setTimeout(() => void load(), 3000)
      } catch (error) {if (!controller.signal.aborted) setState(old => ({...old, path, loading: false, error: requestError(error)}))}
    }
    void load()
    return () => {controller.abort(); window.clearTimeout(timer)}
  }, [path, revision, enabled])
  return state.path === path ? state : {path, data: null, loading: !!path, error: ''}
}

function Status({value, label}: {value: string; label?: string}) {
  const style = ['READY', 'COMPLETE', 'completed', 'success'].includes(value) ? 'succeeded' : ['BLOCKED', 'REJECTED', 'error', 'task_failure'].includes(value) ? 'failed' : ['RUNNING', 'VALIDATING', 'running', 'CANCELLING'].includes(value) ? 'running' : 'queued'
  return <span className={`badge status-${style}`}>{label || labels[value] || value}</span>
}
function Reasons({items}: {items?: string[]}) {
  return items?.length ? <ul className="rw-reasons">{[...new Set(items)].map((reason, index) => <li key={index}>{reason}</li>)}</ul> : null
}
function Pager({offset, total, loading, label, change}: {offset: number; total: number; loading: boolean; label: string; change: (offset: number) => void}) {
  return <div className="rw-pagination"><button className="text-button" disabled={loading || !offset} onClick={() => change(Math.max(0, offset - size))}>上一页{label}</button><span>{total ? offset + 1 : 0}–{Math.min(offset + size, total)} / {count(total)}</span><button className="text-button" disabled={loading || offset + size >= total} onClick={() => change(offset + size)}>下一页{label}</button></div>
}
function Evidence({title, value}: {title: string; value: unknown}) {
  return <details className="rw-evidence"><summary>{title}</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>
}
function BoundarySummary({title, value}: {title: string; value: Boundary | null}) {
  const policy = value?.policy_after || value?.policy_before
  return <article className="rc-boundary"><h4>{title}</h4>{value ? <><p>原生动作 {count(value.native?.steps)} · 物理状态 {count(value.native?.sim_state_length)} 维 · 策略累计前向 {count(policy?.forward_count)}</p><Evidence title={`${title}物理状态与 RNG 摘要`} value={value}/></> : <p className="rw-muted">本次尝试尚未保存此边界。</p>}</article>
}

const taskMode = (params: URLSearchParams) => params.get('execution') ? 'detail' : params.get('page') === 'new' || params.get('page') !== 'list' && (params.get('plan') || params.get('model')) ? 'new' : 'list'
const shortId = (value?: string) => value ? value.slice(0, 12) : '—'
const savedAt = (value?: string) => value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN', {hour12: false}) : '—'
const offsetValue = (value: string | null) => value && /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Math.floor(Number(value) / size) * size : 0
const splitLabel = (id: string) => id.includes('target50-target') ? 'target 迁移测试' : id.includes('target50-pretrain') ? 'pretrain 同划分评测' : id

export default function RobocasaEvaluationsPanel({refreshToken = 0, active = true, navigation, onNavigate}: {refreshToken?: number; active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const params = navigation || new URLSearchParams(), locationKey = params.toString(), mode = taskMode(params)
  const [deleteTarget, setDeleteTarget] = useState<EvaluationDeleteTarget | null>(null)
  useEffect(() => setDeleteTarget(null), [active, locationKey])
  const executionId = params.get('execution') || '', area = ['cases', 'evidence'].includes(params.get('area') || '') ? params.get('area')! : 'run'
  const [revision, setRevision] = useState(0), [optionsOffset, setOptionsOffset] = useState(0)
  const executionOffset = offsetValue(params.get('offset')), attemptOffset = offsetValue(params.get('attemptOffset'))
  const [planId, setPlanId] = useState(params.get('plan') || ''), [modelId, setModelId] = useState(params.get('model') || ''), [name, setName] = useState('Robocasa任务')
  const [caseBudget, setCaseBudget] = useState('1'), [actionBudget, setActionBudget] = useState('20000'), [wallSeconds, setWallSeconds] = useState('1800')
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [dirty, setDirty] = useState(false)
  const dirtyRef = useRef(dirty); dirtyRef.current = dirty
  const [previewState, setPreview] = useState<{key: string; value: Preview} | null>(null)
  const action = useRef<{controller: AbortController; scope: string} | null>(null), mounted = useRef(true), createKey = useRef({body: '', key: ''})
  const options = useRead<Options>(`${base}/options?offset=${optionsOffset}&limit=${size}`, `${refreshToken}:${revision}`, value => value.models.items.some(model => model.status === 'VALIDATING'), active && mode === 'new')
  const records = useRead<Page<Execution>>(`${base}?offset=${executionOffset}&limit=${size}`, `${refreshToken}:${revision}`, value => value.items.some(item => item.status === 'RUNNING'), active && mode === 'list')
  const detail = useRead<Execution>(executionId ? `${base}/${encode(executionId)}` : null, `${refreshToken}:${revision}`, value => value.streams.some(activeStream), active && mode === 'detail')
  const executionMismatch = !!detail.data && !!params.get('plan') && detail.data.plan_id !== params.get('plan')
  const executionData = executionMismatch ? null : detail.data
  const models = options.data?.models.items.filter(model => model.algorithm === 'pi05-libero' && isRobocasaModel(model)) || []
  const [linkedPlan, setLinkedPlan] = useState<Plan | null>(null), [planError, setPlanError] = useState('')
  const plan = linkedPlan?.id === planId ? linkedPlan : options.data?.plans.items.find(item => item.id === planId), model = models.find(item => item.id === modelId)
  // A derived default is stable even when the URL only contains an execution ID.
  const streamId = params.get('stream') || executionData?.streams[0]?.stream_id || '', attemptId = params.get('attempt') || ''
  const stream = executionData?.streams.find(item => item.stream_id === streamId)
  const attemptsPath = stream ? `${base}/${encode(executionId)}/streams/${encode(stream.stream_id)}/attempts` : null
  const attempts = useRead<Page<Attempt>>(attemptsPath ? `${attemptsPath}?offset=${attemptOffset}&limit=${size}` : null, `${refreshToken}:${revision}:${stream?.status}`, () => !!stream && activeStream(stream), active && mode === 'detail' && area === 'cases')
  const attempt = attempts.data?.items.find(item => item.attempt_id === attemptId)
  const evidence = useRead<AttemptDetail>(attemptsPath && attemptId ? `${attemptsPath}/${encode(attemptId)}` : null, `${refreshToken}:${revision}:${attempt?.status}:${attempt?.steps}:${attempt?.outcome}:${stream?.status}`, value => value.attempt.status === 'running', active && mode === 'detail' && area === 'evidence')
  const selectionKey = JSON.stringify([planId, modelId, name.trim(), plan?.plan_sha256, model?.identity_sha256, model?.qualification_sha256, model?.status])
  const preview = previewState?.key === selectionKey ? previewState.value : null
  const requestedStep = params.get('step') === '2' ? 2 : params.get('step') === '3' ? 3 : 1
  const step = requestedStep === 3 && !preview ? 2 : requestedStep
  const refresh = () => setRevision(value => value + 1)
  const move = (patch: Record<string, string | undefined>) => {
    if (onNavigate) onNavigate(patch)
    else {const next = new URLSearchParams(params); Object.entries(patch).forEach(([key,value]) => value ? next.set(key,value) : next.delete(key)); navigateWorkspace('evaluation', 'robocasa', Object.fromEntries(next))}
  }
  const list = () => move({page: 'list', offset: undefined, case: undefined, caseOffset: undefined, execution: undefined, plan: undefined, model: undefined, stream: undefined, attempt: undefined, candidate: undefined, area: undefined, step: undefined, attemptOffset: undefined})
  const askDelete = (record: Execution) => setDeleteTarget({id: record.id, name: record.name, kind: '任务', path: `${base}/${encode(record.id)}`, location: locationKey})
  const deleted = () => {setDeleteTarget(null); refresh(); setNotice('已删除任务；已有运行记录和录像保留。'); if (mode === 'detail') list(); else if (executionOffset && records.data?.items.length === 1) move({page: 'list', offset: String(Math.max(0, executionOffset - size))})}
  const newTask = () => {setName('Robocasa任务'); setPreview(null); setDirty(false); setNotice(''); move({page: 'new', execution: undefined, plan: undefined, model: undefined, stream: undefined, attempt: undefined, candidate: undefined, area: undefined, step: undefined, offset: undefined, attemptOffset: undefined})}
  const openExecution = (id: string, sourcePlan?: string) => {dirtyRef.current = false; setDirty(false); move({page: undefined, execution: id, plan: sourcePlan, model: undefined, stream: undefined, attempt: undefined, candidate: undefined, area: 'run', step: undefined, attemptOffset: undefined}); setError('')}
  const chooseStream = (id: string) => {move({stream: id, attempt: undefined, candidate: undefined, attemptOffset: undefined}); setError('')}
  const chooseArea = (value: string) => move({area: value, stream: streamId || undefined})
  const changeSelection = (patch: {plan?: string; model?: string}) => {setDirty(true); move({page: 'new', plan: patch.plan ?? planId, model: patch.model ?? modelId, execution: undefined, stream: undefined, attempt: undefined, area: undefined, step: '1'})}

  useEffect(() => {
    setPlanId(params.get('plan') || ''); setModelId(params.get('model') || ''); setError(''); setPlanError('')
    if (mode !== 'new') {setDirty(false); setPreview(null)}
  }, [locationKey])
  useEffect(() => registerWorkspaceGuard(hash => {
    if (mode !== 'new' || !dirtyRef.current || !hash.startsWith('#/evaluation/robocasa')) return true
    if (taskMode(new URLSearchParams(hash.split('?')[1] || '')) === 'new') return true
    return window.confirm('新任务尚未创建，离开会放弃当前草稿。是否继续？')
  }), [mode])
  useEffect(() => {
    if (!dirty) return
    const unload = (event: BeforeUnloadEvent) => {event.preventDefault(); event.returnValue = ''}
    window.addEventListener('beforeunload', unload); return () => window.removeEventListener('beforeunload', unload)
  }, [dirty])
  useEffect(() => {
    if (!active || mode !== 'new' || !planId) return
    const controller = new AbortController(); setPlanError('')
    void request<{id: string; name: string; archived: boolean; deleted?: boolean; binding?: {catalog_status: string; planner_status: string}; plan: {sha256: string; protocol: {id: string}; requested_cases: number; requested_base_tasks: number}}>(`/protocol-plans/${encode(planId)}`, {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted) setLinkedPlan({id: value.id, name: value.name, archived: value.archived, plan_sha256: value.plan.sha256, protocol_id: value.plan.protocol.id, requested_cases: value.plan.requested_cases, requested_base_tasks: value.plan.requested_base_tasks, executable: protocols.includes(value.plan.protocol.id) && !value.deleted && !value.archived && value.binding?.catalog_status === 'current' && value.binding?.planner_status === 'current'})
    }).catch(reason => {if (!controller.signal.aborted) {setLinkedPlan(null); setPlanError('指定方案读取失败：' + requestError(reason))}})
    return () => controller.abort()
  }, [active, mode, planId, revision, refreshToken])
  useEffect(() => {mounted.current = true; return () => {mounted.current = false; action.current?.controller.abort()}}, [])
  useEffect(() => () => {action.current?.controller.abort(); action.current = null; setBusy('')}, [active, mode, executionId, streamId])
  useEffect(() => {
    setPreview(null)
    if (action.current?.scope === 'selection') {action.current.controller.abort(); action.current = null; setBusy('')}
  }, [selectionKey])
  useEffect(() => {
    if (mode === 'new' && options.data && !modelId && !params.get('model')) setModelId(models.find(item => item.id && item.status === 'READY')?.id || '')
  }, [options.data, mode, locationKey])
  useEffect(() => {setCaseBudget('1'); setActionBudget('20000'); setWallSeconds('1800')}, [executionId, streamId])
  const act = async (label: string, scope: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (!active || action.current) return
    const current = {controller: new AbortController(), scope}; action.current = current; setBusy(label); setError(''); setNotice('')
    try {await work(current.controller.signal)} catch (failure) {if (mounted.current && !current.controller.signal.aborted) setError(requestError(failure))}
    finally {if (action.current === current) {action.current = null; if (mounted.current) setBusy('')}}
  }
  const body = () => {
    if (!plan?.executable || plan.archived || !protocols.includes(plan.protocol_id) || planError) throw new Error('请选择身份有效的 Robocasa v2 固定方案')
    if (!model?.id || model.status !== 'READY' || !isRobocasaModel(model)) throw new Error('请选择通过前向验证的 Robocasa 模型')
    if (!name.trim()) throw new Error('请填写任务名称')
    return {plan_id: planId, model_id: modelId, name: name.trim(), capture: true}
  }
  const prepare = () => act('检查执行资格', 'selection', async signal => {
    const value = await request<Preview>(`${base}/preview`, {method: 'POST', body: JSON.stringify(body()), signal}, 150000)
    if (!signal.aborted) {setPreview({key: selectionKey, value}); setNotice('资格检查完成。创建任务后，再设置预算并启动种子流。')}
  })
  const create = () => act('创建任务记录', 'selection', async signal => {
    if (!preview?.ready) throw new Error('请先通过执行资格检查')
    const payload = JSON.stringify(body())
    if (createKey.current.body !== payload) createKey.current = {body: payload, key: crypto.randomUUID()}
    const value = await request<Execution>(base, {method: 'POST', body: payload, headers: {'Idempotency-Key': createKey.current.key}, signal}, 150000)
    if (!signal.aborted) {openExecution(value.id, value.plan_id || planId); refresh(); setNotice('任务已创建；请设置本次预算并启动种子流。')}
  })
  const validate = () => act('提交模型前向验证', 'model', async signal => {
    const value = await request<{id: string}>(`${base}/models/validate`, {method: 'POST', body: '{}', signal})
    if (!signal.aborted) {move({model: value.id, plan: planId || undefined}); refresh(); setNotice('已提交前向验证，通过后才可选择此模型。')}
  })
  const cancelValidation = (id: string) => act('取消模型验证', 'model', async signal => {
    await request(`${base}/models/${encode(id)}/cancel`, {method: 'POST', signal})
    if (!signal.aborted) {refresh(); setNotice('已请求取消模型验证，请等待进程清理完成。')}
  })
  const budgetValid = [[caseBudget, 2500], [actionBudget, 20000000], [wallSeconds, 86400]].every(([value, max]) => /^\d+$/.test(String(value)) && Number(value) >= 1 && Number(value) <= Number(max))
  const command = (kind: 'execute' | 'resume' | 'cancel') => act(kind === 'execute' ? '启动种子流' : kind === 'resume' ? '恢复种子流' : '取消种子流', 'stream', async signal => {
    if (executionData?.deleted) throw new Error('已删除任务不能再次执行')
    if (!stream || detail.error || !stream[`can_${kind}`]) throw new Error('运行状态已变化，请刷新后重试')
    if (kind !== 'cancel' && !budgetValid) throw new Error('请填写有效的整数预算')
    await request(`${base}/${encode(executionId)}/streams/${encode(stream.stream_id)}/${kind}`, {method: 'POST', signal, ...(kind === 'cancel' ? {} : {body: JSON.stringify({case_budget: Number(caseBudget), action_budget: Number(actionBudget), wall_seconds: Number(wallSeconds)})})}, 150000)
    if (!signal.aborted) {refresh(); setNotice(kind === 'cancel' ? '已请求取消；旧进程清理完成后才可恢复。' : '已进入执行队列，本次预算包含已完成前缀的重放。')}
  })
  const canPreview = !busy && !options.loading && !options.error && !planError && !!plan?.executable && !plan.archived && !!model?.id && model.status === 'READY' && !!name.trim()
  const feedback = <>{error && <p className="tw-error" role="alert">{error}</p>}{notice && <p className="tw-note" role="status">{notice}</p>}{busy && <p className="rw-loading" role="status"><LoaderCircle className="spin" size={15}/>{busy}…</p>}</>

  return <section id="robocasa-evaluations" className="task-workspace robocasa-evaluations" aria-label="Robocasa任务工作区">
    <div className="tw-toolbar"><div>{mode === 'list' ? <><h2>任务记录</h2><p>选择固定方案与模型创建任务，按种子流执行并查看结果。</p></> : <button className="text-button" disabled={!!busy} onClick={list}><ArrowLeft size={15}/>返回任务列表</button>}</div><div className="tw-actions">{mode !== 'new' && <button className="button primary" disabled={!!busy} onClick={newTask}><Plus size={15}/>新建任务</button>}<button className="button secondary" aria-label="刷新 Robocasa任务" disabled={!!busy} onClick={refresh}><RefreshCw size={15}/></button></div></div>
    {mode === 'list' && notice && <p className="tw-note" role="status">{notice}</p>}
    {active && deleteTarget?.location === locationKey && <DeleteEvaluationDialog key={deleteTarget.path} target={deleteTarget} onClose={() => setDeleteTarget(null)} onDeleted={deleted}/>}
    {mode === 'list' && <>
      {records.error ? <p className="tw-error" role="alert">任务列表读取失败：{records.error}</p> : records.loading && !records.data ? <p role="status">正在读取任务记录…</p> : records.data?.items.length ? <div className="tw-table-scroll"><table className="tw-record-table"><thead><tr><th>任务 / 固定版本</th><th>方案范围</th><th>进度</th><th>状态</th><th>创建时间</th><th>操作</th></tr></thead><tbody>{records.data.items.map(item => <tr key={item.id}><td><button className="text-button" onClick={() => openExecution(item.id, item.plan_id)}>{item.name}</button><small>{item.model_name} · {shortId(item.model_id)}</small><small>任务 {shortId(item.id)}</small></td><td>{splitLabel(item.protocol_id)}<small>{count(item.requested_cases)} 个案例</small></td><td>{count(item.scored)} / {count(item.requested_cases)}</td><td><Status value={item.status}/></td><td>{savedAt(item.created_at)}</td><td><button className="text-button" onClick={() => openExecution(item.id, item.plan_id)}>查看详情<ArrowRight size={14}/></button>{!item.deleted && <button className="text-button delete-run-button" aria-label={`删除任务 ${item.name}`} disabled={!!busy || evaluationActive(item)} title={evaluationActive(item) ? '任务正在执行或清理，结束后可删除' : undefined} onClick={() => askDelete(item)}>删除</button>}</td></tr>)}</tbody></table></div> : <div className="tw-empty"><h3>暂无任务记录</h3><p>先选择已保存的评测方案，再检查模型和案例的执行资格。</p></div>}
      <Pager offset={executionOffset} total={records.data?.total || 0} loading={records.loading} label="任务" change={offset => move({page: 'list', offset: String(offset)})}/>
    </>}
    {mode === 'new' && <div className="tw-card rw-body" aria-label="新建 Robocasa任务">
      <div className="rw-heading"><h2>新建任务</h2><span className="badge status-queued">未创建草稿</span></div>
      <ol className="tw-steps" aria-label="任务创建步骤">{['方案与模型', '检查资格', '确认创建'].map((title,index) => <li key={title}><button aria-current={step === index + 1 ? 'step' : undefined} disabled={!!busy || index === 1 && !canPreview || index === 2 && !preview?.ready} onClick={() => move({page: 'new', plan: planId || undefined, model: modelId || undefined, step: String(index + 1)})}>{index + 1}. {title}</button></li>)}</ol>
      {options.error && <p className="tw-error" role="alert">目录读取失败：{options.error}。请刷新重试；当前资格未知。</p>}{planError && <p className="tw-error" role="alert">{planError}</p>}
      {options.loading && !options.data ? <p role="status">正在读取方案与模型…</p> : options.data && <>
        {step === 1 && <>
          <fieldset disabled={!!busy}><legend>方案与模型</legend><div className="rw-form"><label>固定方案<select aria-label="RoboCasa 固定方案" value={planId} onChange={event => changeSelection({plan: event.target.value})}><option value="">选择已保存的 v2 方案</option>{planId && !plan && <option value={planId} disabled>指定方案不可用 · {shortId(planId)}</option>}{linkedPlan?.id === planId && !options.data.plans.items.some(item => item.id === planId) && <option value={linkedPlan.id}>{linkedPlan.name} · 指定方案</option>}{options.data.plans.items.map(item => <option key={item.id} value={item.id} disabled={!item.executable || item.archived || !protocols.includes(item.protocol_id)}>{item.name} · {splitLabel(item.protocol_id)}{item.archived ? ' · 已归档' : !item.executable ? ' · 身份不可用' : ''}</option>)}</select></label><label>固定模型版本<select aria-label="RoboCasa 模型版本" value={modelId} onChange={event => changeSelection({model: event.target.value})}><option value="">选择已通过前向验证的模型</option>{modelId && !models.some(item => item.id === modelId) && <option value={modelId} disabled>指定版本不可用 · {shortId(modelId)}</option>}{models.filter(item => item.id).map(item => <option key={item.id} value={item.id} disabled={item.status !== 'READY'}>{item.name} · {shortId(item.id)} · {item.status === 'READY' ? '前向验证通过' : labels[item.status] || item.status}</option>)}</select></label><label>任务名称<input aria-label="RoboCasa 任务名称" value={name} maxLength={160} onChange={event => {setName(event.target.value); setDirty(true)}}/></label><div className="rw-capture-note"><Camera size={18}/><span>保存主视角录像和首尾三相机图像<small>录像使用左视角；首尾保留左、右视角及腕部相机</small></span></div></div></fieldset>
          <div className="tw-actions"><button className="button primary" disabled={!canPreview} onClick={() => move({page: 'new', plan: planId, model: modelId, step: '2'})}>下一步：检查资格<ArrowRight size={14}/></button><a className="text-button" href={workspaceHref('evaluation', 'protocols', {page: 'new'})}>新建评测方案</a></div>
          {plan && <dl className="tw-facts"><div><dt>所选方案</dt><dd>{plan.name} · {splitLabel(plan.protocol_id)}</dd></div><div><dt>固定范围</dt><dd>{count(plan.requested_base_tasks)} 个基础任务 · {count(plan.requested_cases)} 个案例</dd></div></dl>}
          {!options.error && !plan?.executable && !options.data.plans.items.some(item => protocols.includes(item.protocol_id) && item.executable && !item.archived) && <p className="tw-note">当前页没有可用的 Robocasa v2 方案；可翻页查找或前往评测方案新建。</p>}
          {options.data.plans.total > size && <Pager offset={optionsOffset} total={options.data.plans.total} loading={options.loading || !!busy} label="方案" change={setOptionsOffset}/>}
          <details><summary>模型资格与管理</summary><p className="tw-note">前向验证通过仅表示模型输入与推理资格；任务效果由实际案例评测产生。</p><Reasons items={options.data.models.reasons}/><div className="rw-models">{models.map((item,index) => <article className="rw-model" key={item.id || index}><strong>{item.name}</strong><p>{shortId(item.id)} · {item.status === 'READY' ? '前向验证通过' : labels[item.status] || item.status}</p><Reasons items={[...(item.reasons || []), ...(item.error ? [item.error] : [])]}/>{item.status === 'VALIDATING' && item.id && <button className="button secondary" disabled={!!busy} onClick={() => void cancelValidation(item.id!)}>取消此模型验证</button>}</article>)}</div><button className="button secondary" disabled={!!busy || !!options.error || !models.some(item => item.can_validate)} onClick={() => void validate()}><ShieldCheck size={15}/>重新验证模型</button></details>
        </>}
        {step === 2 && <>
          <h3>检查执行资格</h3><p className="tw-note">{plan?.name} · {model?.name} · {shortId(modelId)}</p>
          <div className="tw-actions"><button className="button primary" disabled={!canPreview} onClick={() => void prepare()}><FileCheck2 size={15}/>{preview ? '重新检查执行资格' : '检查执行资格'}</button><button className="button secondary" disabled={!!busy || !preview?.ready} onClick={() => move({plan: planId, model: modelId, step: '3'})}>下一步：确认创建</button></div>{feedback}
          {preview && <div aria-label="RoboCasa 执行预览"><div className="rw-heading"><h3>{preview.ready ? '执行资格通过' : '执行条件待满足'}</h3><Status value={preview.ready ? 'READY' : 'BLOCKED'} label={preview.ready ? '检查通过' : '条件待满足'}/></div><dl className="tw-metrics"><div><dt>请求案例</dt><dd>{count(preview.requested_cases)}</dd></div><div><dt>原始分母</dt><dd>{count(preview.official_denominator)}</dd></div><div><dt>种子流</dt><dd>{preview.streams.length}</dd></div></dl><Reasons items={preview.reasons}/><BenchmarkContext value={preview.benchmark_context} historical={false}/><Evidence title="检查结果与固定范围" value={preview}/></div>}
          <details><summary>执行规则与队列</summary><p>每条种子流按序执行所选任务，策略 RNG 跨任务连续。pretrain 为同划分评测，target 使用 pretrain checkpoint 做迁移测试；参考流程一致性仍为 NOT_VERIFIED。</p>{options.data.capacity && <p>{options.error ? '当前队列状态未知' : options.data.capacity.accepting ? '接受排队' : '暂停接单'} · 活动 {count(options.data.capacity.active_count)} · 等待 {count(options.data.capacity.waiting_count)}</p>}</details>
        </>}
        {step === 3 && preview && <>
          <h3>确认创建任务</h3><BenchmarkContext value={preview.benchmark_context} historical={false}/><dl className="tw-facts"><div><dt>任务名称</dt><dd>{name}</dd></div><div><dt>方案</dt><dd>{preview.plan_name} · {shortId(planId)}</dd></div><div><dt>固定模型</dt><dd>{preview.model_name} · {shortId(modelId)}</dd></div><div><dt>执行范围</dt><dd>{preview.streams.length} 条种子流 · {count(preview.requested_cases)} 个案例</dd></div></dl><p className="tw-note">创建后保存方案与模型绑定；进入详情设置预算，再显式启动。未执行案例仍保留在原始分母内。</p><div className="tw-actions"><button className="button primary" disabled={!canPreview || !preview.ready} onClick={() => void create()}>创建任务记录</button><button className="button secondary" disabled={!!busy} onClick={() => move({plan: planId, model: modelId, step: '1'})}>返回修改</button></div>{feedback}
        </>}
        {step === 1 && feedback}
      </>}
    </div>}
    {mode === 'detail' && <div className="tw-card rw-body">
      {executionMismatch && <p className="tw-error" role="alert">指定执行不属于链接中的固定计划，请核对方案与任务 ID。</p>}{detail.loading && !detail.data && <p role="status">正在读取任务详情…</p>}{detail.error && <p className="tw-error" role="alert">任务读取失败：{detail.error}。运行按钮已停用，请刷新。</p>}
      {executionData && <article aria-label="RoboCasa 执行详情"><div className="rw-heading"><div><h2>{executionData.name}</h2><p>{executionData.model_name} · {shortId(executionData.model_id)} · {savedAt(executionData.created_at)}</p></div><Status value={executionData.status}/></div>
        <div className="tw-actions"><a className="text-button" href={workspaceHref('evaluation','comparisons',{plan:executionData.plan_id,source:'robocasa_native_stream',executions:executionData.id})}>加入对比</a></div>
        {executionData.deleted ? <DeletedEvaluationNotice deletedAt={executionData.deleted_at}/> : <div className="tw-actions"><button className="button danger-outline" disabled={!!busy || detail.loading || !!detail.error || evaluationActive(executionData)} onClick={() => askDelete(executionData)}>删除任务</button></div>}
        <BenchmarkContext value={executionData.benchmark_context}/><nav className="tw-tabs" aria-label="任务详情区域">{[['run','运行与进度'],['cases','案例与结果'],['evidence','身份与证据']].map(([value,label]) => <button key={value} disabled={!!busy} aria-pressed={area === value} onClick={() => chooseArea(value)}>{label}</button>)}</nav>
        <label>评测种子流<select aria-label="RoboCasa 评测种子流" value={streamId} disabled={!!busy} onChange={event => chooseStream(event.target.value)}>{params.get('stream') && !stream && <option value={streamId}>指定种子流不可用</option>}{executionData.streams.map(item => <option key={item.stream_id} value={item.stream_id}>种子 {item.eval_seed} · {item.task_count} 个任务 / {item.requested_cases} 个案例 · {labels[item.status] || item.status}</option>)}</select></label>
        {streamId && !stream && <p className="tw-error" role="alert">指定种子流不属于此任务，请明确选择可用种子流。</p>}
        {area === 'run' && <>
          <Reasons items={executionData.reasons}/>
          {stream && <div aria-label="RoboCasa 种子流详情"><div className="rw-heading"><h3>当前种子流 {stream.eval_seed}</h3><Status value={stream.status}/></div><p className="tw-note">已完成 {count(stream.scored)} / {count(stream.requested_cases)} · 尚未执行 {count(stream.unexecuted)} · 原始分母 {count(stream.official_denominator)}</p><Reasons items={stream.reasons}/>
            {!executionData.deleted && <fieldset disabled={!!busy || !!detail.error}><legend>本次执行预算</legend><div className="rw-form rw-budget"><label>本次新增案例上限<input aria-label="本次新增案例上限" type="number" min="1" max="2500" step="1" value={caseBudget} onChange={event => setCaseBudget(event.target.value)}/></label><label>本次动作预算<input aria-label="本次动作预算" type="number" min="1" max="20000000" step="1" value={actionBudget} onChange={event => setActionBudget(event.target.value)}/></label><label>本次时间预算（秒）<input aria-label="本次时间预算" type="number" min="1" max="86400" step="1" value={wallSeconds} onChange={event => setWallSeconds(event.target.value)}/></label></div>
              <div className="tw-actions"><button className="button primary" disabled={!stream.can_execute || !budgetValid} onClick={() => void command('execute')}><Play size={14}/>启动此种子流</button><button className="button secondary" disabled={!stream.can_resume || !budgetValid} onClick={() => void command('resume')}><RefreshCw size={14}/>恢复此种子流</button><button className="button secondary" disabled={!stream.can_cancel} onClick={() => void command('cancel')}><Square size={14}/>取消此种子流</button></div>
            </fieldset>}{feedback}{!budgetValid && <p className="tw-warning">请填写整数：案例 1–2500，动作 1–20000000，时间 1–86400 秒。</p>}<p className="tw-note">恢复重放已完成前缀并恢复策略 RNG；重放占用本次动作与时间预算，不重复计分。取消、异常或预算中断不算案例完成，未执行案例保留在原分母中。</p>
          </div>}
          <dl className="tw-metrics"><div><dt>任务完成进度</dt><dd>{count(executionData.scored)} / {count(executionData.requested_cases)}</dd></div><div><dt>成功案例</dt><dd>{count(executionData.success)}</dd></div><div><dt>失败案例</dt><dd>{count(executionData.failure)}</dd></div></dl>
        </>}
        {area === 'cases' && <>
          <h3>案例尝试记录</h3>{attempts.error ? <p className="tw-error" role="alert">尝试记录读取失败：{attempts.error}</p> : attempts.loading && !attempts.data ? <p role="status">正在读取案例…</p> : stream && <><div className="tw-table-scroll"><table><thead><tr><th>顺序案例</th><th>状态</th><th>结果</th><th>动作数</th><th>证据</th></tr></thead><tbody>{attempts.data?.items.map(item => <tr key={item.attempt_id}><td>案例 {item.case_index + 1}<small>{item.completed ? '已计入完成数' : '尚未完成'}</small></td><td><Status value={item.status}/></td><td>{item.outcome ? labels[item.outcome] || item.outcome : '等待结果'}{item.error && <small>{item.error}</small>}</td><td>{count(item.steps)}</td><td><button className="text-button" aria-label={`查看案例 ${item.case_index + 1} 尝试 ${item.attempt_id} 证据`} onClick={() => move({execution: executionId, stream: stream.stream_id, area: 'evidence', attempt: item.attempt_id})}>查看证据</button></td></tr>)}</tbody></table></div>{!attempts.loading && !attempts.data?.items.length && <p className="tw-empty">此种子流尚无案例尝试。</p>}<Pager offset={attemptOffset} total={attempts.data?.total || 0} loading={attempts.loading} label="案例" change={offset => move({stream: stream.stream_id, attemptOffset: String(offset), attempt: undefined})}/></>}
        </>}
        {area === 'evidence' && <>
          <dl className="tw-facts"><div><dt>任务 ID</dt><dd><code>{executionData.id}</code></dd></div><div><dt>固定模型 ID</dt><dd><code>{executionData.model_id || '—'}</code></dd></div><div><dt>固定方案</dt><dd>{executionData.plan_id ? <a href={workspaceHref('evaluation','protocols',{plan:executionData.plan_id})}>{executionData.plan_id}</a> : '—'}</dd></div><div><dt>协议版本</dt><dd><code>{executionData.protocol_id}</code></dd></div></dl><Evidence title="执行身份与原始分母" value={{id:executionData.id,model_id:executionData.model_id,plan_id:executionData.plan_id,protocol_id:executionData.protocol_id,classification:executionData.classification,official_denominator:executionData.official_denominator,requested_cases:executionData.requested_cases}}/>{stream && <Evidence title="种子流进度与最近一次预算" value={{progress:stream.state,budget:stream.budget,interrupted_attempts:stream.interrupted}}/>}
          {!attemptId && <p className="tw-note">在“案例与结果”中选择一次尝试，查看首尾相机和状态证据。</p>}{evidence.loading && attemptId && <p role="status">正在读取案例证据…</p>}{evidence.error && <p className="tw-error" role="alert">案例证据读取失败：{evidence.error}</p>}{evidence.data && <div aria-label="RoboCasa 案例证据"><h3>案例 {evidence.data.attempt.case_index + 1} · {labels[evidence.data.attempt.outcome || evidence.data.attempt.status] || evidence.data.attempt.status}</h3>{evidence.data.media.length ? <div className="rw-media">{evidence.data.media.map(item => <figure key={item.name}><a href={item.url} target="_blank" rel="noreferrer"><img src={item.url} alt={`${item.phase === 'initial' ? '初始' : '最终'} · ${cameras[item.camera] || item.camera}`} loading="lazy"/></a><figcaption>{item.phase === 'initial' ? '初始' : '最终'} · {cameras[item.camera] || item.camera}</figcaption></figure>)}</div> : <p className="tw-note">本次尝试没有可读取的相机图像。</p>}<div className="rc-boundaries"><BoundarySummary title="初始边界" value={evidence.data.initial}/><BoundarySummary title="最终边界" value={evidence.data.final}/></div><Evidence title="观测、轨迹首尾与尝试标识" value={{attempt:evidence.data.attempt,observations:evidence.data.observations,trajectory:evidence.data.trajectory}}/></div>}
        </>}
      </article>}
    </div>}
  </section>
}
