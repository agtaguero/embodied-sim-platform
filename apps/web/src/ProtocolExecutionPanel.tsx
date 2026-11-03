import {useEffect, useRef, useState} from 'react'
import {api} from './api'
import {isSingleArmModel, modelOptionLabel} from './external-models'
import type {ModelOptionIdentity} from './external-models'
import type {Run} from './api'
import {workspaceHref} from './workspace-navigation'
import './protocol-execution.css'

type Status = 'READY' | 'BLOCKED' | 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
type ModelOption = ModelOptionIdentity & {id: string; name: string; algorithm: string; model_kind: string; status: string}
type Progress = {completed_cases: number; finished_cases: number; successes: number; denominator: number; coverage: number; success_rate: number | null}
type Binding = {
  plan_id: string; model_id: string; model_name: string; capture: boolean; status: Status; reasons: string[]
  requested_cases: number; effective_case_denominator: number; runnable_cases: number; blocked_cases: number
  protocol: {id: string; sha256: string}; plan_sha256: string; case_set_sha256: string; classification: string
  execution_available: boolean; execution_mode: string; official_benchmark_score: false
  reference_seed?: number | null
  denominators?: {protocol_expected_cases: number; reference_selected_cases: number}
}
type Execution = Binding & {id: string; created_at: string; started: boolean; can_resume: boolean; counts: Partial<Record<Status, number>>; progress: Progress}
type Episode = {outcome?: string; success?: boolean | number; steps?: number; termination?: unknown; images?: Record<string, {path: string; sha256?: string}>; error?: unknown}
type CaseResult = {execution_status?: string; success?: boolean | number; summary?: Record<string, unknown>; episodes?: Episode[]; case_id?: string; plan_sha256?: string; provenance?: Record<string, unknown>; protocol_execution?: {renders?: Record<string, string>}; [key: string]: unknown}
type Attempt = {ordinal: number; run_id: string; status: Status; error?: string | null; run_deleted?: boolean}
type Case = {
  case_id: string; configuration_id: string; task_id: string; episode_index: number
  eval_seed: number | null; policy_seed?: number; scenario: {kind?: string; init_state_index?: number | null}
  execution_seed_binding?: {policy_seed: number; rule: string} | null
  status: Status; blockers: {code: string; detail: string}[]; run_id: string | null; run_deleted: boolean
  attempts: Attempt[]; result: CaseResult | null; error?: string | null; run_artifacts_available?: boolean
}
type Page<T> = {items: T[]; total: number}
type Options = {models: ModelOption[]; defaults: {capture: boolean}; supported_protocol_ids: string[]}
type Plan = {id: string; archived: boolean; protocolId: string; classification: string}

const referenceProtocol = 'libero-full130-reference.v1'
const pageSize = 25
const names: Record<Status, string> = {READY: '可执行', BLOCKED: 'BLOCKED · 条件未满足', queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行异常', cancelled: '已取消'}
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请稍后重试'
const show = (value: unknown) => value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value)
const count = (value: number) => value.toLocaleString('zh-CN')
const percent = (value: number) => `${(value * 100).toLocaleString('zh-CN', {maximumFractionDigits: 2})}%`
const isActive = (status?: Status) => status === 'queued' || status === 'running'
const statusClass = (status: Status) => status === 'READY' ? 'succeeded' : status === 'BLOCKED' ? 'failed' : status
const imageRoles = [['before_png_base64', '初始 · 场景相机'], ['before_wrist_png_base64', '初始 · 腕部相机'], ['after_png_base64', '结束 · 场景相机'], ['after_wrist_png_base64', '结束 · 腕部相机']] as const

function caseOutcome(item: Case) {
  if (item.status === 'succeeded' && item.result?.execution_status === 'completed') {
    return item.result.success ? '任务成功' : '任务失败（正常结束）'
  }
  return names[item.status]
}

