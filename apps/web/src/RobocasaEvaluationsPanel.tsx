import {workspaceHref} from './workspace-navigation'
import {useEffect, useRef, useState} from 'react'
import {Bot, Camera, FileCheck2, LoaderCircle, Play, RefreshCw, ShieldCheck, Square} from 'lucide-react'
import {api} from './api'
import {isRobocasaModel, requestError} from './external-models'
import './RobotwinEvaluationsPanel.css'
import './RobocasaEvaluationsPanel.css'

type Page<T> = {items: T[]; total: number}
type Plan = {id: string; name: string; protocol_id: string; plan_sha256: string; executable: boolean; archived: boolean}
type NativeModel = {id?: string; name: string; algorithm: string; execution_profile?: string; io_profile_id?: string; status: string; identity_sha256?: string; qualification_sha256?: string; can_validate?: boolean; reasons?: string[]; error?: string}
type Options = {plans: Page<Plan>; models: {items: NativeModel[]; configured: boolean; reasons: string[]}; capacity: {active_count: number; waiting_count: number; accepting: boolean}}
type Counts = {requested_cases: number; official_denominator: number; scored?: number; success?: number; failure?: number; interrupted?: number; unexecuted?: number; official_unexecuted?: number}
type Stream = Counts & {stream_id: string; eval_seed: number; task_count: number; status: string; reasons: string[]; can_execute: boolean; can_resume: boolean; can_cancel: boolean; state: {cursor: number}; run_id?: string; budget?: unknown}
type Preview = Counts & {plan_id: string; plan_name: string; model_id: string; model_name: string; protocol_id: string; classification: string; ready: boolean; reasons: string[]; streams: {eval_seed: number; task_count: number; requested_cases: number}[]}
type Execution = Counts & {id: string; plan_id?: string; name: string; protocol_id: string; model_name: string; classification: string; status: string; reasons: string[]; streams: Stream[]}
type Attempt = {attempt_id: string; case_id: string; case_index: number; status: string; completed: boolean; outcome: string | null; steps: number | null; success: boolean | null; error?: string | null}
type Boundary = {native?: {steps?: number; simulation_time?: number; sim_state_length?: number; sim_state_preview?: number[]; sim_state_sha256?: string; rng_sha256?: string}; policy_before?: {forward_count?: number; rng?: unknown}; policy_after?: {forward_count?: number; rng?: unknown}; [key: string]: unknown}
type AttemptDetail = {attempt: Attempt; initial: Boundary | null; final: Boundary | null; observations: unknown; trajectory: unknown; media: {phase: string; camera: string; name: string; url: string}[]}
const base = '/robocasa-executions', size = 20, encode = encodeURIComponent
const protocols = ['robocasa-target50-pretrain.v2', 'robocasa-target50-target.v2']
const labels: Record<string, string> = {READY: '资格通过', BLOCKED: '条件待满足', VALIDATING: '真实前向验证中', NOT_INSTALLED: '未完整安装', REJECTED: '验证未通过', RUNNING: '执行中', QUEUED: '排队中', CANCELLING: '取消与清理中', COMPLETE: '已完成', STOPPED: '已停止', INCOMPLETE: '尚未完成', ready: '待执行', running: '执行中', completed: '已完成', interrupted: '中断待重试', success: '任务成功', task_failure: '任务失败', error: '执行异常', cancelled: '已取消', budget_exhausted: '达到本次预算', SUCCEEDED: '执行结束 · 清理中', FAILED: '异常结束 · 清理中', CANCELLED: '取消结束 · 清理中'}
const kinds: Record<string, string> = {complete: '完整协议', official_subset: '协议子集', custom: '自定义条件'}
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

