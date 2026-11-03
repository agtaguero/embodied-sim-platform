import {useEffect, useRef, useState} from 'react'
import {Archive, ArrowRight, Copy, Download, Layers3, LoaderCircle, Plus, RefreshCw, X} from 'lucide-react'
import {api} from './api'
import {modelOptionLabel} from './external-models'
import type {ModelOptionIdentity} from './external-models'
import type {Run} from './api'
import './composed-evaluations.css'
import NativeCompositionChild from './NativeCompositionChild'
import RobocasaCompositionChild from './RobocasaCompositionChild'

type Page<T> = {items: T[]; total: number}
type ModelVersion = ModelOptionIdentity & {id: string; name: string; algorithm: string; status: string; model_kind?: string; manifest_sha256?: string | null; identity_sha256?: string | null}
type Protocol = {id: string; benchmark_id?: string; version?: string; sha256?: string}
type Denominators = {protocol_expected_cases?: number; reference_selected_cases?: number; requested_cases?: number; effective_case_denominator?: number; requested_base_tasks?: number; selected_configurations?: number}
type SourcePlan = {id: string; name: string; archived: boolean; plan: Denominators & {protocol: Protocol; classification: string; sha256?: string; case_set_sha256?: string}}
type Selection = {plan_id: string; model_id: string; capture: boolean; reference_seed?: number | null; source_kind?: 'robotwin_native' | 'robocasa_native_stream'; native_budget?: Partial<Record<'candidate_budget' | 'wall_seconds' | 'candidate_wall_seconds' | 'case_budget' | 'action_budget', number>>}
type Source = {benchmark_id?: string; plan_id: string; name: string; plan_sha256?: string; case_set_sha256?: string; protocol: Protocol; denominators: Denominators; classification: string}
type Progress = {completed_cases: number; finished_cases: number; successes: number; denominator: number; coverage: number; success_rate: number | null}
type Execution = {id: string; status: string; requested_cases: number; effective_case_denominator: number; runnable_cases: number; blocked_cases: number; reasons: string[]; progress: Progress; counts: Record<string, number>; can_resume: boolean; started: boolean; model_name?: string; model_id?: string; plan_id?: string}
type Member = {member_id: string; selection: Selection; source: Source; model: ModelVersion | null; status: string; reasons: string[]; runnable_cases?: number; blocked_cases?: number; qualification?: {runnable_cases: number; blocked_cases: number; reasons?: string[]}; execution_id?: string | null; execution?: Execution | null; error?: string | null}
type Definition = {id?: string; name: string; status: string; archived?: boolean; created_at?: string; members: Member[]; aggregate_score: null; official_score_available: false}
type ComposedRun = Definition & {id: string; plan_id: string; creation_complete?: boolean; started?: boolean; can_resume?: boolean; allow_partial?: boolean; operation?: {kind: string; complete: boolean; allow_partial?: boolean} | null; error?: string | null}
type Options = {models: ModelVersion[]; source_plans: Page<SourcePlan>; defaults: {capture: boolean}}
type Draft = Selection & {key: string; source: Source; model: ModelVersion; seedText: string}
type ExecutionCase = {case_id: string; configuration_id: string; task_id: string; episode_index: number; eval_seed?: number | null; policy_seed?: number; scenario: {init_state_index?: number | null}; execution_seed_binding?: {policy_seed: number} | null; status: string; blockers: {code: string; detail: string}[]; run_id: string | null; run_deleted: boolean; attempts: unknown[]; result?: {execution_status?: string; success?: boolean; protocol_execution?: {renders?: Record<string, string>}; episodes?: {steps?: number; termination?: unknown}[]; [key: string]: unknown} | null; error?: string | null}
const pageSize = 10
const casePageSize = 25
const referenceProtocol = 'libero-full130-reference.v1'
const labels: Record<string, string> = {READY: '可执行', BLOCKED: '条件未满足', queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行异常', cancelled: '已取消', dispatching: '分发待恢复', cancelling: '取消待完成', skipped: '未执行', pending: '尚未执行', VALIDATING: '验证中', REJECTED: '验证未通过', UNVERIFIED: '待 I/O 检查'}
const active = (status?: string) => status === 'running' || status === 'queued' || status === 'dispatching' || status === 'cancelling'
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试'
const count = (value?: number | null) => value == null ? '—' : value.toLocaleString('zh-CN')
const percent = (value?: number | null) => value == null ? '结果未齐，暂不计算' : `${(value * 100).toLocaleString('zh-CN', {maximumFractionDigits: 2})}%`
const valueText = (value: unknown) => value == null ? '—' : typeof value === 'object' ? JSON.stringify(value) : String(value)
const short = (value?: string | null) => value ? value.slice(0, 16) : '未提供'
const encode = encodeURIComponent
const sourceOf = (plan: SourcePlan): Source => ({plan_id: plan.id, name: plan.name, plan_sha256: plan.plan.sha256, case_set_sha256: plan.plan.case_set_sha256, protocol: plan.plan.protocol, denominators: plan.plan, classification: plan.plan.classification})
const seedFor = (_source: Source) => ''
const sourceLabel = (kind?: string) => kind === 'robocasa_native_stream' ? 'RoboCasa 原生厨房顺序流' : kind === 'robotwin_native' ? 'RoboTwin 原生双臂槽位' : '冻结协议案例'
const robocasaProtocols = ['robocasa-target50-pretrain.v2', 'robocasa-target50-target.v2']
const memberRunnable = (member: Member) => member.error ? 0 : member.execution?.runnable_cases ?? member.runnable_cases ?? member.qualification?.runnable_cases ?? (member.status === 'READY' ? member.source.denominators.requested_cases || 0 : 0)
const memberBlocked = (member: Member) => member.error ? member.source.denominators.effective_case_denominator || member.source.denominators.requested_cases || 0 : member.execution?.blocked_cases ?? member.blocked_cases ?? member.qualification?.blocked_cases ?? (member.status === 'BLOCKED' ? member.source.denominators.requested_cases || 0 : 0)

function Status({status}: {status: string}) {
  return <span className={`badge status-${status === 'READY' ? 'succeeded' : status === 'BLOCKED' || status === 'REJECTED' ? 'failed' : status === 'pending' || status === 'skipped' ? 'cancelled' : status}`}>{labels[status] || status}</span>
}
function Pager({offset, total, size = pageSize, loading, label, onChange}: {offset: number; total: number; size?: number; loading: boolean; label: string; onChange: (value: number) => void}) {
  return <div className="ce-pagination"><button className="text-button" disabled={loading || offset === 0} onClick={() => onChange(Math.max(0, offset - size))}>上一页{label}</button><span>{total ? offset + 1 : 0}–{Math.min(offset + size, total)} / {count(total)}</span><button className="text-button" disabled={loading || offset + size >= total} onClick={() => onChange(offset + size)}>下一页{label}</button></div>
}
function DenominatorFacts({source}: {source: Source}) {
  return <><p className="ce-protocol"><strong>{source.benchmark_id || source.protocol.benchmark_id || source.protocol.id.split('-')[0]}</strong> · {source.protocol.id}<small>协议版本 {source.protocol.version || source.protocol.id.split('.').at(-1)} · {source.classification}</small></p><dl className="ce-facts">{[
    ['协议完整分母', source.denominators.protocol_expected_cases], ['所选配置参考分母', source.denominators.reference_selected_cases],
    ['实际请求案例', source.denominators.requested_cases], ['固定有效分母', source.denominators.effective_case_denominator],
  ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{count(value as number | undefined)}</dd></div>)}</dl></>
}
function MemberCards({members, onOpenExecution, selectedExecution}: {members: Member[]; onOpenExecution?: (id: string) => void; selectedExecution?: string}) {
  return <div className="ce-members">{members.map((member, index) => {
    const execution = member.execution, reasons = [...new Set([...(member.reasons || []), ...(execution?.reasons || []), ...(member.qualification?.reasons || []), ...(member.error ? [member.error] : [])])]
    return <article className={`ce-member ${memberBlocked(member) ? 'ce-member-blocked' : ''}`} key={member.member_id || `${member.selection.plan_id}:${member.selection.model_id}:${index}`}>
      <div className="ce-heading"><h4>{index + 1}. {member.source.name}</h4><Status status={execution?.status || member.status}/></div>
      <p><strong>{member.model ? modelOptionLabel(member.model) : member.selection.model_id}</strong><small>模型版本：{member.selection.model_id}</small><small>清单摘要：{short(member.model?.manifest_sha256)} · {member.model?.algorithm || '版本不可用'}</small></p>
      <DenominatorFacts source={member.source}/>
      <p className="ce-muted">执行来源：{sourceLabel(member.selection.source_kind) + (member.selection.source_kind ? ' · 参考管线 NOT_VERIFIED' : '')}<br/>首尾图像{member.selection.capture ? '开启' : '关闭'} · 参考种子：{member.selection.reference_seed == null ? '沿用计划／不适用' : member.selection.reference_seed}</p>
      <p>可执行 {count(memberRunnable(member))} · 阻塞 {count(memberBlocked(member))}</p>
      {!!reasons.length && <details open={!execution && member.status === 'BLOCKED'}><summary>待满足条件（{reasons.length}）</summary><ul>{reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul></details>}
      {execution?.progress && <div className="ce-member-result"><strong>此成员独立成绩</strong><p>{member.selection.source_kind === 'robotwin_native' ? '已计分槽位' : '正常完成'} {count(execution.progress.completed_cases)} / {count(execution.progress.denominator)} · 成功 {count(execution.progress.successes)}<br/>未形成有效结果 {count(Math.max(0, execution.progress.denominator - execution.progress.completed_cases))} · 异常 {count(execution.counts.failed || 0)} · 取消 {count(execution.counts.cancelled || 0)}</p><p>有效结果覆盖率 <strong>{percent(execution.progress.coverage)}</strong><br/>案例成功率 <strong>{percent(execution.progress.success_rate)}</strong></p></div>}
      {onOpenExecution && !member.execution_id && <p className="ce-warning">此成员尚未生成子执行，原案例与全部分母仍保留。</p>}
      {member.execution_id && onOpenExecution && <button className="button secondary" aria-pressed={selectedExecution === member.execution_id} onClick={() => onOpenExecution(member.execution_id!)}>查看子执行与案例<ArrowRight size={14}/></button>}
      <details><summary>冻结身份</summary><p>来源计划：<code>{member.source.plan_id}</code><br/>计划摘要：<code>{member.source.plan_sha256}</code><br/>案例集合摘要：<code>{member.source.case_set_sha256}</code><br/>协议摘要：<code>{member.source.protocol.sha256}</code><br/>模型清单摘要：<code>{member.model?.manifest_sha256}</code><br/>模型身份摘要：<code>{member.model?.identity_sha256}</code>{member.execution_id && <><br/>子执行：<code>{member.execution_id}</code></>}</p></details>
    </article>
  })}</div>
}

export default function ComposedEvaluationsPanel({onSelectRun, active: enabled = true, navigation, onNavigate}: {onSelectRun?: (run: Run) => void; active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const [options, setOptions] = useState<Options | null>(null), [optionsOffset, setOptionsOffset] = useState(0)
  const [optionsLoading, setOptionsLoading] = useState(true), [optionsError, setOptionsError] = useState('')
  const [selectedPlans, setSelectedPlans] = useState<SourcePlan[]>([]), [selectedModels, setSelectedModels] = useState<ModelVersion[]>([])
  const [draft, setDraft] = useState<Draft[]>([]), [name, setName] = useState('我的组合评测'), [draftSourceId, setDraftSourceId] = useState('')
  const [preview, setPreview] = useState<Definition | null>(null)
  const [plans, setPlans] = useState<Page<Definition>>({items: [], total: 0}), [planOffset, setPlanOffset] = useState(0)
  const [plansLoading, setPlansLoading] = useState(true), [plansError, setPlansError] = useState('')
  const [planId, setPlanId] = useState(''), [definition, setDefinition] = useState<Definition | null>(null), [definitionLoading, setDefinitionLoading] = useState(false), [definitionError, setDefinitionError] = useState('')
  const [runs, setRuns] = useState<Page<ComposedRun>>({items: [], total: 0}), [runOffset, setRunOffset] = useState(0)
  const [runsLoading, setRunsLoading] = useState(false), [runsError, setRunsError] = useState('')
  const [runId, setRunId] = useState(''), [run, setRun] = useState<ComposedRun | null>(null), [runLoading, setRunLoading] = useState(false), [runError, setRunError] = useState('')
  const [executionId, setExecutionId] = useState(''), [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [revision, setRevision] = useState(0)
  const actionController = useRef<AbortController | null>(null), requestKey = useRef({body: '', key: ''})
  const [workspaceMode, setWorkspaceMode] = useState<'create' | 'history'>(navigation?.get('plan') ? 'history' : 'create')
  const locationKey = navigation?.toString()
  useEffect(() => {
    if (!enabled || !navigation) return
    setPlanId(navigation.get('plan') || '')
    setRunId(navigation.get('run') || '')
    setExecutionId(navigation.get('execution') || '')
    if (navigation.get('plan') || navigation.get('run')) setWorkspaceMode('history')
  }, [enabled, locationKey])
  const builderRef = useRef<HTMLFieldSetElement>(null), executionRef = useRef<HTMLDivElement>(null)
  useEffect(() => () => actionController.current?.abort(), [])
  useEffect(() => {setPreview(null)}, [draft, name])
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController(); setOptionsLoading(true); setOptionsError('')
    void api<Options>(`/composed-evaluations/options?offset=${optionsOffset}&limit=${pageSize}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setOptions(value)}).catch(error => {if (!controller.signal.aborted) setOptionsError(message(error))}).finally(() => {if (!controller.signal.aborted) setOptionsLoading(false)})
    return () => controller.abort()
  }, [enabled, optionsOffset, revision])
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController(); setPlansLoading(true); setPlansError('')
    void api<Page<Definition>>(`/composed-evaluations/plans?offset=${planOffset}&limit=${pageSize}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setPlans(value)}).catch(error => {if (!controller.signal.aborted) setPlansError(message(error))}).finally(() => {if (!controller.signal.aborted) setPlansLoading(false)})
    return () => controller.abort()
  }, [enabled, planOffset, revision])
  useEffect(() => {
    if (!enabled) return
    setDefinition(null); setDefinitionError(''); if (!planId) return
    const controller = new AbortController(); setDefinitionLoading(true)
    void api<Definition>(`/composed-evaluations/plans/${encode(planId)}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setDefinition(value)}).catch(error => {if (!controller.signal.aborted) setDefinitionError(message(error))}).finally(() => {if (!controller.signal.aborted) setDefinitionLoading(false)})
    return () => controller.abort()
  }, [enabled, planId, revision])
  useEffect(() => {
    if (!enabled) return
    setRuns({items: [], total: 0}); setRunsError(''); if (!planId) return
    const controller = new AbortController(); setRunsLoading(true)
    void api<Page<ComposedRun>>(`/composed-evaluations/runs?plan_id=${encode(planId)}&offset=${runOffset}&limit=${pageSize}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setRuns(value)}).catch(error => {if (!controller.signal.aborted) setRunsError(message(error))}).finally(() => {if (!controller.signal.aborted) setRunsLoading(false)})
    return () => controller.abort()
  }, [enabled, planId, runOffset, revision])
  useEffect(() => {
    if (!enabled) return
    setRun(null); setRunError(''); if (!runId) return
    const controller = new AbortController(); let timer = 0; setRunLoading(true)
    const poll = async () => {
      try {
        const value = await api<ComposedRun>(`/composed-evaluations/runs/${encode(runId)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        if (planId && value.plan_id !== planId) throw new Error('指定运行不属于此组合定义，请核对链接中的组合与运行 ID。')
        if (!planId) {setPlanId(value.plan_id); onNavigate?.({plan: value.plan_id, run: value.id})}
        setRun(value); setRunError(''); setRuns(old => ({...old, items: old.items.map(item => item.id === value.id ? value : item)}))
        if (active(value.status)) timer = window.setTimeout(() => void poll(), 5000)
      } catch (error) {if (!controller.signal.aborted) setRunError(message(error))}
      finally {if (!controller.signal.aborted) setRunLoading(false)}
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [enabled, planId, runId, revision])
  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (actionController.current) return
    const controller = new AbortController(); actionController.current = controller; setBusy(label); setError(''); setNotice('')
    try {await work(controller.signal)} catch (error) {if (!controller.signal.aborted) setError(message(error))}
    finally {if (!controller.signal.aborted) setBusy(''); if (actionController.current === controller) actionController.current = null}
  }
  const choosePlan = (id: string) => {setWorkspaceMode('history'); onNavigate?.({plan: id, run: undefined, execution: undefined}); setPlanId(id); setRunId(''); setRun(null); setRunOffset(0); setExecutionId(''); setNotice('')}
  const chooseRun = (id: string) => {onNavigate?.({run: id, execution: undefined}); setRunId(id); setExecutionId(''); setNotice('')}
  const payload = () => {
    if (draft.length < 2 || draft.length > 32) throw new Error('每个组合需要 2 至 32 个成员。')
    return {name: name.trim(), members: draft.map(item => {
      if (item.source_kind) return {plan_id: item.plan_id, model_id: item.model_id, capture: item.capture, source_kind: item.source_kind, native_budget: item.native_budget}
      const seed = item.seedText.trim() === '' ? null : Number(item.seedText)
      if (seed !== null && (!Number.isInteger(seed) || seed < 0 || seed > 2147483647)) throw new Error('参考种子须为 0 至 2147483647 的整数，或留空沿用计划。')
      return {plan_id: item.plan_id, model_id: item.model_id, capture: item.capture, reference_seed: seed}
    })}
  }
  const idempotency = (body: string) => {
    if (requestKey.current.body !== body) requestKey.current = {body, key: crypto.randomUUID()}
    return {'Idempotency-Key': requestKey.current.key}
  }
  const addMembers = () => {
    const next = [...draft]
    for (const plan of selectedPlans) for (const selectedModel of selectedModels) {
      const id = selectedModel.id, model = options?.models.find(item => item.id === id) || {...selectedModel, status: 'BLOCKED'}
      if (next.some(item => item.plan_id === plan.id && item.model_id === id)) continue
      const source = sourceOf(plan)
      next.push({key: crypto.randomUUID(), plan_id: plan.id, model_id: id, capture: options?.defaults.capture ?? true, reference_seed: null, ...(source.protocol.id === 'robotwin-easy-hard.v2' ? {source_kind: 'robotwin_native' as const, native_budget: {candidate_budget: 1000, wall_seconds: 7200, candidate_wall_seconds: 1800}} : robocasaProtocols.includes(source.protocol.id) ? {source_kind: 'robocasa_native_stream' as const, native_budget: {case_budget: 1, action_budget: 20000, wall_seconds: 1800}} : {}), seedText: seedFor(source), source, model})
    }
    if (next.length > 32) {setError('组合最多容纳 32 个成员，请减少选中的计划或模型版本。'); return}
    setDraft(next); setError(''); setNotice('已加入计划与模型的组合，可逐项调整捕获和参考种子。')
  }
  const previewDraft = () => act('预览组合资格', async signal => {const value = await api<Definition>('/composed-evaluations/preview', {method: 'POST', body: JSON.stringify(payload()), signal}); if (!signal.aborted) setPreview(value)})
  const save = () => act('保存组合定义', async signal => {
    const body = JSON.stringify(payload())
    const path = draftSourceId ? `/composed-evaluations/plans/${encode(draftSourceId)}/copy` : '/composed-evaluations/plans'
    const value = await api<Definition>(path, {method: 'POST', body, headers: idempotency(`plan:${draftSourceId}:${body}`), signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; choosePlan(value.id!); setDefinition(value); setPlanOffset(0); setRevision(old => old + 1); setNotice('组合定义已冻结保存。每次新建运行都会生成独立子执行。')
  })
  const copy = () => act('复制组合定义', async signal => {
    const body = JSON.stringify({name: `${definition!.name.slice(0, 96)}（副本）`})
    const value = await api<Definition>(`/composed-evaluations/plans/${encode(planId)}/copy`, {method: 'POST', body, headers: idempotency(`copy:${planId}:${body}`), signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; choosePlan(value.id!); setPlanOffset(0); setRevision(old => old + 1); setNotice('已复制为独立组合定义，保留原有冻结版本。')
  })
  const reuse = () => {
    if (!definition) return
    setWorkspaceMode('create'); setDraftSourceId(planId); setName(`${definition.name.slice(0, 96)}（复用）`); setDraft(definition.members.map(member => ({...member.selection, key: crypto.randomUUID(), source: member.source, model: member.model || {id: member.selection.model_id, name: '已不可用的模型版本', algorithm: '未知', status: 'BLOCKED'}, seedText: member.selection.reference_seed == null ? '' : String(member.selection.reference_seed)})))
    setNotice('已放入编辑区。修改成员后重新预览、保存，即得到新的组合定义。'); builderRef.current?.scrollIntoView({behavior: 'smooth', block: 'start'})
  }
  const archive = () => act(definition?.archived ? '解除归档' : '归档组合', async signal => {
    const value = await api<Definition>(`/composed-evaluations/plans/${encode(planId)}/archive`, {method: 'POST', body: JSON.stringify({archived: !definition?.archived}), signal})
    if (!signal.aborted) {setDefinition(value); setRevision(old => old + 1); setNotice(value.archived ? '组合已归档，历史与结果继续保留。' : '已解除归档。')}
  })
  const createRun = () => act('创建独立组合运行', async signal => {
    const value = await api<ComposedRun>(`/composed-evaluations/plans/${encode(planId)}/runs`, {method: 'POST', body: '{}', headers: idempotency(`run:${planId}`), signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; chooseRun(value.id); setRunOffset(0); setRun(value); setRevision(old => old + 1); setNotice('已创建本次运行与独立子执行。请核对资格后启动。')
  })
  const command = (action: 'execute' | 'resume' | 'cancel', partial = false) => act(action === 'cancel' ? '取消组合运行' : action === 'resume' ? '恢复组合运行' : '启动组合运行', async signal => {
    try {
      const value = await api<ComposedRun>(`/composed-evaluations/runs/${encode(runId)}/${action}`, {method: 'POST', ...(action !== 'cancel' ? {body: JSON.stringify({allow_partial: partial})} : {}), signal})
      if (signal.aborted) return
      setRun(value); setNotice(action === 'cancel' ? '已请求取消全部活动子执行。清理完成后可恢复取消或异常案例。' : partial ? '已明确选择仅执行可用子项。未执行项仍保留在结果与原分母中。' : '已提交全部成员执行。各成员独立记录结果。')
    } finally {if (!signal.aborted) setRevision(old => old + 1)}
  })
  const selectedDefinition = definition?.id === planId ? definition : null
  const selectedRun = run?.id === runId ? run : null
  const blockers = selectedRun?.members.some(member => member.status === 'BLOCKED' || !!member.error || memberBlocked(member) > 0) || false
  const runnable = selectedRun?.members.some(member => memberRunnable(member) > 0) || false
  const started = selectedRun?.started ?? selectedRun?.members.some(member => member.execution?.started) ?? false
  const resumable = selectedRun?.can_resume ?? selectedRun?.members.some(member => member.execution?.can_resume) ?? false
  const partialResumable = selectedRun?.creation_complete === false || !!selectedRun?.members.some(member => memberRunnable(member) > 0 && (!member.execution?.started || member.execution?.can_resume)) || !!(selectedRun?.operation && !selectedRun.operation.complete && selectedRun.operation.kind !== 'cancel')
  const showExecution = (id: string) => {onNavigate?.({execution: id}); setExecutionId(id); window.setTimeout(() => executionRef.current?.scrollIntoView({behavior: 'smooth', block: 'start'}), 0)}
  return <section className="section-panel composed-evaluations" aria-label="组合评测工作台">
    <div className="section-heading"><div><h2><Layers3 size={18}/>组合评测工作台</h2><p>把多个保存的计划与模型版本组成一次评测，分别保留协议、分母和成绩。</p></div><button className="icon-button" aria-label="刷新组合评测" disabled={!!busy} onClick={() => setRevision(old => old + 1)}><RefreshCw size={16}/></button></div>
    <div className="ce-body">
      <p className="ce-note">每个组合包含 2–32 个成员。各 Benchmark 和协议独立评分，不计算混合总分，也不作为官方排行榜成绩。</p>
      {error && <p className="ce-error" role="alert">{error}</p>}{notice && <p className="ce-notice" role="status">{notice}</p>}{busy && <p className="ce-loading" role="status"><LoaderCircle size={15} className="spin"/>{busy}…</p>}
      <nav className="evaluation-local-tabs" aria-label="组合工作台区域"><button type="button" aria-pressed={workspaceMode === 'create'} onClick={() => setWorkspaceMode('create')}>创建组合</button><button type="button" aria-pressed={workspaceMode === 'history'} onClick={() => setWorkspaceMode('history')}>已保存组合与运行</button></nav>
      <div hidden={workspaceMode !== 'create'}>
      <fieldset ref={builderRef} disabled={!!busy}><legend>1 · 选择计划与模型版本</legend>
        {optionsError && <p className="ce-error" role="alert">选项读取失败：{optionsError}<button className="text-button" onClick={() => setRevision(old => old + 1)}>重试读取选项</button></p>}
        <div className="ce-selector-grid"><div><h3>已保存的协议计划 <span>{selectedPlans.length} 个已选</span></h3>{optionsLoading && <p role="status">正在读取计划…</p>}<div className="ce-options" aria-label="组合来源计划">{options?.source_plans.items.map(plan => <label key={plan.id} className="ce-option"><input type="checkbox" checked={selectedPlans.some(item => item.id === plan.id)} disabled={optionsLoading} onChange={event => setSelectedPlans(old => event.target.checked ? [...old, plan] : old.filter(item => item.id !== plan.id))}/><span><strong>{plan.name}</strong><small>{plan.plan.protocol.benchmark_id || plan.plan.protocol.id.split('-')[0]} · {plan.plan.protocol.id}</small><small>{count(plan.plan.requested_cases)} 案例 · {plan.archived ? '已归档' : '已保存'} · {plan.id}</small></span></label>)}{!optionsLoading && !options?.source_plans.items.length && <p className="ce-empty">暂无已保存计划。先在上方协议工作台保存评测计划，再刷新这里。</p>}</div><Pager offset={optionsOffset} total={options?.source_plans.total || 0} loading={optionsLoading || !!busy} label="来源计划" onChange={setOptionsOffset}/>{selectedPlans.length > 0 && <button className="text-button" onClick={() => setSelectedPlans([])}>清空计划选择（含其他页）</button>}</div>
          <div><h3>模型版本 <span>{selectedModels.length} 个已选</span></h3><div className="ce-options" aria-label="组合模型版本">{[...(options?.models || []), ...selectedModels.filter(selected => !options?.models.some(model => model.id === selected.id)).map(model => ({...model, status: 'BLOCKED'}))].map(model => <label key={model.id} className="ce-option"><input type="checkbox" checked={selectedModels.some(item => item.id === model.id)} disabled={optionsLoading} onChange={event => setSelectedModels(old => event.target.checked ? [...old, model] : old.filter(item => item.id !== model.id))}/><span><strong>{modelOptionLabel(model)}</strong><small>{model.algorithm} · {labels[model.status] || model.status}</small><small>版本 {model.id}</small><small>清单 {short(model.manifest_sha256)}</small></span></label>)}{!optionsLoading && !options?.models.length && <p className="ce-empty">暂无可用的三算法模型版本。完成注册后刷新此处；未通过验证的版本也会保留并注明原因。</p>}</div><p className="ce-muted">LIBERO 与 RoboTwin 原生双臂版本均可选择；协议与模型本体不匹配时保留阻塞原因。未就绪版本可加入定义，执行资格由预览说明。</p></div></div>
        <div className="ce-actions"><button className="button secondary" disabled={optionsLoading || !!optionsError || !selectedPlans.length || !selectedModels.length} onClick={addMembers}><Plus size={14}/>加入所选组合（{selectedPlans.length * selectedModels.length} 对）</button><span className="ce-muted">重复的计划与模型组合会自动跳过。</span></div>
        <div className="ce-heading"><h3>2 · 核对成员与执行条件</h3><span>{draft.length} / 32 个成员</span></div>
        <label className="ce-name">组合名称<input value={name} maxLength={100} onChange={event => setName(event.target.value)}/></label>
        {!draft.length ? <p className="ce-empty">勾选计划和模型版本后，点击“加入所选组合”。</p> : <div className="ce-members">{draft.map((item, index) => <article className="ce-member" key={item.key}><div className="ce-heading"><h4>{index + 1}. {item.source.name}</h4><button className="icon-button" aria-label={`移除成员 ${index + 1}`} onClick={() => setDraft(old => old.filter(value => value.key !== item.key))}><X size={15}/></button></div><p><strong>{modelOptionLabel(item.model)}</strong><small>模型版本：{item.model_id} · {labels[item.model.status] || item.model.status}</small><small>清单摘要：{short(item.model.manifest_sha256)}</small></p><DenominatorFacts source={item.source}/><p>执行来源：{sourceLabel(item.source_kind)}</p>{item.source_kind === 'robotwin_native' && <div className="ce-member-inputs">{([['candidate_budget', '每配置候选累计上限', 1, 100000], ['wall_seconds', '每配置累计秒数', 10, 2592000], ['candidate_wall_seconds', '单候选秒数', 10, 7200]] as const).map(([field, label, min, max]) => <label key={field}>{label}<input aria-label={`成员 ${index + 1} ${label}`} type="number" min={min} max={max} value={item.native_budget![field]} onChange={event => setDraft(old => old.map(value => value.key === item.key ? {...value, native_budget: {...value.native_budget!, [field]: Number(event.target.value)}} : value))}/></label>)}</div>}{item.source_kind === 'robocasa_native_stream' && <div className="ce-member-inputs">{([['case_budget', '每种子本次完成案例上限', 1, 2500], ['action_budget', '每种子本次动作预算', 1, 20000000], ['wall_seconds', '每种子本次秒数', 1, 86400]] as const).map(([field, label, min, max]) => <label key={field}>{label}<input aria-label={`成员 ${index + 1} ${label}`} type="number" min={min} max={max} value={item.native_budget![field]} onChange={event => setDraft(old => old.map(value => value.key === item.key ? {...value, native_budget: {...value.native_budget!, [field]: Number(event.target.value)}} : value))}/></label>)}</div>}<div className="ce-member-inputs"><label className="ce-checkbox"><input type="checkbox" checked={item.capture} onChange={event => setDraft(old => old.map(value => value.key === item.key ? {...value, capture: event.target.checked} : value))}/><span>保存首尾相机图像</span></label>{item.source.protocol.id === referenceProtocol ? <label>参考评测种子<input aria-label={`成员 ${index + 1} 参考种子`} type="number" min={0} max={2147483647} step={1} placeholder="沿用计划显式种子" value={item.seedText} onChange={event => setDraft(old => old.map(value => value.key === item.key ? {...value, seedText: event.target.value} : value))}/><small>留空时沿用计划中的显式种子。</small></label> : <p className="ce-muted">参考种子：不适用，沿用协议计划。</p>}</div></article>)}</div>}
        <div className="ce-actions"><button className="button secondary" disabled={draft.length < 2 || draft.length > 32 || !name.trim()} onClick={() => void previewDraft()}>预览组合资格</button><button className="button primary" disabled={!preview || !name.trim()} onClick={() => void save()}>保存不可变组合定义</button>{draft.length === 1 && <span className="ce-muted">至少再加入一个成员。</span>}</div>
      </fieldset>
      {preview && <div className="ce-section" aria-label="组合资格预览"><div className="ce-heading"><h3>组合资格预览</h3><Status status={preview.status}/></div><p className="ce-muted">可保存含阻塞成员的定义。保存不会启动运行；启动前会再次核对资格。</p><MemberCards members={preview.members}/></div>}
      </div>
      <div hidden={workspaceMode !== 'history'}>
      <div className="ce-section" aria-label="已保存组合定义"><div className="ce-heading"><h3>3 · 已保存组合</h3><button className="text-button" disabled={!!busy || plansLoading} onClick={() => setRevision(old => old + 1)}>刷新组合列表</button></div>{plansError && <p className="ce-error" role="alert">{plansError}</p>}{plansLoading && <p role="status">正在读取组合列表…</p>}<div className="ce-records">{plans.items.map(item => <button key={item.id} className={`ce-record ${planId === item.id ? 'selected' : ''}`} disabled={!!busy || plansLoading} aria-pressed={planId === item.id} onClick={() => choosePlan(item.id!)}><span><strong>{item.name}</strong><small>{item.members.length} 个成员 · {item.archived ? '已归档' : '已保存'} · {item.id}</small></span><ArrowRight size={15}/></button>)}</div>{!plansLoading && !plans.items.length && <p className="ce-empty">尚无组合定义，保存后即可反复创建独立运行。</p>}<Pager offset={planOffset} total={plans.total} loading={plansLoading || !!busy} label="组合" onChange={setPlanOffset}/></div>
      {definitionLoading && <p role="status">正在读取组合定义…</p>}{definitionError && <p className="ce-error" role="alert">{definitionError}</p>}
      {selectedDefinition && <div className="ce-section" aria-label="组合定义详情"><div className="ce-heading"><h3>{selectedDefinition.name}</h3><span className="badge status-queued">{selectedDefinition.archived ? '已归档' : '不可变定义'}</span></div><p className="ce-muted">组合 ID：<code>{selectedDefinition.id}</code>{selectedDefinition.created_at && <> · {new Date(selectedDefinition.created_at).toLocaleString('zh-CN')}</>}</p><div className="ce-actions"><a className="button secondary" href={`/api/composed-evaluations/plans/${encode(planId)}/export`} download><Download size={14}/>下载完整定义</a><button className="button secondary" disabled={!!busy} onClick={() => void copy()}><Copy size={14}/>复制为新组合</button><button className="button secondary" disabled={!!busy} onClick={reuse}>复用到编辑区</button><button className="button secondary" disabled={!!busy} onClick={() => void archive()}><Archive size={14}/>{selectedDefinition.archived ? '解除归档' : '归档组合'}</button></div><details><summary>查看全部冻结成员（{selectedDefinition.members.length}）</summary><MemberCards members={selectedDefinition.members}/></details>
        {selectedDefinition.archived && <p className="ce-warning">此定义已归档。历史仍可查看，解除归档后才能新建运行或恢复。</p>}
        <div className="ce-actions"><button className="button primary" disabled={!!busy || !!definitionError || !!selectedDefinition.archived} onClick={() => void createRun()}><Plus size={14}/>创建新组合运行</button><span className="ce-muted">每次创建独立子执行，历史结果不会被覆盖。</span></div>
        <h3>该组合的运行记录</h3>{runsError && <p className="ce-error" role="alert">{runsError}</p>}{runsLoading && <p role="status">正在读取运行记录…</p>}<div className="ce-records">{runs.items.map(item => <button key={item.id} className={`ce-record ${runId === item.id ? 'selected' : ''}`} disabled={!!busy || runsLoading} aria-pressed={runId === item.id} onClick={() => chooseRun(item.id)}><span><strong>{item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : item.name}</strong><small>{item.id}</small></span><Status status={item.status}/></button>)}</div>{!runsLoading && !runs.items.length && <p className="ce-empty">暂无运行。创建后先核对资格，再启动。</p>}<Pager offset={runOffset} total={runs.total} loading={runsLoading || !!busy} label="运行" onChange={setRunOffset}/>
      </div>}
      {runLoading && <p role="status">正在读取组合运行…</p>}{runError && <p className="ce-error" role="alert">{runError}<button className="text-button" onClick={() => setRevision(old => old + 1)}>重试读取运行</button></p>}
      {selectedRun && <div className="ce-section" aria-label="组合运行详情"><div className="ce-heading"><h3>本次组合运行</h3><Status status={selectedRun.status}/></div><p>运行 ID：<code>{selectedRun.id}</code></p><p className="ce-note">下列成员保留各自原始分母与独立成绩，不计算跨成员总分。</p>{selectedRun.error && <p className="ce-error" role="alert">{selectedRun.error}</p>}{blockers && <p className="ce-warning">存在条件未满足的成员或案例，不能启动全部成员。只有点击“仅执行可用子项”才会跳过不可用子项；未执行项和原分母始终保留。</p>}{(selectedRun.allow_partial || selectedRun.operation?.allow_partial) && <p className="ce-warning">本次已选择部分执行：请逐项查看未执行内容，不能将已完成子项视为完整组合成绩。</p>}<div className="ce-actions"><button className="button primary" disabled={!!busy || runLoading || !!runError || !!selectedDefinition?.archived || started || blockers || !runnable} onClick={() => void command('execute')}>启动全部成员</button>{!started && blockers && <button className="button secondary ce-partial" disabled={!!busy || runLoading || !!runError || !!selectedDefinition?.archived || !runnable} onClick={() => void command('execute', true)}>仅执行可用子项</button>}<button className="button secondary" disabled={!!busy || !active(selectedRun.status)} onClick={() => void command('cancel')}>取消组合运行</button><button className="button secondary" disabled={!!busy || runLoading || !!runError || !!selectedDefinition?.archived || !resumable || blockers || !!(selectedRun.operation && !selectedRun.operation.complete && selectedRun.operation.allow_partial)} onClick={() => void command('resume')}>恢复取消／异常案例</button>{resumable && partialResumable && (blockers || selectedRun.operation?.allow_partial) && <button className="button secondary ce-partial" disabled={!!busy || runLoading || !!runError || !!selectedDefinition?.archived} onClick={() => void command('resume', true)}>仅恢复可用子项</button>}</div><p className="ce-muted">{active(selectedRun.status) ? '每 5 秒刷新本次运行状态；子执行只刷新当前页案例。' : '当前运行未轮询，可点击顶部刷新按钮重新读取。'}恢复只追加取消或异常案例的尝试，保留已正常结束的结果。</p><MemberCards members={selectedRun.members} selectedExecution={executionId} onOpenExecution={showExecution}/>
        {executionId && !selectedRun.members.some(member => member.execution_id === executionId) && <p className="ce-error" role="alert">指定子执行不属于此组合运行，请从成员中选择。</p>}{enabled && executionId && selectedRun.members.some(member => member.execution_id === executionId) && <div ref={executionRef}>{selectedRun.members.find(member => member.execution_id === executionId)?.selection.source_kind === 'robocasa_native_stream' ? <RobocasaCompositionChild key={executionId} executionId={executionId} revision={revision} onClose={() => {setExecutionId(''); onNavigate?.({execution: undefined})}}/> : selectedRun.members.find(member => member.execution_id === executionId)?.selection.source_kind === 'robotwin_native' ? <NativeCompositionChild key={executionId} executionId={executionId} revision={revision} onClose={() => {setExecutionId(''); onNavigate?.({execution: undefined})}}/> : <ChildExecution key={executionId} executionId={executionId} revision={revision} onSelectRun={onSelectRun} onClose={() => {setExecutionId(''); onNavigate?.({execution: undefined})}}/>}</div>}
      </div>}
      </div>
    </div>
  </section>
}

function ChildExecution({executionId, revision, onSelectRun, onClose}: {executionId: string; revision: number; onSelectRun?: (run: Run) => void; onClose: () => void}) {
  const [execution, setExecution] = useState<Execution | null>(null), [cases, setCases] = useState<Page<ExecutionCase>>({items: [], total: 0})
  const [offset, setOffset] = useState(0), [loading, setLoading] = useState(true), [error, setError] = useState(''), [refresh, setRefresh] = useState(0)
  const [evidence, setEvidence] = useState<ExecutionCase | null>(null), [busy, setBusy] = useState(''), [actionError, setActionError] = useState('')
  const action = useRef<AbortController | null>(null)
  useEffect(() => () => action.current?.abort(), [])
  useEffect(() => {
    const controller = new AbortController(); let timer = 0; setLoading(true); setError('')
    const poll = async () => {
      const responses = await Promise.allSettled([api<Execution>(`/protocol-executions/${encode(executionId)}`, {signal: controller.signal}), api<Page<ExecutionCase>>(`/protocol-executions/${encode(executionId)}/cases?offset=${offset}&limit=${casePageSize}`, {signal: controller.signal})])
      if (controller.signal.aborted) return
      const errors: string[] = []
      if (responses[0].status === 'fulfilled') {setExecution(responses[0].value); if (active(responses[0].value.status)) timer = window.setTimeout(() => void poll(), 5000)} else errors.push(`子执行：${message(responses[0].reason)}`)
      if (responses[1].status === 'fulfilled') setCases(responses[1].value); else errors.push(`案例：${message(responses[1].reason)}`)
      setError(errors.join('；')); setLoading(false)
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [executionId, offset, revision, refresh])
  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (action.current) return
    const controller = new AbortController(); action.current = controller; setBusy(label); setActionError('')
    try {await work(controller.signal)} catch (error) {if (!controller.signal.aborted) setActionError(message(error))}
    finally {if (!controller.signal.aborted) setBusy(''); if (action.current === controller) action.current = null}
  }
  const readEvidence = (item: ExecutionCase) => act('读取案例证据', async signal => {const value = await api<ExecutionCase>(`/protocol-executions/${encode(executionId)}/cases/${encode(item.case_id)}`, {signal}); if (!signal.aborted) setEvidence(value)})
  const openRun = (item: ExecutionCase) => act('打开关联运行', async signal => {if (!item.run_id || item.run_deleted || !onSelectRun) return; const run = await api<Run>(`/runs/${encode(item.run_id)}`, {signal}); if (!signal.aborted) onSelectRun(run)})
  const outcome = (item: ExecutionCase) => item.status === 'succeeded' && item.result?.execution_status === 'completed' ? item.result.success ? '任务成功' : '任务失败（正常结束）' : labels[item.status] || item.status
  const imageRoles = [['before_png_base64', '初始 · 场景相机'], ['before_wrist_png_base64', '初始 · 腕部相机'], ['after_png_base64', '结束 · 场景相机'], ['after_wrist_png_base64', '结束 · 腕部相机']] as const
  const evidenceImages = imageRoles.flatMap(([key, label]) => {const content = evidence?.result?.protocol_execution?.renders?.[key]; return content ? [{key, label, content}] : []})
  const evidenceMediaDeleted = evidence?.run_deleted || cases.items.some(item => item.case_id === evidence?.case_id && item.run_deleted)
  const evidenceChanged = evidence && cases.items.some(item => item.case_id === evidence.case_id && (item.run_id !== evidence.run_id || item.status !== evidence.status || item.run_deleted !== evidence.run_deleted))
  return <div className="ce-child" aria-label="组合子执行案例详情"><div className="ce-heading"><h3>子执行与真实运行</h3><button className="text-button" onClick={onClose}>收起子执行</button></div><p><code>{executionId}</code>{execution && <> · <Status status={execution.status}/></>}</p><p className="ce-muted">全部案例固定保留。点击“打开真实运行”可查看对应运行日志、结果与媒体。</p>{[error, actionError].filter(Boolean).map((value, index) => <p className="ce-error" role="alert" key={index}>{value}</p>)}<div className="ce-actions"><button className="button secondary" disabled={loading || !!busy} onClick={() => setRefresh(old => old + 1)}>刷新子执行</button>{(loading || busy) && <span role="status">{busy || '读取子执行与当前页案例'}…</span>}</div><div className="ce-table-scroll"><table><thead><tr><th>配置与案例</th><th>初态与种子</th><th>状态与缺项</th><th>真实运行与证据</th></tr></thead><tbody>{cases.items.map(item => <tr key={item.case_id}><td>{item.configuration_id}<small>回合 {item.episode_index + 1}</small><code>{item.case_id}</code></td><td>保存初态 {valueText(item.scenario.init_state_index)}<small>评测种子 {valueText(item.eval_seed)}</small><small>策略种子 {valueText(item.execution_seed_binding?.policy_seed ?? item.policy_seed)}</small></td><td><strong>{outcome(item)}</strong>{item.result?.episodes?.[0] && <small>控制步数 {valueText(item.result.episodes[0].steps)} · 终止 {valueText(item.result.episodes[0].termination)}</small>}{item.error && <p className="ce-error-text">{item.error}</p>}{!!item.blockers.length && <details><summary>缺项原因（{item.blockers.length}）</summary><ul>{item.blockers.map((blocker, index) => <li key={index}>{blocker.detail}</li>)}</ul></details>}</td><td>{item.attempts.length} 次尝试{item.run_deleted && <small>关联运行已删除，持久结果仍保留。</small>}<div className="ce-case-actions"><button className="text-button" disabled={!!busy} onClick={() => void readEvidence(item)}>查看完整案例证据</button>{item.run_id && !item.run_deleted && onSelectRun && <button className="text-button" disabled={!!busy} onClick={() => void openRun(item)}>打开真实运行<ArrowRight size={12}/></button>}{!item.run_id && <small>此案例尚未创建真实运行。</small>}</div></td></tr>)}</tbody></table></div>{!loading && !cases.items.length && <p className="ce-empty">{error ? '本页案例读取失败，请重试。' : '本页暂无案例。'}</p>}<Pager offset={offset} total={cases.total} size={casePageSize} loading={loading || !!busy} label="子案例" onChange={value => {setOffset(value); setCases(old => ({...old, items: []})); setEvidence(null)}}/>{evidence && <div className="ce-evidence" aria-label="组合案例完整证据"><div className="ce-heading"><h4>案例完整证据</h4><button className="text-button" onClick={() => setEvidence(null)}>收起证据</button></div><p><code>{evidence.case_id}</code></p>{evidenceChanged && <p className="ce-warning">此案例状态已变化，当前显示上次读取的证据快照。</p>}<div className="ce-actions"><button className="button secondary" disabled={!!busy} onClick={() => void readEvidence(evidence)}>刷新证据</button>{evidence.run_id && !evidenceMediaDeleted && <a className="button secondary" href={`/api/runs/${encode(evidence.run_id)}/artifacts/result.json`} download>下载真实运行结果</a>}</div>{evidenceMediaDeleted && <p className="ce-warning">关联运行已删除，媒体文件不可用，持久案例结果仍保留。</p>}{!evidenceMediaDeleted && !!evidenceImages.length && <div className="ce-images">{evidenceImages.map(image => <figure key={image.key}><img loading="lazy" src={`data:image/png;base64,${image.content}`} alt={image.label}/><figcaption>{image.label}</figcaption></figure>)}</div>}{!evidenceImages.length && <p className="ce-muted">此案例暂无首尾图像证据（捕获关闭或执行未到捕获阶段）。</p>}<details><summary>完整结构化证据与尝试记录</summary><pre>{JSON.stringify(evidence, null, 2)}</pre></details></div>}</div>
}