function Qualification({value}: {value: Binding}) {
  return <div className="pe-qualification">
    <div className="pe-heading"><strong>执行资格</strong><span className={`badge status-${statusClass(value.status)}`}>{names[value.status]}</span></div>
    <div className="pe-metrics">{[
      ['实际请求案例', value.requested_cases], ['固定有效分母', value.effective_case_denominator],
      ['可执行案例', value.runnable_cases], ['阻塞案例', value.blocked_cases],
    ].map(([label, value]) => <div key={label}><span>{label}</span><strong>{count(Number(value))}</strong></div>)}</div>
    {value.denominators && <p className="pe-muted">协议完整分母 {count(value.denominators.protocol_expected_cases)} · 所选配置参考分母 {count(value.denominators.reference_selected_cases)}</p>}
    {value.protocol.id === referenceProtocol && <p className="pe-muted">执行绑定的参考种子：{value.reference_seed == null ? '使用计划中的显式种子' : value.reference_seed} · 原计划分类：{value.classification}</p>}
    {!!value.reasons.length && <ul className="pe-reasons">{value.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
    {value.blocked_cases > 0 && <p className="pe-muted">缺项案例保留在冻结绑定和分母中。{value.execution_available ? '仅具备资格的案例进入队列。' : '当前没有可执行案例，可保存 BLOCKED 绑定供审查。'}</p>}
  </div>
}

export default function ProtocolExecutionPanel({plan, onSelectRun, active = true, navigation, onNavigate}: {plan: Plan; onSelectRun?: (run: Run) => void; active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const [options, setOptions] = useState<Options | null>(null)
  const [modelId, setModelId] = useState(''), [capture, setCapture] = useState(true)
  const [referenceSeed, setReferenceSeed] = useState('42')
  const [preview, setPreview] = useState<Binding | null>(null)
  const [history, setHistory] = useState<Page<Execution>>({items: [], total: 0}), [historyOffset, setHistoryOffset] = useState(0)
  const [executionId, setExecutionId] = useState(''), [execution, setExecution] = useState<Execution | null>(null)
  const [cases, setCases] = useState<Page<Case>>({items: [], total: 0}), [offset, setOffset] = useState(0)
  const [evidence, setEvidence] = useState<Case | null>(null)
  const [optionsLoading, setOptionsLoading] = useState(true), [historyLoading, setHistoryLoading] = useState(true), [detailLoading, setDetailLoading] = useState(false)
  const [optionsError, setOptionsError] = useState(''), [historyError, setHistoryError] = useState(''), [detailError, setDetailError] = useState('')
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [revision, setRevision] = useState(0)
  const initialized = useRef(false), actionController = useRef<AbortController | null>(null)
  const requestKey = useRef({body: '', key: ''})
  const locationKey = navigation?.toString()
  useEffect(() => {if (!active || !navigation) return; setModelId(navigation.get('model') || ''); setExecutionId(navigation.get('execution') || '')}, [active, locationKey])
  const isReference = plan.protocolId === referenceProtocol
  const supported = !!options?.supported_protocol_ids.includes(plan.protocolId)

  useEffect(() => () => actionController.current?.abort(), [])
  useEffect(() => {setPreview(null)}, [plan.archived, modelId, capture, referenceSeed])
  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    setOptionsLoading(true); setOptionsError('')
    void api<Options>(`/protocol-executions/options?plan_id=${encodeURIComponent(plan.id)}`, {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return
      setOptions({...value, models: value.models.filter(model => isSingleArmModel(model))})
      const ready = value.models.filter(model => model.status === 'READY' && isSingleArmModel(model))
      setModelId(previous => previous || ready[0]?.id || '')
      if (!initialized.current) {setCapture(value.defaults.capture); initialized.current = true}
    }).catch(error => {if (!controller.signal.aborted) setOptionsError(message(error))})
      .finally(() => {if (!controller.signal.aborted) setOptionsLoading(false)})
    return () => controller.abort()
  }, [active, plan.id, revision])

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    setHistoryLoading(true); setHistoryError('')
    void api<Page<Execution>>(`/protocol-executions?plan_id=${encodeURIComponent(plan.id)}&offset=${historyOffset}&limit=20`, {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return
      setHistory(value)
    }).catch(error => {if (!controller.signal.aborted) setHistoryError(message(error))})
      .finally(() => {if (!controller.signal.aborted) setHistoryLoading(false)})
    return () => controller.abort()
  }, [active, plan.id, historyOffset, revision])

  useEffect(() => {
    setExecution(null); setCases({items: [], total: 0}); setEvidence(null); setDetailError('')
  }, [executionId])

  // Poll only compact execution status and the current page. Full evidence is requested by a user action.
  useEffect(() => {
    if (!active) return
    if (!executionId) return
    const controller = new AbortController()
    let timer = 0, polling = false
    setDetailLoading(true); setDetailError('')
    const refresh = async () => {
      const responses = await Promise.allSettled([
        api<Execution>(`/protocol-executions/${encodeURIComponent(executionId)}`, {signal: controller.signal}),
        api<Page<Case>>(`/protocol-executions/${encodeURIComponent(executionId)}/cases?offset=${offset}&limit=${pageSize}`, {signal: controller.signal}),
      ])
      if (controller.signal.aborted) return
      const errors: string[] = []
      if (responses[0].status === 'fulfilled') {
        const value = responses[0].value
        if (value.plan_id !== plan.id) {setExecution(null); errors.push('指定执行不属于此固定计划，请核对链接中的计划与执行 ID。')}
        else {setExecution(value); polling = isActive(value.status)}
        setHistory(previous => ({...previous, items: previous.items.map(item => item.id === value.id ? value : item)}))
      } else errors.push(`执行状态：${message(responses[0].reason)}`)
      if (responses[1].status === 'fulfilled') setCases(responses[1].value)
      else errors.push(`案例列表：${message(responses[1].reason)}`)
      setDetailError(errors.join('；')); setDetailLoading(false)
      if (polling) timer = window.setTimeout(() => void refresh(), 5000)
    }
    void refresh()
    return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, plan.id, executionId, offset, revision])

  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (actionController.current) return
    const controller = new AbortController()
    actionController.current = controller; setBusy(label); setError(''); setNotice('')
    try {await work(controller.signal)} catch (error) {if (!controller.signal.aborted) setError(message(error))}
    finally {if (!controller.signal.aborted) setBusy(''); if (actionController.current === controller) actionController.current = null}
  }
  const request = () => {
    const seed = referenceSeed.trim() === '' ? null : Number(referenceSeed)
    if (isReference && seed !== null && (!Number.isInteger(seed) || seed < 0 || seed >= 2 ** 31)) throw new Error('参考评测种子须为 0 至 2147483647 的整数，或留空使用计划中的显式种子。')
    return JSON.stringify({plan_id: plan.id, model_id: modelId, capture, ...(isReference ? {reference_seed: seed} : {})})
  }
  const freeze = () => act('冻结执行绑定', async signal => {
    const body = request()
    if (requestKey.current.body !== body) requestKey.current = {body, key: crypto.randomUUID()}
    const value = await api<Execution>('/protocol-executions', {method: 'POST', headers: {'Idempotency-Key': requestKey.current.key}, body, signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}
    setExecutionId(value.id); onNavigate?.({execution: value.id, plan: plan.id}); setOffset(0); setHistoryOffset(0); setRevision(old => old + 1)
    setNotice(`已保存冻结绑定，全部 ${count(value.requested_cases)} 个案例与分母均保留。`)
  })
  const command = (action: 'execute' | 'resume' | 'cancel') => act({execute: '提交执行', resume: '恢复执行', cancel: '取消执行'}[action], async signal => {
    const value = await api<Execution>(`/protocol-executions/${encodeURIComponent(executionId)}/${action}`, {method: 'POST', signal})
    if (signal.aborted) return
    setExecution(value); setRevision(old => old + 1)
    setNotice(action === 'cancel' ? '已请求取消；运行清理结束后可恢复取消或异常案例。' : '已提交本地串行队列，请查看当前案例进度。')
  })
  const readEvidence = (item: Case) => act('读取案例证据', async signal => {
    const value = await api<Case>(`/protocol-executions/${encodeURIComponent(executionId)}/cases/${encodeURIComponent(item.case_id)}`, {signal})
    if (!signal.aborted) setEvidence(value)
  })
  const download = (item: Case) => act('下载案例结果', async signal => {
    if (!item.result) return
    let blob: Blob | null = null
    if (item.run_id && !item.run_deleted) {
      try {
        const response = await fetch(`/api/runs/${encodeURIComponent(item.run_id)}/artifacts/result.json`, {signal})
        if (response.ok) blob = await response.blob()
      } catch (error) {if (signal.aborted) throw error}
    }
    if (signal.aborted) return
    // The ledger is the durable fallback when the run or its artifacts have been deleted.
    if (!blob) blob = new Blob([JSON.stringify(item.result, null, 2)], {type: 'application/json'})
    const url = URL.createObjectURL(blob), link = document.createElement('a')
    link.href = url; link.download = `${item.case_id}-result.json`; link.click(); URL.revokeObjectURL(url)
  })
  const openRun = (item: Case) => act('读取关联运行', async signal => {
    if (!item.run_id || item.run_deleted || !onSelectRun) return
    const run = await api<Run>(`/runs/${encodeURIComponent(item.run_id)}`, {signal})
    if (!signal.aborted) onSelectRun(run)
  })
  const readyModels = options?.models.filter(model => model.status === 'READY') || []
  const progress = execution?.progress
  const attempted = Object.values(execution?.counts || {}).reduce((total, value) => total + value, 0)
  const selectedHistory = history.items.some(item => item.id === executionId)
  const evidenceEpisode = evidence?.result?.episodes?.[0]
  const evidenceChanged = evidence && cases.items.some(item => item.case_id === evidence.case_id && (item.run_id !== evidence.run_id || item.status !== evidence.status || item.run_deleted !== evidence.run_deleted))
  const evidenceMediaDeleted = evidence?.run_deleted || cases.items.some(item => item.case_id === evidence?.case_id && item.run_deleted)
  const evidenceImages = imageRoles.flatMap(([key, label]) => {
    const content = evidence?.result?.protocol_execution?.renders?.[key]
    return typeof content === 'string' && content ? [{key, label, content}] : []
  })

  return <section className="protocol-execution" aria-label="固定协议真实执行">
    <div className="pe-heading"><div><h3>固定协议真实执行</h3><p>绑定已保存计划、READY 模型和捕获条件，逐案例保存真实结果。</p></div><span className="badge status-queued">{plan.classification} · 本地串行队列</span></div>
    <p className="pe-muted">LIBERO 参考协议使用 5 步零动作等待，默认评分上限 600 步；既有实验适配协议使用 10 步张开夹爪等待。自定义评分上限按冻结计划执行，等待不计入评分步数。结果保留原计划分类与全部案例，不提供官方基准分数。</p>
    {isReference && <p className="pe-muted">当前按串行案例、独立策略重置和等待后观测执行。上游向量环境的种子分配与模型管线未逐行复现，原计划分类不代表已取得官方协议一致性认证。</p>}
    {!optionsLoading && options && !supported && <p className="pe-warning" role="status">BLOCKED：当前计划的协议尚未开放真实执行；预览和保存绑定仍保留完整案例分母。</p>}
    {plan.archived && <p className="pe-warning" role="status">原计划已归档：禁止新建绑定、启动与恢复。可查看历史或取消正在执行的任务；返回协议页解除归档后可再次校验执行资格。</p>}
    {[optionsError, historyError, detailError, error].filter(Boolean).map((value, index) => <p className="registry-error" role="alert" key={index}>{value}</p>)}
    {notice && <p role="status">{notice}</p>}
    <fieldset disabled={!!busy || optionsLoading || plan.archived}>
      <legend>新建冻结执行绑定</legend>
      <div className="pe-form">
        <label>执行模型（READY）<select aria-label="协议执行模型" value={modelId} onChange={event => {setModelId(event.target.value); onNavigate?.({model: event.target.value}); setPreview(null)}}>
          {!readyModels.length && <option value="">{optionsLoading ? '正在读取模型…' : '暂无 READY 模型'}</option>}
          {modelId && !readyModels.some(model => model.id === modelId) && <option value={modelId} disabled>指定版本不可用 · {modelId}</option>}{readyModels.map(model => <option key={model.id} value={model.id}>{modelOptionLabel(model)} · {model.algorithm} · {model.id}</option>)}
        </select></label>
        {isReference && <label>参考评测种子<input aria-label="参考评测种子" type="number" min={0} max={2147483647} step={1} value={referenceSeed} onChange={event => setReferenceSeed(event.target.value)}/><small>所有案例共用此种子，不按初态序号递增。留空时使用计划中的显式种子；两处同时填写须一致。种子随执行绑定保存。</small></label>}
        <label className="pe-check"><input type="checkbox" checked={capture} onChange={event => {setCapture(event.target.checked); setPreview(null)}}/><span>保存首尾相机图像<small>关闭时仍保存案例结果、动作轨迹与执行身份。</small></span></label>
      </div>
      {!optionsLoading && !readyModels.length && <p className="pe-muted">需要已通过验证的 READY VLA 模型才能预览并冻结绑定。</p>}
      <div className="protocol-actions">
        <button className="button secondary" disabled={!readyModels.some(model => model.id === modelId) || !!optionsError} onClick={() => void act('预览执行资格', async signal => {const value = await api<Binding>('/protocol-executions/preview', {method: 'POST', body: request(), signal}); if (!signal.aborted) setPreview(value)})}>预览执行资格</button>
        <button className="button primary" disabled={!readyModels.some(model => model.id === modelId) || !preview || !!optionsError} onClick={() => void freeze()}>冻结执行绑定</button>
        <span className="pe-muted">先预览资格，再冻结；保存 BLOCKED 绑定不会启动任务。</span>
      </div>
    </fieldset>
    {preview && <div aria-label="执行资格预览"><Qualification value={preview}/></div>}
    <div className="pe-history">
      <div className="pe-heading"><h4>已有执行记录</h4><button className="button secondary" disabled={!!busy || optionsLoading || historyLoading || detailLoading} onClick={() => setRevision(old => old + 1)}>刷新执行记录</button></div>
      <label>选择冻结执行<select aria-label="选择冻结执行" value={executionId} disabled={!!busy || historyLoading} onChange={event => {setExecutionId(event.target.value); onNavigate?.({execution: event.target.value}); setOffset(0)}}>
        {!executionId && <option value="">{historyLoading ? '正在读取执行记录…' : '暂无执行记录'}</option>}
        {executionId && !selectedHistory && <option value={executionId}>{execution?.model_name || '当前执行'} · {executionId}</option>}
        {history.items.map(item => <option key={item.id} value={item.id}>{item.model_name} · {names[item.status]} · {item.capture ? '捕获开启' : '捕获关闭'} · {item.id}</option>)}
      </select></label>
      <div className="protocol-actions"><button className="text-button" disabled={historyOffset === 0 || historyLoading || !!busy} onClick={() => setHistoryOffset(old => Math.max(0, old - 20))}>上一页执行</button><span>{count(history.total)} 份绑定 · 本页 {history.total ? historyOffset + 1 : 0}–{Math.min(historyOffset + 20, history.total)}</span><button className="text-button" disabled={historyOffset + 20 >= history.total || historyLoading || !!busy} onClick={() => setHistoryOffset(old => old + 20)}>下一页执行</button></div>
    </div>
    {(busy || detailLoading) && <p role="status">{busy || '正在读取执行与案例'}…</p>}
    {execution && <div className="pe-record" aria-label="冻结执行详情">
      <div className="pe-heading"><h4>{execution.model_name}</h4><span className={`badge status-${statusClass(execution.status)}`}>{names[execution.status]}</span></div>
      <p>执行 ID：<code>{execution.id}</code><br/>冻结时间：{new Date(execution.created_at).toLocaleString('zh-CN')} · 图像捕获{execution.capture ? '开启' : '关闭'}</p>
      <details><summary>冻结身份与完整资格</summary><p>模型：<code>{execution.model_id}</code></p><p>协议：<code>{execution.protocol.id}</code></p><p>协议 SHA256：<code>{execution.protocol.sha256}</code></p><p>计划 SHA256：<code>{execution.plan_sha256}</code></p><p>案例集合 SHA256：<code>{execution.case_set_sha256}</code></p><Qualification value={execution}/><p className="pe-muted">上述资格是冻结时快照；启动与恢复时会重新核对原计划、模型、环境和实现身份。</p></details>
      {progress && <><div className="pe-metrics">{[
        ['固定有效分母', progress.denominator], ['已正常完成', progress.completed_cases],
        ['未形成有效结果', Math.max(0, progress.denominator - progress.completed_cases)], ['任务成功', progress.successes],
        ['正常任务失败', Math.max(0, progress.completed_cases - progress.successes)], ['执行异常', execution.counts.failed || 0],
        ['已取消', execution.counts.cancelled || 0], ['尚未发起（含阻塞）', Math.max(0, execution.requested_cases - attempted)],
      ].map(([label, value]) => <div key={label}><span>{label}</span><strong>{count(Number(value))}</strong></div>)}</div>
        <p>实际请求 {count(execution.requested_cases)} · 可执行 {count(execution.runnable_cases)} · 阻塞 {count(execution.blocked_cases)} · 已结束 {count(progress.finished_cases)} · 排队 {execution.counts.queued || 0} · 运行 {execution.counts.running || 0}</p>
        <p>有效结果覆盖率 <strong>{percent(progress.coverage)}</strong> · 自定义案例成功率 <strong>{progress.success_rate == null ? '结果未齐，暂不计算' : percent(progress.success_rate)}</strong></p>
      </>}
      <div className="protocol-actions">
        <button className="button primary" disabled={!!busy || detailLoading || !!detailError || plan.archived || execution.started || !execution.execution_available || !supported} onClick={() => void command('execute')}>启动真实执行</button>
        <button className="button secondary" disabled={!!busy || !isActive(execution.status)} onClick={() => void command('cancel')}>取消执行</button>
        <button className="button secondary" disabled={!!busy || detailLoading || !!detailError || plan.archived || !execution.can_resume || !supported} onClick={() => void command('resume')}>恢复取消／异常案例</button>
      </div>
      <p className="pe-muted">恢复只为取消或执行异常的案例追加尝试，不覆盖正常完成但任务失败的结果。{isActive(execution.status) ? '执行期间每 5 秒刷新状态与当前页案例。' : '当前未轮询；可手动刷新执行记录。'}</p>
      <div className="pe-case-list" aria-label="执行案例结果"><h4>全部冻结案例与持久结果</h4><div className="pe-table-scroll"><table><thead><tr><th>配置／案例</th><th>初态与种子</th><th>执行／任务结果</th><th>尝试与证据</th></tr></thead><tbody>{cases.items.map(item => <tr key={item.case_id}>
        <td>{item.configuration_id}<small>回合 {item.episode_index + 1}</small><code>{item.case_id}</code></td>
        <td>保存初态：{show(item.scenario.init_state_index)}<small>计划评测种子：{show(item.eval_seed)}</small><small>计划策略种子：{show(item.policy_seed)}</small>{item.execution_seed_binding && <small>实际绑定种子：{item.execution_seed_binding.policy_seed}</small>}</td>
        <td><strong>{caseOutcome(item)}</strong>{item.result?.episodes?.[0] && <small>控制步数：{show(item.result.episodes[0].steps)}<br/>终止：{show(item.result.episodes[0].termination)}</small>}{item.error && <p className="pe-error-text">{item.error}</p>}{!!item.blockers.length && <details><summary>阻塞原因（{item.blockers.length}）</summary>{item.blockers.map((blocker, index) => <p key={index}>{blocker.detail}</p>)}</details>}</td>
        <td>{item.attempts.length} 次尝试{item.run_deleted && <small>运行已删除，结果仍保留</small>}<div className="pe-case-actions"><button className="text-button" disabled={!!busy} onClick={() => void readEvidence(item)}>查看案例证据</button>{item.run_id && !item.run_deleted && onSelectRun && <button className="text-button" disabled={!!busy} onClick={() => void openRun(item)}>打开关联运行</button>}</div></td>
      </tr>)}</tbody></table></div>
        {!cases.items.length && !detailLoading && <p className="pe-muted">{detailError ? '案例暂时无法读取，请刷新重试。' : '本页暂无案例。'}</p>}
        <div className="protocol-actions"><button className="button secondary" disabled={offset === 0 || !!busy || detailLoading} onClick={() => {setOffset(old => Math.max(0, old - pageSize)); setCases({items: [], total: cases.total}); setEvidence(null)}}>上一页执行案例</button><span>{cases.total ? offset + 1 : 0}–{Math.min(offset + pageSize, cases.total)} / {count(cases.total)}</span><button className="button secondary" disabled={offset + pageSize >= cases.total || !!busy || detailLoading} onClick={() => {setOffset(old => old + pageSize); setCases({items: [], total: cases.total}); setEvidence(null)}}>下一页执行案例</button></div>
      </div>
      {evidence && <div className="pe-evidence" aria-label="案例完整证据"><div className="pe-heading"><h4>案例证据快照</h4><button className="text-button" disabled={!!busy} onClick={() => setEvidence(null)}>收起证据</button></div><p><code>{evidence.case_id}</code></p>
        {evidenceChanged && <p className="pe-warning">此案例状态已变化，以下保留上次读取的证据快照；请刷新证据查看最新尝试。</p>}
        <p><strong>{caseOutcome(evidence)}</strong> · {evidence.attempts.length} 次尝试</p>
        {evidenceMediaDeleted && <p className="pe-warning">关联运行已删除，媒体文件不可用。持久案例结果和尝试账本仍可读取、下载。</p>}
        <div className="protocol-actions"><button className="button secondary" disabled={!!busy} onClick={() => void readEvidence(evidence)}>刷新案例证据</button><button className="button secondary" disabled={!!busy || !evidence.result} onClick={() => void download(evidence)}>下载案例结果 JSON</button></div>
        {evidence.result ? <><p>执行状态：<code>{evidence.result.execution_status}</code> · 控制步数：{show(evidenceEpisode?.steps)} · 终止原因：{show(evidenceEpisode?.termination)}</p>
          <p>结果绑定计划：<code>{evidence.result.plan_sha256}</code></p>
          {evidenceEpisode?.error != null && <p className="pe-error-text">{show(evidenceEpisode.error)}</p>}
          <details><summary>结果摘要与溯源</summary><pre>{JSON.stringify({summary: evidence.result.summary, provenance: evidence.result.provenance}, null, 2)}</pre></details>
          {!evidenceMediaDeleted && !!evidenceImages.length && <div className="pe-images">{evidenceImages.map(({key, label, content}) => <figure key={key}><img loading="lazy" src={`data:image/png;base64,${content}`} alt={label}/><figcaption>{label}</figcaption></figure>)}</div>}
          {!evidenceImages.length && <p className="pe-muted">该结果没有首尾图像证据（捕获关闭或执行未到达捕获阶段）。</p>}
        </> : <p className="pe-muted">此案例尚无持久结果。取消或启动失败时仍保留尝试记录与错误。</p>}
        {!!evidence.attempts.length && <details><summary>全部尝试记录（{evidence.attempts.length}）</summary><ol>{evidence.attempts.map(attempt => <li key={attempt.ordinal}>第 {attempt.ordinal} 次 · {names[attempt.status]} · <code>{attempt.run_id}</code>{attempt.run_deleted && ' · 运行已删除'}{attempt.error && <p className="pe-error-text">{attempt.error}</p>}</li>)}</ol></details>}
      </div>}
    </div>}
    <a className="button secondary" href={workspaceHref('evaluation', 'comparisons', {plan: plan.id, source: 'protocol_cases'})}>前往结果比较</a>
  </section>
}

