import {useEffect, useRef, useState} from 'react'
import {api} from './api'
import {DeletedEvaluationNotice, evaluationActive} from './DeleteEvaluationDialog'
import type {ModelOptionIdentity} from './external-models'
import type {CaptureMode, Run} from './api'
import RunMedia from './RunMedia'
import {workspaceHref} from './workspace-navigation'
import './protocol-execution.css'
import './task-workspace.css'

type Status = 'READY' | 'BLOCKED' | 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
export type ModelOption = ModelOptionIdentity & {id: string; name: string; algorithm: string; model_kind: string; status: string}
type Progress = {completed_cases: number; finished_cases: number; successes: number; denominator: number; coverage: number; success_rate: number | null}
export type Binding = {
  plan_id: string; model_id: string; model_name: string; capture: boolean; status: Status; reasons: string[]
  requested_cases: number; effective_case_denominator: number; runnable_cases: number; blocked_cases: number
  protocol: {id: string; sha256: string}; plan_sha256: string; case_set_sha256: string; classification: string
  execution_available: boolean; execution_mode: string; official_benchmark_score: false
  reference_seed?: number | null; capture_mode?: CaptureMode
  denominators?: {protocol_expected_cases: number; reference_selected_cases: number}
}
export type Execution = Binding & {deleted?: boolean; deleted_at?: string | null; id: string; created_at: string; started: boolean; can_resume: boolean; counts: Partial<Record<Status, number>>; progress: Progress; task_sessions?: {errors: {run_id: string; error: string | null}[]; cleanup_pending: string[]}}
type Episode = {outcome?: string; success?: boolean | number; steps?: number; termination?: unknown; images?: Record<string, {path: string; sha256?: string}>; error?: unknown
  init_state_index?: number; initial_state_file_sha256?: string; reference_state_sha256?: string
  restored_full_state?: {sha256?: string}; initial_full_state?: {sha256?: string}
  warmup_control_steps?: number; warmup_simulation_time_seconds?: number}
type CaseResult = {execution_status?: string; success?: boolean | number; summary?: Record<string, unknown>; episodes?: Episode[]; case_id?: string; plan_sha256?: string; provenance?: Record<string, unknown>; protocol_execution?: {renders?: Record<string, string>}; frozen_configuration?: {initial_states?: {path?: string; sha256?: string}; warmup_steps?: number}; [key: string]: unknown}
type Attempt = {ordinal: number; run_id: string; status: Status; error?: string | null; run_deleted?: boolean}
type Case = {
  case_id: string; configuration_id: string; task_id: string; episode_index: number
  eval_seed: number | null; policy_seed?: number; scenario: {kind?: string; init_state_index?: number | null; initial_state_file_sha256?: string}
  execution_seed_binding?: {policy_seed: number; rule: string} | null
  status: Status; blockers: {code: string; detail: string}[]; run_id: string | null; run_deleted: boolean
  attempts: Attempt[]; result: CaseResult | null; error?: string | null; run_artifacts_available?: boolean
}
type Page<T> = {items: T[]; total: number}
export type Options = {models: ModelOption[]; defaults: {capture: boolean}; supported_protocol_ids: string[]}
export type Plan = {deleted?: boolean; id: string; name?: string; archived: boolean; protocolId: string; classification: string}