function Status({value}: {value: string}) {
  const style = ['READY', 'COMPLETE', 'completed', 'success'].includes(value) ? 'succeeded' : ['BLOCKED', 'REJECTED', 'error', 'task_failure'].includes(value) ? 'failed' : ['RUNNING', 'VALIDATING', 'running', 'CANCELLING'].includes(value) ? 'running' : 'queued'
  return <span className={`badge status-${style}`}>{labels[value] || value}</span>
}
function Reasons({items}: {items?: string[]}) {
  return items?.length ? <ul className="rw-reasons">{[...new Set(items)].map((reason, index) => <li key={index}>{reason}</li>)}</ul> : null
}
function Metrics({value}: {value: Counts}) {
  return <dl className="rw-metrics">{[['所选任务原始分母', value.official_denominator], ['计划请求案例', value.requested_cases], ['已完成案例', value.scored], ['成功', value.success], ['失败', value.failure], ['请求内未执行', value.unexecuted], ['原分母未执行', value.official_unexecuted ?? value.official_denominator - (value.scored || 0)]].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{count(value as number | undefined)}</dd></div>)}</dl>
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

export default function RobocasaEvaluationsPanel({active = true, navigation, onNavigate}: {active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const [revision, setRevision] = useState(0), [optionsOffset, setOptionsOffset] = useState(0), [executionOffset, setExecutionOffset] = useState(0), [attemptOffset, setAttemptOffset] = useState(0)
  const [planId, setPlanId] = useState(''), [modelId, setModelId] = useState(''), [name, setName] = useState('RoboCasa 原生评测')
  const [executionId, setExecutionId] = useState(''), [streamId, setStreamId] = useState(''), [attemptId, setAttemptId] = useState('')
  const [caseBudget, setCaseBudget] = useState('1'), [actionBudget, setActionBudget] = useState('20000'), [wallSeconds, setWallSeconds] = useState('1800')
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const [previewState, setPreview] = useState<{key: string; value: Preview} | null>(null)
  const action = useRef<{controller: AbortController; scope: string} | null>(null), mounted = useRef(true), createKey = useRef({body: '', key: ''})
  const evidenceRef = useRef<HTMLDivElement>(null)
  const options = useRead<Options>(`${base}/options?offset=${optionsOffset}&limit=${size}`, revision, value => value.models.items.some(model => model.status === 'VALIDATING'), active)
  const records = useRead<Page<Execution>>(`${base}?offset=${executionOffset}&limit=${size}`, revision, value => value.items.some(item => item.status === 'RUNNING'), active)
  const detail = useRead<Execution>(executionId ? `${base}/${encode(executionId)}` : null, revision, value => value.streams.some(activeStream), active)
  const executionMismatch = !!detail.data && !!navigation?.get('plan') && detail.data.plan_id !== navigation.get('plan')
  const executionData = executionMismatch ? null : detail.data
  const models = options.data?.models.items.filter(model => model.algorithm === 'pi05-libero' && isRobocasaModel(model)) || []
  const [linkedPlan, setLinkedPlan] = useState<Plan | null>(null)
  const plan = options.data?.plans.items.find(item => item.id === planId) || (linkedPlan?.id === planId ? linkedPlan : undefined), model = models.find(item => item.id === modelId)
  const stream = executionData?.streams.find(item => item.stream_id === streamId)
  const attemptsPath = stream ? `${base}/${encode(executionId)}/streams/${encode(stream.stream_id)}/attempts` : null
  const attempts = useRead<Page<Attempt>>(attemptsPath ? `${attemptsPath}?offset=${attemptOffset}&limit=${size}` : null, `${revision}:${stream?.status}`, () => !!stream && activeStream(stream), active)
  const attempt = attempts.data?.items.find(item => item.attempt_id === attemptId)
  const evidence = useRead<AttemptDetail>(attemptsPath && attemptId ? `${attemptsPath}/${encode(attemptId)}` : null, `${revision}:${attempt?.status}:${attempt?.steps}:${attempt?.outcome}`, undefined, active)
  const selectionKey = JSON.stringify([planId, modelId, name.trim(), plan?.plan_sha256, model?.identity_sha256, model?.qualification_sha256, model?.status])
  const preview = previewState?.key === selectionKey ? previewState.value : null
  const refresh = () => setRevision(value => value + 1)
  const locationKey = navigation?.toString()
  useEffect(() => {
    if (!active || !navigation) return
    setPlanId(navigation.get('plan') || '')
    setModelId(navigation.get('model') || '')
    setExecutionId(navigation.get('execution') || '')
    setStreamId(navigation.get('stream') || '')
    setAttemptId(navigation.get('attempt') || '')
  }, [active, locationKey])
  const [workspaceMode, setWorkspaceMode] = useState<'create' | 'history'>(navigation?.get('execution') ? 'history' : 'create')
  useEffect(() => {if (active && navigation?.get('execution')) setWorkspaceMode('history')}, [active, locationKey])

  useEffect(() => {
    if (!active || !planId) return
    const controller = new AbortController()
    void request<{id: string; name: string; archived: boolean; plan: {sha256: string; protocol: {id: string}}}>(`/protocol-plans/${encode(planId)}`, {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted) setLinkedPlan({id: value.id, name: value.name, archived: value.archived, plan_sha256: value.plan.sha256, protocol_id: value.plan.protocol.id, executable: protocols.includes(value.plan.protocol.id) && !value.archived})
    }).catch(reason => {if (!controller.signal.aborted) {setLinkedPlan(null); setError('指定计划读取失败：' + requestError(reason))}})
    return () => controller.abort()
  }, [active, planId, revision])

  useEffect(() => {mounted.current = true; return () => {mounted.current = false; action.current?.controller.abort()}}, [])
  useEffect(() => {
    setPreview(null)
    if (action.current?.scope === 'selection') {action.current.controller.abort(); action.current = null; setBusy('')}
  }, [selectionKey])
  useEffect(() => {
    if (!options.data) return
    setPlanId(old => old || options.data!.plans.items.find(item => item.executable && !item.archived && protocols.includes(item.protocol_id))?.id || '')
    setModelId(old => old || models.find(item => item.id && item.status === 'READY')?.id || '')
  }, [options.data])
  useEffect(() => {if (executionData) setStreamId(old => old || executionData!.streams[0]?.stream_id || '')}, [executionData])
  const act = async (label: string, scope: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (action.current) return
    const current = {controller: new AbortController(), scope}; action.current = current; setBusy(label); setError(''); setNotice('')
    try {await work(current.controller.signal)} catch (failure) {if (mounted.current && !current.controller.signal.aborted) setError(requestError(failure))}
    finally {if (action.current === current) {action.current = null; if (mounted.current) setBusy('')}}
  }
  const openExecution = (id: string) => {setWorkspaceMode('history'); onNavigate?.({plan: records.data?.items.find(item => item.id === id)?.plan_id || planId || undefined, execution: id, stream: undefined, attempt: undefined, candidate: undefined}); setExecutionId(id); setStreamId(''); setAttemptId(''); setAttemptOffset(0); setError('')}
  const chooseStream = (id: string) => {onNavigate?.({stream: id, attempt: undefined, candidate: undefined}); setStreamId(id); setAttemptId(''); setAttemptOffset(0); setError('')}
  const body = () => {
    if (!plan?.executable || plan.archived || !protocols.includes(plan.protocol_id)) throw new Error('请选择当前 RoboCasa v2 固定计划')
    if (!model?.id || model.status !== 'READY' || !isRobocasaModel(model)) throw new Error('请选择通过真实前向资格的 RoboCasa 模型')
    if (!name.trim()) throw new Error('请填写执行名称')
    return {plan_id: planId, model_id: modelId, name: name.trim(), capture: true}
  }
  const prepare = () => act('核对执行资格', 'selection', async signal => {
    const value = await request<Preview>(`${base}/preview`, {method: 'POST', body: JSON.stringify(body()), signal}, 150000)
    if (!signal.aborted) {setPreview({key: selectionKey, value}); setNotice('已核对计划与当前资格。创建记录后仍需显式启动种子流。')}
  })
  const create = () => act('创建固定执行记录', 'selection', async signal => {
    if (!preview?.ready) throw new Error('请先重新预览并通过资格检查')
    const payload = JSON.stringify(body())
    if (createKey.current.body !== payload) createKey.current = {body: payload, key: crypto.randomUUID()}
    const value = await request<Execution>(base, {method: 'POST', body: payload, headers: {'Idempotency-Key': createKey.current.key}, signal}, 150000)
    if (!signal.aborted) {openExecution(value.id); setExecutionOffset(0); refresh(); setNotice('已创建执行记录，请设置本次预算并启动种子流。')}
  })
  const validate = () => act('提交 RoboCasa 模型验证', 'model', async signal => {
    const value = await request<{id: string}>(`${base}/models/validate`, {method: 'POST', body: '{}', signal})
    if (!signal.aborted) {setModelId(value.id); refresh(); setNotice('已提交真实前向验证；通过后才可选择此模型执行。')}
  })
  const cancelValidation = (id: string) => act('取消 RoboCasa 模型验证', 'model', async signal => {
    await request(`${base}/models/${encode(id)}/cancel`, {method: 'POST', signal})
    if (!signal.aborted) {refresh(); setNotice('已请求取消模型验证，请等待进程清理完成。')}
  })
  const budgetValid = [[caseBudget, 2500], [actionBudget, 20000000], [wallSeconds, 86400]].every(([value, max]) => /^\d+$/.test(String(value)) && Number(value) >= 1 && Number(value) <= Number(max))
  const command = (kind: 'execute' | 'resume' | 'cancel') => act(kind === 'execute' ? '启动种子流' : kind === 'resume' ? '恢复种子流' : '取消种子流', 'stream', async signal => {
    if (!stream || detail.error || !stream[`can_${kind}`]) throw new Error('运行状态已变化，请刷新后重试')
    if (kind !== 'cancel' && !budgetValid) throw new Error('请填写有效的整数预算')
    await request(`${base}/${encode(executionId)}/streams/${encode(stream.stream_id)}/${kind}`, {method: 'POST', signal,
      ...(kind === 'cancel' ? {} : {body: JSON.stringify({case_budget: Number(caseBudget), action_budget: Number(actionBudget), wall_seconds: Number(wallSeconds)})})}, 150000)
    if (!signal.aborted) {refresh(); setNotice(kind === 'cancel' ? '已请求取消；旧进程清理完成后才可恢复。' : '已进入执行队列，本次预算包含已完成前缀的重放。')}
  })
  const canPreview = !busy && !options.error && !!plan?.executable && !plan.archived && !!model?.id && model.status === 'READY' && !!name.trim()
  const capacity = options.data?.capacity

  return <section id="robocasa-evaluations" className="section-panel robocasa-evaluations" aria-label="RoboCasa 原生工作台">
    <div className="section-heading"><div><h2><Bot size={18}/>π0.5 · RoboCasa 原生工作台</h2><p>PandaOmron · 三路相机与 16 维状态 · 12 维移动操作动作</p></div><button className="icon-button" aria-label="刷新 RoboCasa 工作台" disabled={!!busy} onClick={refresh}><RefreshCw size={16}/></button></div>
    <div className="rw-body">
      <p className="rw-profile-note">RoboCasa 使用独立 checkpoint 与真实前向资格。pretrain 为同划分评测；target 使用 pretrain checkpoint 做迁移测试。</p>
      <p className="rw-note">每条种子流依次执行所有所选任务与案例，策略 RNG 跨任务连续。参考流程一致性仍为 <strong>NOT_VERIFIED</strong>，这里不提供官方成绩或全基准通过结论。</p>
      {error && <p className="rw-error" role="alert">{error}<button className="text-button" disabled={!!busy} onClick={refresh}>重新读取状态</button></p>}{notice && <p className="rw-notice" role="status">{notice}</p>}{busy && <p className="rw-loading" role="status"><LoaderCircle className="spin" size={15}/>{busy}…</p>}
      <nav className="evaluation-local-tabs" aria-label="Robocasa 工作台区域"><button type="button" aria-pressed={workspaceMode === 'create'} onClick={() => setWorkspaceMode('create')}>创建执行</button><button type="button" aria-pressed={workspaceMode === 'history'} onClick={() => setWorkspaceMode('history')}>已有执行与结果</button></nav>
      <div hidden={workspaceMode !== 'create'}>
      <fieldset><legend>1 · 固定计划与 RoboCasa 模型</legend>
        {options.error && <p className="rw-error" role="alert">目录读取失败：{options.error}。请刷新后重试。</p>}
        {options.loading && !options.data ? <p className="rw-loading">正在读取计划与模型资格…</p> : <>
          <div className="rw-capacity"><strong>本机执行容量</strong><span>{capacity?.accepting ? '接受排队' : '暂停接单'} · 活动 {count(capacity?.active_count)} · 等待 {count(capacity?.waiting_count)}</span><small>浏览与刷新只读取状态；验证与执行由排他队列调度。</small></div>
          <div className="rw-form"><label>RoboCasa 固定计划<select aria-label="RoboCasa 固定计划" value={planId} onChange={event => {setPlanId(event.target.value); onNavigate?.({plan: event.target.value})}}><option value="">选择已保存的 v2 计划</option>{planId && !plan && <option value={planId} disabled>指定计划不可用 · {planId}</option>}{linkedPlan?.id === planId && !options.data?.plans.items.some(item => item.id === planId) && <option value={linkedPlan.id}>{linkedPlan.name} · 指定计划</option>}{options.data?.plans.items.map(item => <option key={item.id} value={item.id} disabled={!item.executable || item.archived || !protocols.includes(item.protocol_id)}>{item.name} · {item.protocol_id.includes('target50-target') ? 'target 迁移测试' : item.protocol_id.includes('target50-pretrain') ? 'pretrain' : item.protocol_id}{item.archived ? ' · 已归档' : ''}</option>)}</select></label><label>RoboCasa 模型版本<select aria-label="RoboCasa 模型版本" value={modelId} onChange={event => {setModelId(event.target.value); onNavigate?.({model: event.target.value})}}><option value="">选择已通过资格的模型</option>{modelId && !models.some(item => item.id === modelId) && <option value={modelId} disabled>指定版本不可用 · {modelId}</option>}{models.filter(item => item.id).map(item => <option key={item.id} value={item.id} disabled={item.status !== 'READY'}>{item.name} · {labels[item.status] || item.status}</option>)}</select></label><label>执行名称<input aria-label="RoboCasa 执行名称" value={name} maxLength={160} onChange={event => setName(event.target.value)}/></label><div className="rw-capture-note"><Camera size={18}/><span>保存真实首尾三相机图像<small>左视角、右视角、腕部相机</small></span></div></div>
          <Pager offset={optionsOffset} total={options.data?.plans.total || 0} loading={options.loading || !!busy} label="计划" change={setOptionsOffset}/>
          {!options.data?.plans.items.some(item => protocols.includes(item.protocol_id) && item.executable && !item.archived) && <p className="rw-empty">当前页没有可用的 RoboCasa v2 计划。请翻页查找，或在<a href={workspaceHref('evaluation', 'protocols')}>协议工作台</a>选择 pretrain / target v2 并保存计划。</p>}
          <Reasons items={options.data?.models.reasons}/><div className="rw-models">{models.map((item, index) => <article className="rw-model" key={item.id || index}><div className="rw-heading"><strong>{item.name}</strong><Status value={item.status}/></div><p className="rw-muted">π0.5 · RoboCasa PandaOmron</p><Reasons items={[...(item.reasons || []), ...(item.error ? [item.error] : [])]}/>{item.status === 'VALIDATING' && item.id && <button className="button secondary" disabled={!!busy} onClick={() => void cancelValidation(item.id!)}><Square size={13}/>取消此模型验证</button>}</article>)}</div>
          <div className="rw-actions"><button className="button secondary" disabled={!!busy || !!options.error || !models.some(item => item.can_validate)} onClick={() => void validate()}><ShieldCheck size={15}/>验证 RoboCasa 模型</button><span className="rw-muted">资格范围为真实原生输入与模型前向，任务效果由后续案例评测产生。</span></div>
          <div className="rw-actions"><button className="button primary" disabled={!canPreview} onClick={() => void prepare()}><FileCheck2 size={15}/>预览 RoboCasa 执行资格</button><button className="button secondary" disabled={!canPreview || !preview?.ready} onClick={() => void create()}>创建 RoboCasa 执行记录</button></div>
        </>}
      </fieldset>
      {preview && <div className="rw-preview" aria-label="RoboCasa 执行预览"><div className="rw-heading"><h3>{preview.plan_name} · {kinds[preview.classification] || preview.classification}</h3><Status value={preview.ready ? 'READY' : 'BLOCKED'}/></div><p>{preview.model_name} · {preview.streams.length} 条种子流</p><Metrics value={preview}/><Reasons items={preview.reasons}/><p className="rw-muted">所选任务每项以 50 个案例作为原始分母；案例子集不会改写完整分母。</p><Evidence title="预览的任务范围与种子流" value={preview.streams}/></div>}
      </div>
      <div hidden={workspaceMode !== 'history'}>
      <div className="rw-history"><h3>2 · 已保存的 RoboCasa 执行</h3>{records.error && <p className="rw-error" role="alert">执行列表读取失败：{records.error}</p>}<label>选择 RoboCasa 执行<select aria-label="选择 RoboCasa 执行" value={executionId} disabled={!!busy} onChange={event => openExecution(event.target.value)}><option value="">选择执行记录</option>{executionData?.id === executionId && !records.data?.items.some(item => item.id === executionId) && <option value={executionId}>指定执行 · {executionId}</option>}{records.data?.items.map(item => <option key={item.id} value={item.id}>{item.name} · {labels[item.status] || item.status}</option>)}</select></label><Pager offset={executionOffset} total={records.data?.total || 0} loading={records.loading || !!busy} label="执行" change={setExecutionOffset}/>{!records.loading && !records.data?.total && !records.error && <p className="rw-empty">尚无 RoboCasa 执行记录。</p>}</div>
      {executionMismatch && <p className="rw-error" role="alert">指定执行不属于链接中的固定计划，请重新选择记录或核对计划 ID。</p>}
      {detail.loading && <p className="rw-loading">正在读取执行详情…</p>}{detail.error && <p className="rw-error" role="alert">执行详情读取失败：{detail.error}。运行按钮已停用，请刷新。</p>}
      {executionData && <div className="rw-execution" aria-label="RoboCasa 执行详情"><div className="rw-heading"><h3>{executionData.name}</h3><Status value={executionData.status}/></div><p>{executionData.model_name} · {kinds[executionData.classification] || executionData.classification}</p><Metrics value={executionData}/><Reasons items={executionData.reasons}/><p className="rw-muted">成功或跑满任务时限的失败才完成一个案例。取消、异常与预算中断保留当前案例，未执行案例仍留在原分母中。</p>
        {streamId && !stream && <p className="rw-error" role="alert">指定种子流不属于此执行，请明确选择可用种子流。</p>}<label>评测种子流<select aria-label="RoboCasa 评测种子流" value={streamId} disabled={!!busy} onChange={event => chooseStream(event.target.value)}>{executionData.streams.map(item => <option key={item.stream_id} value={item.stream_id}>种子 {item.eval_seed} · {item.task_count} 个任务 / {item.requested_cases} 个案例 · {labels[item.status] || item.status}</option>)}</select></label>
        {stream && <div className="rw-stream" aria-label="RoboCasa 种子流详情"><div className="rw-heading"><h3>种子 {stream.eval_seed} · {stream.task_count} 个任务的连续流</h3><Status value={stream.status}/></div><Metrics value={stream}/><Reasons items={stream.reasons}/>
          <fieldset disabled={!!busy || !!detail.error}><legend>3 · 本次执行预算</legend><div className="rw-form rw-budget"><label>本次新增案例上限<input aria-label="本次新增案例上限" type="number" min="1" max="2500" step="1" value={caseBudget} onChange={event => setCaseBudget(event.target.value)}/></label><label>本次动作预算<input aria-label="本次动作预算" type="number" min="1" max="20000000" step="1" value={actionBudget} onChange={event => setActionBudget(event.target.value)}/></label><label>本次时间预算（秒）<input aria-label="本次时间预算" type="number" min="1" max="86400" step="1" value={wallSeconds} onChange={event => setWallSeconds(event.target.value)}/></label></div>
            <p className="rw-muted">恢复会重放已完成前缀，再恢复策略 RNG；重放消耗本次动作与时间预算，但不重复计分。预算不足时可在清理完成后增加本次预算继续。</p>{!budgetValid && <p className="rw-warning">请填写整数：案例 1–2500，动作 1–20000000，时间 1–86400 秒。</p>}
            <div className="rw-actions"><button className="button primary" disabled={!stream.can_execute || !budgetValid} onClick={() => void command('execute')}><Play size={14}/>启动此种子流</button><button className="button secondary" disabled={!stream.can_resume || !budgetValid} onClick={() => void command('resume')}><RefreshCw size={14}/>恢复此种子流</button><button className="button secondary" disabled={!stream.can_cancel} onClick={() => void command('cancel')}><Square size={14}/>取消此种子流</button></div>
          </fieldset><Evidence title="种子流进度与最近一次预算" value={{progress: stream.state, budget: stream.budget, interrupted_attempts: stream.interrupted}}/>
          <h4>案例尝试记录</h4>{attempts.error && <p className="rw-error" role="alert">尝试记录读取失败：{attempts.error}</p>}<div className="rw-table-scroll"><table><thead><tr><th>顺序案例</th><th>状态</th><th>结果</th><th>动作数</th><th>证据</th></tr></thead><tbody>{attempts.data?.items.map(item => <tr key={item.attempt_id}><td>案例 {item.case_index + 1}<small>{item.completed ? '已计入完成数' : '尚未完成此案例'}</small></td><td><Status value={item.status}/></td><td>{item.outcome ? labels[item.outcome] || item.outcome : '等待结果'}{item.error && <small>{item.error}</small>}</td><td>{count(item.steps)}</td><td><button className="text-button" aria-label={`查看案例 ${item.case_index + 1} 尝试 ${item.attempt_id} 证据`} onClick={() => {setAttemptId(item.attempt_id); onNavigate?.({attempt: item.attempt_id}); window.setTimeout(() => evidenceRef.current?.scrollIntoView({block: 'nearest'}), 0)}}>首尾图与状态</button></td></tr>)}</tbody></table></div>
          {!attempts.loading && !attempts.data?.items.length && !attempts.error && <p className="rw-empty">此种子流尚无案例尝试。</p>}<Pager offset={attemptOffset} total={attempts.data?.total || 0} loading={attempts.loading} label="尝试" change={offset => {setAttemptOffset(offset); setAttemptId(''); onNavigate?.({attempt: undefined})}}/>
          <div ref={evidenceRef}>{evidence.loading && <p className="rw-loading">正在读取案例证据…</p>}{evidence.error && <p className="rw-error" role="alert">案例证据读取失败：{evidence.error}</p>}{evidence.data && <div className="rw-candidate" aria-label="RoboCasa 案例证据"><h4>案例 {evidence.data.attempt.case_index + 1} · {labels[evidence.data.attempt.outcome || evidence.data.attempt.status] || evidence.data.attempt.status}</h4><p className="rw-muted">图像来自本次尝试的初始与最终观测；未保存的阶段保持为空。</p>{evidence.data.media.length ? <div className="rw-media">{evidence.data.media.map(item => <figure key={item.name}><a href={item.url} target="_blank" rel="noreferrer"><img src={item.url} alt={`${item.phase === 'initial' ? '初始' : '最终'} · ${cameras[item.camera] || item.camera}`} loading="lazy"/></a><figcaption>{item.phase === 'initial' ? '初始' : '最终'} · {cameras[item.camera] || item.camera}</figcaption></figure>)}</div> : <p className="rw-empty">本次尝试没有可读取的相机图像。</p>}<div className="rc-boundaries"><BoundarySummary title="初始边界" value={evidence.data.initial}/><BoundarySummary title="最终边界" value={evidence.data.final}/></div><Evidence title="观测、轨迹首尾与尝试标识" value={{attempt: evidence.data.attempt, observations: evidence.data.observations, trajectory: evidence.data.trajectory}}/></div>}</div>
        </div>}
      </div>}
      </div>
    </div>
  </section>
}