export function ProtocolExecutionWorkspace({planId, active, navigation, onNavigate, onSelectRun}: {planId: string; active: boolean; navigation?: URLSearchParams; onNavigate: (values: Record<string, string | undefined>) => void; onSelectRun?: (run: Run) => void}) {
  const [plan, setPlan] = useState<Plan | null>(null), [error, setError] = useState('')
  useEffect(() => {
    if (!active || !planId || plan?.id === planId) return
    const controller = new AbortController(); setError(''); setPlan(null)
    void api<{id: string; archived: boolean; plan: {protocol: {id: string}; classification: string}}>(`/protocol-plans/${encodeURIComponent(planId)}`, {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted) setPlan({id: value.id, archived: value.archived, protocolId: value.plan.protocol.id, classification: value.plan.classification})
    }).catch(reason => {if (!controller.signal.aborted) setError(message(reason))})
    return () => controller.abort()
  }, [active, planId])
  return <section className="section-panel evaluation-protocol-execution" aria-label="固定计划执行"><div className="section-heading"><div><h2>固定计划执行</h2><p>计划 {planId}</p></div><a className="text-button" href={workspaceHref('evaluation', 'protocols', {plan: planId})}>返回协议计划</a></div>{error ? <p className="registry-error" role="alert">指定计划读取失败：{error}</p> : plan?.id === planId ? <ProtocolExecutionPanel key={plan.id} plan={plan} active={active} navigation={navigation} onNavigate={onNavigate} onSelectRun={onSelectRun}/> : <p role="status">正在读取指定计划…</p>}</section>
}