const benchmarkProtocol = 'libero-benchmark-default.v1'
const referenceProtocols = [benchmarkProtocol, 'libero-full130-reference.v1']
const pageSize = 25
const names: Record<Status, string> = {READY: '可执行', BLOCKED: '条件待满足', queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行异常', cancelled: '已取消'}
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

export function Qualification({value}: {value: Binding}) {
  return <div className="pe-qualification">
    <div className="pe-heading"><strong>执行资格</strong><span className={`badge status-${statusClass(value.status)}`}>{names[value.status]}</span></div>
    <div className="pe-metrics">{[
      ['实际请求案例', value.requested_cases], ['固定有效分母', value.effective_case_denominator],
      ['可执行案例', value.runnable_cases], ['阻塞案例', value.blocked_cases],
    ].map(([label, value]) => <div key={label}><span>{label}</span><strong>{count(Number(value))}</strong></div>)}</div>
    {value.denominators && <p className="pe-muted">协议完整分母 {count(value.denominators.protocol_expected_cases)} · 所选配置参考分母 {count(value.denominators.reference_selected_cases)}</p>}
    {referenceProtocols.includes(value.protocol.id) && <p className="pe-muted">策略与环境种子：{value.reference_seed == null ? '使用计划中的显式种子' : value.reference_seed}；各案例初态仍由固定方案加载。{value.protocol.id === benchmarkProtocol && '每任务开始时设种一次，随后顺序执行回合并保留随机数流；默认种子为 10000。'}</p>}
    {!!value.reasons.length && <ul className="pe-reasons">{value.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
    {value.blocked_cases > 0 && <p className="pe-muted">缺项案例保留在冻结绑定和分母中。{value.execution_available ? '仅具备资格的案例进入队列。' : '当前没有可执行案例，可保存 BLOCKED 绑定供审查。'}</p>}
  </div>
}

export default function ProtocolExecutionPanel({refreshToken = 0, plan, onSelectRun, active = true, navigation, onNavigate, onDelete}: {refreshToken?: number; plan: Plan; onDelete?: () => void; onSelectRun?: (run: Run) => void; active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const executionId = navigation?.get('execution') || ''
  const area = ['cases', 'evidence'].includes(navigation?.get('area') || '') ? navigation!.get('area')! : 'run'
  const caseId = navigation?.get('case') || ''
  const benchmarkDefault = plan.protocolId === benchmarkProtocol
  const rawOffset = Number(navigation?.get('caseOffset') || 0)
  const offset = Number.isSafeInteger(rawOffset) && rawOffset >= 0 ? Math.floor(rawOffset / pageSize) * pageSize : 0
  const [options, setOptions] = useState<Options | null>(null), [optionsError, setOptionsError] = useState('')
  const [execution, setExecution] = useState<Execution | null>(null), [detailLoading, setDetailLoading] = useState(true), [detailError, setDetailError] = useState('')
  const [cases, setCases] = useState<Page<Case>>({items: [], total: 0}), [casesLoading, setCasesLoading] = useState(false), [casesError, setCasesError] = useState('')
  const [evidence, setEvidence] = useState<Case | null>(null), [evidenceError, setEvidenceError] = useState(''), [evidenceLoading, setEvidenceLoading] = useState(false), [evidenceRevision, setEvidenceRevision] = useState(0)
  const [mediaRun, setMediaRun] = useState<Run | null>(null), [mediaRunError, setMediaRunError] = useState('')
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [revision, setRevision] = useState(0)
  const actionController = useRef<AbortController | null>(null)
  const supported = !!options?.supported_protocol_ids.includes(plan.protocolId)
  const selected = execution?.id === executionId && execution.plan_id === plan.id ? execution : null

  useEffect(() => () => {actionController.current?.abort(); actionController.current = null; setBusy('')}, [active, plan.id, executionId, area, caseId, offset])
  useEffect(() => {
    if (!active) return
    const controller = new AbortController(); setOptionsError('')
    void api<Options>(`/protocol-executions/options?plan_id=${encodeURIComponent(plan.id)}`, {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) setOptions(value)})
      .catch(reason => {if (!controller.signal.aborted) setOptionsError(message(reason))})
    return () => controller.abort()
  }, [active, plan.id, revision, refreshToken])
  useEffect(() => {
    if (!active || !executionId) return
    const controller = new AbortController(); let timer = 0
    setDetailLoading(true); setDetailError(''); setExecution(old => old?.id === executionId ? old : null)
    const read = async () => {
      try {
        const value = await api<Execution>(`/protocol-executions/${encodeURIComponent(executionId)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        if (value.plan_id !== plan.id) {setExecution(null); setDetailError('指定执行不属于此固定计划，请核对链接中的方案与执行 ID。'); return}
        setExecution(value); setDetailError('')
        if (isActive(value.status)) timer = window.setTimeout(() => void read(), 5000)
      } catch (reason) {if (!controller.signal.aborted) setDetailError(message(reason))}
      finally {if (!controller.signal.aborted) setDetailLoading(false)}
    }
    void read(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, plan.id, executionId, revision, refreshToken])
  useEffect(() => {
    if (!active || !selected || area !== 'cases') return
    const controller = new AbortController(); let timer = 0
    setCasesLoading(true); setCasesError(''); setCases({items: [], total: 0})
    const read = async () => {
      try {
        const value = await api<Page<Case>>(`/protocol-executions/${encodeURIComponent(executionId)}/cases?offset=${offset}&limit=${pageSize}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        setCases(value); setCasesError('')
        if (isActive(selected.status)) timer = window.setTimeout(() => void read(), 5000)
      } catch (reason) {if (!controller.signal.aborted) setCasesError(message(reason))}
      finally {if (!controller.signal.aborted) setCasesLoading(false)}
    }
    void read(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, executionId, plan.id, selected?.id, selected?.status, area, offset, revision, refreshToken])
  useEffect(() => {
    setEvidence(null); setEvidenceError('')
    if (!active || !selected || area !== 'evidence' || !caseId) {setEvidenceLoading(false); return}
    const controller = new AbortController(); setEvidenceLoading(true)
    void api<Case>(`/protocol-executions/${encodeURIComponent(executionId)}/cases/${encodeURIComponent(caseId)}`, {signal: controller.signal})
      .then(value => {if (!controller.signal.aborted) setEvidence(value)})
      .catch(reason => {if (!controller.signal.aborted) setEvidenceError(message(reason))})
      .finally(() => {if (!controller.signal.aborted) setEvidenceLoading(false)})
    return () => controller.abort()
  }, [active, selected?.id, plan.id, executionId, caseId, area, evidenceRevision, refreshToken])
  useEffect(() => {
    setMediaRun(null); setMediaRunError('')
    if (!active || area !== 'evidence' || !evidence?.run_id || evidence.run_deleted) return
    const controller = new AbortController(); let timer = 0
    const read = async () => {
      try {
        const run = await api<Run>(`/runs/${encodeURIComponent(evidence.run_id!)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        if (run.id !== evidence.run_id) throw new Error('关联运行身份不匹配')
        setMediaRun(run); setMediaRunError('')
        if (isActive(run.status)) timer = window.setTimeout(() => void read(), 5000)
      } catch (reason) {if (!controller.signal.aborted) setMediaRunError(message(reason))}
    }
    void read()
    return () => {controller.abort(); window.clearTimeout(timer)}
  }, [active, area, evidence?.case_id, evidence?.run_id, evidence?.run_deleted, evidenceRevision, refreshToken])
  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (!active || actionController.current) return
    const controller = new AbortController(); actionController.current = controller; setBusy(label); setError(''); setNotice('')
    try {await work(controller.signal)} catch (reason) {if (!controller.signal.aborted) setError(message(reason))}
    finally {if (actionController.current === controller) {actionController.current = null; setBusy('')}}
  }
  const command = (action: 'execute' | 'resume' | 'cancel') => act({execute: '启动任务', resume: '恢复任务', cancel: '取消任务'}[action], async signal => {
    if (!selected || selected.deleted || action !== 'cancel' && (plan.deleted || plan.archived || !supported || optionsError || detailError)) return
    const value = await api<Execution>(`/protocol-executions/${encodeURIComponent(executionId)}/${action}`, {method: 'POST', signal})
    if (signal.aborted) return
    setExecution(value); setRevision(old => old + 1)
    setNotice(action === 'cancel' ? benchmarkDefault ? '已请求取消；清理结束后可从任务起点校验已完成前缀，接续未完成回合。' : '已请求取消；清理结束后可恢复取消或异常案例。' : '已提交本地队列，可在此查看案例进度。')
  })
  const download = (item: Case) => act('下载案例结果', async signal => {
    if (!item.result) return
    let blob: Blob | null = null
    if (item.run_id && !item.run_deleted) {
      try {const response = await fetch(`/api/runs/${encodeURIComponent(item.run_id)}/artifacts/result.json`, {signal}); if (response.ok) blob = await response.blob()} catch (reason) {if (signal.aborted) throw reason}
    }
    if (signal.aborted) return
    if (!blob) blob = new Blob([JSON.stringify(item.result, null, 2)], {type: 'application/json'})
    const url = URL.createObjectURL(blob), link = document.createElement('a')
    link.href = url; link.download = `${item.case_id}-result.json`; link.click(); URL.revokeObjectURL(url)
  })
  const openRun = (item: Case) => act('读取关联运行', async signal => {
    if (!item.run_id || item.run_deleted || !onSelectRun) return
    const run = await api<Run>(`/runs/${encodeURIComponent(item.run_id)}`, {signal})
    if (!signal.aborted) onSelectRun(run)
  })
  const progress = selected?.progress
  const attempted = Object.values(selected?.counts || {}).reduce((total, value) => total + value, 0)
  const evidenceEpisode = evidence?.result?.episodes?.[0]
  const evidenceChanged = evidence && (mediaRun?.id === evidence.run_id && mediaRun.status !== evidence.status || cases.items.some(item => item.case_id === evidence.case_id && (item.run_id !== evidence.run_id || item.status !== evidence.status || item.run_deleted !== evidence.run_deleted)))
  const evidenceMediaDeleted = evidence?.run_deleted || cases.items.some(item => item.case_id === evidence?.case_id && item.run_deleted)
  const evidenceImages = imageRoles.flatMap(([key, label]) => {const content = evidence?.result?.protocol_execution?.renders?.[key]; return typeof content === 'string' && content ? [{key, label, content}] : []})
  const sourceState = evidence?.result?.frozen_configuration?.initial_states
  const referenceStateMatches = !!evidenceEpisode?.reference_state_sha256 && evidenceEpisode?.restored_full_state?.sha256 === evidenceEpisode.reference_state_sha256
    && evidenceEpisode.init_state_index === evidence?.scenario.init_state_index
    && !!evidence?.scenario.initial_state_file_sha256 && evidenceEpisode.initial_state_file_sha256 === evidence.scenario.initial_state_file_sha256
  const captureLabel = selected?.capture_mode === 'video' ? '视频录制与预览' : selected?.capture_mode === 'preview' ? '仅预览与首尾图像' : selected?.capture ? '历史记录：仅首尾图像' : '未开启'

  return <section className="protocol-execution tw-card" aria-label="固定协议真实执行">
    {detailLoading && !selected && <p role="status">正在读取执行详情…</p>}
    {detailError && <p className="tw-error" role="alert">{detailError}</p>}
    {selected && <div aria-label="冻结执行详情">
      <div className="pe-heading"><div><span className="tw-note">已保存任务 · {selected.id.slice(0, 15)}</span><h2>{plan.name || 'Libero 固定方案任务'}</h2><p>{selected.model_name} · {selected.model_id.slice(0, 12)} · {new Date(selected.created_at).toLocaleString('zh-CN')}</p></div><span className={`badge status-${statusClass(selected.status)}`}>{names[selected.status]}</span></div>
      {selected.deleted ? <DeletedEvaluationNotice deletedAt={selected.deleted_at}/> : onDelete && <div className="tw-actions"><button className="button danger-outline" disabled={!!busy || evaluationActive(selected)} onClick={onDelete}>删除任务</button></div>}
      {!!selected.task_sessions?.errors.length && <div className="tw-error" role="alert">任务会话未正常结束，已完成回合保留且不重复计分。{selected.task_sessions.errors.map(item => <p key={item.run_id}>{item.error || '任务会话已取消，可恢复未完成部分。'}</p>)}</div>}
      {!!selected.task_sessions?.cleanup_pending.length && <p className="tw-note">任务会话正在执行或清理，结束前不能恢复或认定完整成绩。</p>}
      <nav className="tw-tabs" aria-label="任务详情区域">{([['run','运行与进度'],['cases','案例与结果'],['evidence','身份与证据']] as const).map(([key,label]) => <button key={key} aria-pressed={area === key} onClick={() => onNavigate?.({execution: executionId, plan: plan.id, area: key})}>{label}</button>)}</nav>
      {notice && <p className="tw-note" role="status">{notice}</p>}
      {error && <p className="tw-error" role="alert">{error}</p>}
      {busy && <p role="status">{busy}…</p>}
      {area === 'run' && <>
        {optionsError && <p className="tw-error" role="alert">执行能力读取失败：{optionsError}</p>}
        {plan.archived && <p className="tw-warning">原方案已归档，不能启动或恢复；可继续查看结果或取消正在执行的任务。</p>}
        {options && !supported && <p className="tw-warning">此历史协议当前未开放执行，记录与结果仍保留。</p>}
        {!selected.deleted && !plan.deleted && <div className="tw-actions">
          <button className="button primary" disabled={!!busy || detailLoading || !!detailError || !!optionsError || plan.archived || selected.started || !selected.execution_available || !supported} onClick={() => void command('execute')}>启动任务</button>
          <button className="button secondary" disabled={!!busy || detailLoading || !!detailError || !!optionsError || plan.archived || !selected.can_resume || !supported} onClick={() => void command('resume')}>{benchmarkDefault ? '校验并接续未完成任务' : '恢复取消／异常案例'}</button>
          <button className="button secondary" disabled={!!busy || !isActive(selected.status)} onClick={() => void command('cancel')}>取消任务</button>
          <button className="button secondary" disabled={!!busy} onClick={() => setRevision(value => value + 1)}>刷新状态</button>
        </div>}
        {progress && <><div className="tw-metrics">{[['固定有效分母',progress.denominator],['已正常完成',progress.completed_cases],['任务成功',progress.successes],['正常任务失败',Math.max(0,progress.completed_cases-progress.successes)]].map(([label,value]) => <div key={label}><span>{label}</span><strong>{count(Number(value))}</strong></div>)}</div><p>执行异常 {selected.counts.failed || 0} · 已取消 {selected.counts.cancelled || 0} · 尚未发起（含阻塞） {Math.max(0,selected.requested_cases-attempted)} · 排队 {selected.counts.queued || 0} · 运行 {selected.counts.running || 0}</p><p>有效结果覆盖率 {percent(progress.coverage)} · 自定义案例成功率 {progress.success_rate == null ? '结果未齐，暂不计算' : percent(progress.success_rate)}</p></>}
        {!!selected.reasons.length && <details><summary>固定资格与限制说明</summary><Qualification value={selected}/></details>}
        <p className="tw-note">{benchmarkDefault ? '每任务共用环境并顺序执行回合。恢复时从任务起点校验已完成前缀，接续未完成回合；校验不一致会停止接续。已完成结果与尝试历史保留，前缀校验不重复计分。' : '恢复仅追加取消或执行异常案例的尝试，正常结束的任务失败仍保留在分母中。'}启动和恢复会重新核对方案、模型、环境与实现身份。</p>
        {benchmarkDefault && <p className="tw-note">当前结果不标记为官方成绩；完整目录覆盖和正常任务失败均按固定分母记录。</p>}
        <a className="text-button" href={workspaceHref('evaluation','comparisons',{plan:plan.id,source:'protocol_cases',executions:selected.id})}>加入对比</a>
      </>}
      {area === 'cases' && <>
        {casesError && <p className="tw-error" role="alert">案例读取失败：{casesError}<button className="text-button" onClick={() => setRevision(value => value + 1)}>重新读取</button></p>}
        {casesLoading && <p role="status">正在读取案例…</p>}
      <div className="pe-case-list" aria-label="执行案例结果"><h4>全部冻结案例与持久结果</h4><div className="pe-table-scroll"><table><thead><tr><th>配置／案例</th><th>预存储初态</th><th>执行／任务结果</th><th>尝试与证据</th></tr></thead><tbody>{cases.items.map(item => <tr key={item.case_id}>
        <td>{item.configuration_id}<small>回合 {item.episode_index + 1}</small><code>{item.case_id}</code></td>
        <td><strong>初态 #{show(item.scenario.init_state_index)}</strong><small>索引从 0 开始 · 由方案固定</small><details><summary>来源与随机性</summary><p>初态文件 SHA-256：<code>{show(item.scenario.initial_state_file_sha256)}</code></p><p>计划评测种子：{show(item.eval_seed)}<br/>计划策略种子：{show(item.policy_seed)}<br/>实际策略与环境种子：{show(item.execution_seed_binding?.policy_seed)}</p><p>种子不选择或替代预存储初态。</p></details></td>
        <td><strong>{caseOutcome(item)}</strong>{item.result?.episodes?.[0] && <small>控制步数：{show(item.result.episodes[0].steps)}<br/>终止：{show(item.result.episodes[0].termination)}</small>}{item.error && <p className="pe-error-text">{item.error}</p>}{!!item.blockers.length && <details><summary>阻塞原因（{item.blockers.length}）</summary>{item.blockers.map((blocker, index) => <p key={index}>{blocker.detail}</p>)}</details>}</td>
        <td>{item.attempts.length} 次尝试{item.run_deleted && <small>运行已删除，结果仍保留</small>}<div className="pe-case-actions"><button className="text-button" disabled={!!busy} onClick={() => onNavigate?.({execution: executionId, plan: plan.id, area: 'evidence', case: item.case_id})}>查看案例证据</button>{item.run_id && !item.run_deleted && onSelectRun && <button className="text-button" disabled={!!busy} onClick={() => void openRun(item)}>打开关联运行</button>}</div></td>
      </tr>)}</tbody></table></div>
        {!cases.items.length && !casesLoading && <p className="pe-muted">{casesError ? '案例暂时无法读取，请刷新重试。' : '本页暂无案例。'}</p>}
        <div className="protocol-actions"><button className="button secondary" disabled={offset === 0 || !!busy || casesLoading} onClick={() => {onNavigate?.({caseOffset: String(Math.max(0, offset - pageSize)), case: undefined})}}>上一页执行案例</button><span>{cases.total ? offset + 1 : 0}–{Math.min(offset + pageSize, cases.total)} / {count(cases.total)}</span><button className="button secondary" disabled={offset + pageSize >= cases.total || !!busy || casesLoading} onClick={() => {onNavigate?.({caseOffset: String(offset + pageSize), case: undefined})}}>下一页执行案例</button></div>
      </div>
      </>}
      {area === 'evidence' && <>
        <details><summary>任务固定身份与资格</summary><dl className="tw-facts"><div><dt>任务 ID</dt><dd><code>{selected.id}</code></dd></div><div><dt>模型版本</dt><dd><code>{selected.model_id}</code></dd></div><div><dt>固定方案</dt><dd><a href={workspaceHref('evaluation','protocols',{plan:plan.id})}>{plan.name || plan.id}</a></dd></div><div><dt>画面保存</dt><dd>{captureLabel}</dd></div></dl><p>协议：<code>{selected.protocol.id}</code></p><p>协议摘要：<code>{selected.protocol.sha256}</code></p><p>方案摘要：<code>{selected.plan_sha256}</code></p><p>案例集合摘要：<code>{selected.case_set_sha256}</code></p><Qualification value={selected}/></details>
        <details><summary>协议执行说明</summary><p>LIBERO 参考协议使用 5 步零动作等待，实验适配协议使用 10 步张开夹爪等待；等待不计入评分步数。平台串行执行结果不代表官方排行榜成绩。</p></details>
        {!caseId && <p className="tw-note">在“案例与结果”中选择案例，可查看运行视频、初态恢复证据和全部尝试。</p>}
        {evidenceError && <p className="tw-error" role="alert">案例证据读取失败：{evidenceError}<button className="text-button" onClick={() => setEvidenceRevision(value => value + 1)}>重新读取</button></p>}
        {evidenceLoading && <p role="status">正在读取案例证据…</p>}
      {evidence && <div className="pe-evidence" aria-label="案例完整证据"><div className="pe-heading"><h4>案例回放与证据</h4><button className="text-button" disabled={!!busy} onClick={() => onNavigate?.({case: undefined})}>收起证据</button></div><p><code>{evidence.case_id}</code></p>
        {evidenceChanged && <p className="pe-warning">此案例状态已变化，以下保留上次读取的证据快照；请刷新证据查看最新尝试。</p>}
        <p><strong>{caseOutcome(evidence)}</strong> · {evidence.attempts.length} 次尝试</p>
        {evidenceMediaDeleted && <p className="pe-warning">关联运行已删除，媒体文件不可用。持久案例结果和尝试账本仍可读取、下载。</p>}
        <div className="protocol-actions"><button className="button secondary" disabled={!!busy} onClick={() => setEvidenceRevision(value => value + 1)}>刷新案例证据</button><button className="button secondary" disabled={!!busy || !evidence.result} onClick={() => void download(evidence)}>下载案例结果 JSON</button></div>
        {!evidenceMediaDeleted && <section className="pe-case-media" aria-label="案例运行画面">
          {mediaRunError ? <p className="tw-error" role="alert">运行画面读取失败：{mediaRunError}<button className="text-button" onClick={() => setEvidenceRevision(value => value + 1)}>重新读取画面</button></p>
            : mediaRun?.id === evidence.run_id ? mediaRun.capture_mode === 'preview' && evidence.result && !evidence.result.capture_mode
              ? <p className="pe-muted">此历史记录仅保存首尾图像，未录制视频。可在下方展开已保存图像。</p>
              : mediaRun.capture_mode && mediaRun.capture_mode !== 'none' ? <RunMedia key={mediaRun.id} run={mediaRun}/>
              : <p className="pe-muted">此运行未录制视频。{evidenceImages.length ? '已保存的首尾图像可在下方展开。' : '没有可回放的录像。'}历史记录不会补生成视频。</p>
            : <p className="pe-muted" role="status">{evidence.run_id ? '正在读取运行画面…' : '案例尚未启动，暂无运行视频。'}</p>}
        </section>}
        <details className="pe-initial-state" aria-label="案例初态恢复证据"><summary><strong>预存储初态 #{show(evidence.scenario.init_state_index)}</strong> · {referenceStateMatches ? '已恢复，完整状态回读摘要与预存储初态一致。' : evidenceEpisode?.reference_state_sha256 ? '已记录初态向量摘要；此结果没有匹配的完整状态回读证据。' : '方案已固定初态，尚无实际恢复证据。'}</summary>
          <dl className="tw-facts"><div><dt>初始化等待</dt><dd>{evidenceEpisode?.warmup_control_steps == null ? '尚无执行证据' : `${evidenceEpisode.warmup_control_steps} 步 / ${show(evidenceEpisode.warmup_simulation_time_seconds)} 秒`}</dd></div><div><dt>实际策略与环境种子</dt><dd>{show(evidence.execution_seed_binding?.policy_seed)}<small>用于随机性控制，不选择初态</small></dd></div></dl>
          <details><summary>初态来源与执行摘要</summary><p>预存储文件：<code>{sourceState?.path || '当前结果未提供来源路径'}</code></p><p>方案文件 SHA-256：<code>{show(evidence.scenario.initial_state_file_sha256)}</code></p><p>执行文件 SHA-256：<code>{show(evidenceEpisode?.initial_state_file_sha256)}</code></p><p>初态向量 SHA-256：<code>{show(evidenceEpisode?.reference_state_sha256)}</code></p><p>恢复后完整状态：<code>{show(evidenceEpisode?.restored_full_state?.sha256)}</code></p><p>等待后完整状态：<code>{show(evidenceEpisode?.initial_full_state?.sha256)}</code></p></details>
        </details>
        {evidence.result ? <><p>执行状态：<code>{evidence.result.execution_status}</code> · 控制步数：{show(evidenceEpisode?.steps)} · 终止原因：{show(evidenceEpisode?.termination)}</p>
          <p>结果绑定计划：<code>{evidence.result.plan_sha256}</code></p>
          {evidenceEpisode?.error != null && <p className="pe-error-text">{show(evidenceEpisode.error)}</p>}
          <details><summary>结果摘要与溯源</summary><pre>{JSON.stringify({summary: evidence.result.summary, provenance: evidence.result.provenance}, null, 2)}</pre></details>
          {!evidenceMediaDeleted && !!evidenceImages.length && <details><summary>首尾相机图像（{evidenceImages.length} 张）</summary><div className="pe-images">{evidenceImages.map(({key, label, content}) => <figure key={key}><img loading="lazy" src={`data:image/png;base64,${content}`} alt={label}/><figcaption>{label}</figcaption></figure>)}</div></details>}
          {!evidenceImages.length && <p className="pe-muted">该结果没有首尾图像证据（捕获关闭或执行未到达捕获阶段）。</p>}
        </> : <p className="pe-muted">此案例尚无持久结果。取消或启动失败时仍保留尝试记录与错误。</p>}
        {!!evidence.attempts.length && <details><summary>全部尝试记录（{evidence.attempts.length}）</summary><ol>{evidence.attempts.map(attempt => <li key={attempt.ordinal}>第 {attempt.ordinal} 次 · {names[attempt.status]} · <code>{attempt.run_id}</code>{attempt.run_deleted && ' · 运行已删除'}{attempt.error && <p className="pe-error-text">{attempt.error}</p>}</li>)}</ol></details>}
      </div>}
      </>}
    </div>}
  </section>
}

export function ProtocolExecutionWorkspace({refreshToken = 0, planId, active, navigation, onNavigate, onSelectRun, onDelete}: {refreshToken?: number; planId: string; onDelete?: () => void; active: boolean; navigation?: URLSearchParams; onNavigate: (values: Record<string, string | undefined>) => void; onSelectRun?: (run: Run) => void}) {
  const [plan, setPlan] = useState<Plan | null>(null), [error, setError] = useState(''), [revision, setRevision] = useState(0)
  useEffect(() => {
    if (!active || !planId) return
    const controller = new AbortController(); setError(''); setPlan(old => old?.id === planId ? old : null)
    void api<{id: string; name?: string; archived: boolean; deleted?: boolean; plan: {protocol: {id: string}; classification: string}}>(`/protocol-plans/${encodeURIComponent(planId)}`, {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted) setPlan({id: value.id, name: value.name, archived: value.archived, deleted: value.deleted, protocolId: value.plan.protocol.id, classification: value.plan.classification})
    }).catch(reason => {if (!controller.signal.aborted) setError(message(reason))})
    return () => controller.abort()
  }, [active, planId, revision, refreshToken])
  return <>{error ? <p className="tw-error" role="alert">指定计划读取失败：{error}<button className="text-button" onClick={() => setRevision(value => value + 1)}>重新读取方案</button></p> : plan?.id === planId ? <ProtocolExecutionPanel refreshToken={refreshToken} onDelete={onDelete} key={`${plan.id}:${navigation?.get('execution') || ''}`} plan={plan} active={active} navigation={navigation} onNavigate={onNavigate} onSelectRun={onSelectRun}/> : <p role="status">正在读取指定方案…</p>}</>
}
