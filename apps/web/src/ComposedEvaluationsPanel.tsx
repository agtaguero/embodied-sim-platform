import {useEffect, useRef, useState} from 'react'
import {Archive, ArrowLeft, ArrowRight, Copy, Download, Layers3, LoaderCircle, Plus, RefreshCw, X} from 'lucide-react'
import {api} from './api'
import type {Run} from './api'
import {modelOptionLabel} from './external-models'
import type {ModelOptionIdentity} from './external-models'
import {navigateWorkspace, registerWorkspaceGuard, workspaceHref} from './workspace-navigation'
import {batchChildHref, batchModels, batchRoute, batchSourceKind} from './batch-evaluation-workspace'
import './task-workspace.css'
import './composed-evaluations.css'

type Page<T> = {items: T[]; total: number}
type ModelVersion = ModelOptionIdentity & {id: string; name: string; algorithm: string; status: string; model_kind?: string; manifest_sha256?: string | null; identity_sha256?: string | null}
type Protocol = {id: string; benchmark_id?: string; version?: string; sha256?: string}
type Denominators = {protocol_expected_cases?: number; reference_selected_cases?: number; requested_cases?: number; effective_case_denominator?: number; requested_base_tasks?: number; selected_configurations?: number}
type SourcePlan = {id: string; name: string; archived: boolean; plan: Denominators & {protocol: Protocol; classification: string; sha256?: string; case_set_sha256?: string}}
type Selection = {plan_id: string; model_id: string; capture: boolean; reference_seed?: number | null; source_kind?: 'robotwin_native' | 'robocasa_native_stream'; native_budget?: Partial<Record<'candidate_budget' | 'wall_seconds' | 'candidate_wall_seconds' | 'case_budget' | 'action_budget', number>>}
type Source = {benchmark_id?: string; plan_id: string; name: string; plan_sha256?: string; case_set_sha256?: string; protocol: Protocol; denominators: Denominators; classification: string}
type Progress = {completed_cases: number; finished_cases: number; successes: number; denominator: number; coverage: number; success_rate: number | null}
type Execution = {id: string; status: string; requested_cases: number; effective_case_denominator: number; runnable_cases: number; blocked_cases: number; reasons: string[]; progress: Progress; counts: Record<string, number>; can_resume: boolean; started: boolean; model_name?: string; model_id?: string; plan_id?: string}
type Member = {member_id: string; selection: Selection; source: Source; model: ModelVersion | null; status: string; reasons: string[]; runnable_cases?: number; blocked_cases?: number; qualification?: {runnable_cases: number; blocked_cases: number; reasons?: string[]}; execution_id?: string | null; copied_plan_id?: string | null; execution?: Execution | null; error?: string | null}
type Definition = {id?: string; name: string; status: string; archived?: boolean; created_at?: string; members: Member[]; aggregate_score: null; official_score_available: false}
type ComposedRun = Definition & {id: string; plan_id: string; creation_complete?: boolean; started?: boolean; can_resume?: boolean; allow_partial?: boolean; operation?: {kind: string; complete: boolean; allow_partial?: boolean} | null; error?: string | null}
type Options = {models: ModelVersion[]; source_plans: Page<SourcePlan>; defaults: {capture: boolean}}
type Draft = Selection & {key: string; source: Source; model: ModelVersion; seedText: string}
const pageSize = 10
const memberPageSize = 3
const boundedMemberOffset = (offset: number, total: number) => Math.min(offset, Math.floor(Math.max(0, total - 1) / memberPageSize) * memberPageSize)
const referenceProtocols = ['libero-benchmark-default.v1', 'libero-full130-reference.v1']
const labels: Record<string, string> = {READY: '可执行', BLOCKED: '条件未满足', queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行异常', cancelled: '已取消', dispatching: '分发待恢复', cancelling: '取消待完成', skipped: '未执行', pending: '尚未执行', VALIDATING: '验证中', REJECTED: '验证未通过', UNVERIFIED: '待 I/O 检查'}
const active = (status?: string) => status === 'running' || status === 'queued' || status === 'dispatching' || status === 'cancelling'
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试'
const count = (value?: number | null) => value == null ? '—' : value.toLocaleString('zh-CN')
const percent = (value?: number | null) => value == null ? '结果未齐，暂不计算' : `${(value * 100).toLocaleString('zh-CN', {maximumFractionDigits: 2})}%`
const short = (value?: string | null) => value ? value.slice(0, 16) : '未提供'
const encode = encodeURIComponent
const sourceOf = (plan: SourcePlan): Source => ({plan_id: plan.id, name: plan.name, plan_sha256: plan.plan.sha256, case_set_sha256: plan.plan.case_set_sha256, protocol: plan.plan.protocol, denominators: plan.plan, classification: plan.plan.classification})
const sourceLabel = (kind?: string) => kind === 'robocasa_native_stream' ? 'RoboCasa 原生厨房顺序流' : kind === 'robotwin_native' ? 'RoboTwin 原生双臂槽位' : '冻结协议案例'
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
function MemberIdentity({member}: {member: Member}) {
  return <details><summary>{member.source.name} · {member.model?.name || member.selection.model_id} · 冻结身份</summary><dl className="tw-facts">{[
    ['来源方案', member.source.plan_id], ['执行方案副本', member.execution?.plan_id || member.copied_plan_id], ['方案摘要', member.source.plan_sha256], ['案例集合摘要', member.source.case_set_sha256], ['协议摘要', member.source.protocol.sha256], ['模型版本', member.selection.model_id], ['模型清单摘要', member.model?.manifest_sha256], ['模型身份摘要', member.model?.identity_sha256], ['子执行', member.execution_id],
  ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd><code>{value || '未提供'}</code></dd></div>)}</dl><p>首尾图像{member.selection.capture ? '开启' : '关闭'} · 参考种子：{member.selection.reference_seed ?? '沿用方案／不适用'}</p><p>执行来源：{sourceLabel(member.selection.source_kind)}</p>{member.selection.native_budget && <pre>{JSON.stringify(member.selection.native_budget, null, 2)}</pre>}</details>
}
function MemberCards({members, executionId = '', links = false, startIndex = 0}: {members: Member[]; executionId?: string; links?: boolean; startIndex?: number}) {
  return <div className="ce-members">{members.map((member, index) => {
    const execution = member.execution, progress = execution?.progress
    const reasons = [...new Set([...(member.reasons || []), ...(execution?.reasons || []), ...(member.qualification?.reasons || []), ...(member.error ? [member.error] : [])])]
    return <article className={`ce-member ${memberBlocked(member) ? 'ce-member-blocked' : ''} ${member.execution_id === executionId ? 'ce-member-selected' : ''}`} key={member.member_id || index}>
      <div className="ce-heading"><h3>{startIndex + index + 1}. {member.source.name}</h3><Status status={execution?.status || member.status}/></div>
      <p><strong>{member.model ? modelOptionLabel(member.model) : member.selection.model_id}</strong></p><p className="tw-note">{member.source.benchmark_id || member.source.protocol.benchmark_id || member.source.protocol.id.split('-')[0]} · {member.source.classification}</p>
      <p className="ce-member-summary">成功 <strong>{count(progress?.successes)}</strong> · 固定分母 <strong>{count(progress?.denominator ?? member.source.denominators.effective_case_denominator)}</strong> · 已完成 {count(progress?.completed_cases)} · 异常 {count(execution?.counts.failed)}</p>
      {progress && <p>完成覆盖 {percent(progress.coverage)} · 成功率 {percent(progress.success_rate)}<br/>未形成有效结果 {count(Math.max(0, progress.denominator - progress.completed_cases))} · 取消 {count(execution?.counts.cancelled || 0)}</p>}
      <p>可执行 {count(memberRunnable(member))} · 阻塞 {count(memberBlocked(member))}</p>
      {!!reasons.length && <details><summary>待满足条件（{reasons.length}）</summary><ul>{reasons.map((reason, i) => <li key={i}>{reason}</li>)}</ul></details>}
      {links && (member.execution_id ? <a className="button secondary" href={batchChildHref(member)}>查看任务详情与案例<ArrowRight size={14}/></a> : <p className="tw-warning">尚未生成子执行，原案例与全部分母仍保留。</p>)}
      <details><summary>协议与分母</summary><DenominatorFacts source={member.source}/><p>{sourceLabel(member.selection.source_kind)}{member.selection.source_kind ? ' · 参考管线 NOT_VERIFIED' : ''}</p></details>
    </article>
  })}</div>
}

export default function ComposedEvaluationsPanel({refreshToken = 0, active: enabled = true, navigation}: {refreshToken?: number; onSelectRun?: (run: Run) => void; active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const route = batchRoute(navigation), {page, planId, runId, executionId, area, offset: planOffset, runOffset} = route
  const [options, setOptions] = useState<Options | null>(null), [optionsOffset, setOptionsOffset] = useState(0)
  const [optionsLoading, setOptionsLoading] = useState(false), [optionsError, setOptionsError] = useState('')
  const [sourcePlan, setSourcePlan] = useState<SourcePlan | null>(null), [selectedModelIds, setSelectedModelIds] = useState<string[]>([])
  const [draft, setDraft] = useState<Draft[]>([]), [name, setName] = useState('我的批量评测'), [draftSourceId, setDraftSourceId] = useState('')
  const [dirty, setDirty] = useState(false), dirtyRef = useRef(false)
  const [preview, setPreview] = useState<Definition | null>(null)
  const [draftOffset, setDraftOffset] = useState(0), [previewOffset, setPreviewOffset] = useState(0)
  const editorOffset = boundedMemberOffset(draftOffset, draft.length)
  const qualificationOffset = boundedMemberOffset(previewOffset, preview?.members.length || 0)
  const [plans, setPlans] = useState<Page<Definition>>({items: [], total: 0}), [plansLoading, setPlansLoading] = useState(false), [plansError, setPlansError] = useState('')
  const [definition, setDefinition] = useState<Definition | null>(null), [definitionLoading, setDefinitionLoading] = useState(false), [definitionError, setDefinitionError] = useState('')
  const [runs, setRuns] = useState<Page<ComposedRun>>({items: [], total: 0}), [runsLoading, setRunsLoading] = useState(false), [runsError, setRunsError] = useState('')
  const [run, setRun] = useState<ComposedRun | null>(null), [runLoading, setRunLoading] = useState(false), [runError, setRunError] = useState('')
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState(''), [revision, setRevision] = useState(0)
  const actionController = useRef<AbortController | null>(null), requestKey = useRef({body: '', key: ''})
  const selectedRun = page === 'run' && run?.id === runId && (!planId || run.plan_id === planId) ? run : null
  const effectivePlanId = planId || selectedRun?.plan_id || ''
  const selectedDefinition = definition?.id === effectivePlanId ? definition : null
  const modelsFor = (protocolId: string) => batchModels(protocolId, options?.models || [])
  const modelEligible = (item: Draft) => modelsFor(item.source.protocol.id).some(model => model.id === item.model_id)
  const invalidMembers = options ? draft.filter(item => !modelEligible(item)) : []
  const canPreview = draft.length >= 2 && draft.length <= 32 && !invalidMembers.length && !!options && !optionsLoading && !optionsError && !!name.trim()
  const step = route.step === 3 && !preview ? 2 : route.step
  const go = (values: Record<string, string | undefined>) => navigateWorkspace('evaluation', 'composed', values)
  const detailGo = (nextArea: string) => go({plan: effectivePlanId || undefined, run: runId || undefined, area: nextArea, execution: nextArea === 'members' ? executionId || undefined : undefined, runOffset: runOffset ? String(runOffset) : undefined, memberOffset: route.memberOffset ? String(route.memberOffset) : undefined})
  const markDirty = () => {dirtyRef.current = true; setDirty(true); setPreview(null)}
  const clearDraft = () => {setDraft([]); setName('我的批量评测'); setDraftSourceId(''); setSourcePlan(null); setSelectedModelIds([]); setPreview(null); setDraftOffset(0); setPreviewOffset(0); dirtyRef.current = false; setDirty(false)}
  const newDraft = () => {if (dirtyRef.current && !window.confirm('开始新的批量评测会覆盖当前草稿，是否继续？')) return; clearDraft(); go({page: 'new', step: '1'})}
  useEffect(() => registerWorkspaceGuard(hash => {
    if (!enabled || !dirtyRef.current || page !== 'new' || !hash.startsWith('#/evaluation/composed')) return true
    const next = batchRoute(new URLSearchParams(hash.split('?')[1] || ''))
    return next.page === 'new' || window.confirm('批量评测尚未保存，离开编辑器后仍保留草稿，是否继续？')
  }), [enabled, page])
  useEffect(() => {
    if (!dirty) return
    const unload = (event: BeforeUnloadEvent) => {event.preventDefault(); event.returnValue = ''}
    window.addEventListener('beforeunload', unload); return () => window.removeEventListener('beforeunload', unload)
  }, [dirty])
  // A write belongs to its record and editor step, including browser back/forward.
  // Aborting the response never assumes a server-side write was rolled back.
  useEffect(() => {
    setBusy('')
    return () => {actionController.current?.abort(); actionController.current = null}
  }, [enabled, page, planId, runId, route.step])
  useEffect(() => {setError(''); setNotice('')}, [page, planId, runId])
  useEffect(() => {
    if (!enabled || page !== 'new') return
    const controller = new AbortController(); setOptionsLoading(true); setOptionsError('')
    void api<Options>(`/composed-evaluations/options?offset=${optionsOffset}&limit=${pageSize}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) {setOptions(value); setPreview(null)}}).catch(error => {if (!controller.signal.aborted) setOptionsError(message(error))}).finally(() => {if (!controller.signal.aborted) setOptionsLoading(false)})
    return () => controller.abort()
  }, [enabled, page, optionsOffset, revision, refreshToken])
  useEffect(() => {
    if (!enabled || page !== 'list') return
    const controller = new AbortController(); setPlansLoading(true); setPlansError('')
    void api<Page<Definition>>(`/composed-evaluations/plans?offset=${planOffset}&limit=${pageSize}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setPlans(value)}).catch(error => {if (!controller.signal.aborted) setPlansError(message(error))}).finally(() => {if (!controller.signal.aborted) setPlansLoading(false)})
    return () => controller.abort()
  }, [enabled, page, planOffset, revision, refreshToken])
  useEffect(() => {
    if (!enabled || !['definition', 'run'].includes(page) || !effectivePlanId) return
    const controller = new AbortController(); setDefinitionLoading(true); setDefinitionError('')
    void api<Definition>(`/composed-evaluations/plans/${encode(effectivePlanId)}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setDefinition(value)}).catch(error => {if (!controller.signal.aborted) setDefinitionError(message(error))}).finally(() => {if (!controller.signal.aborted) setDefinitionLoading(false)})
    return () => controller.abort()
  }, [enabled, page, effectivePlanId, revision, refreshToken])
  useEffect(() => {
    if (!enabled || page !== 'definition' || area !== 'run' || !planId) return
    const controller = new AbortController(); setRunsLoading(true); setRunsError(''); setRuns({items: [], total: 0})
    void api<Page<ComposedRun>>(`/composed-evaluations/runs?plan_id=${encode(planId)}&offset=${runOffset}&limit=${pageSize}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setRuns(value)}).catch(error => {if (!controller.signal.aborted) setRunsError(message(error))}).finally(() => {if (!controller.signal.aborted) setRunsLoading(false)})
    return () => controller.abort()
  }, [enabled, page, area, planId, runOffset, revision, refreshToken])
  useEffect(() => {
    if (!enabled || page !== 'run' || !runId) return
    const controller = new AbortController(); let timer = 0; setRunLoading(true); setRunError(''); setRun(null)
    const poll = async () => {
      try {
        const value = await api<ComposedRun>(`/composed-evaluations/runs/${encode(runId)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        if (planId && value.plan_id !== planId) throw new Error('指定运行不属于此批量定义，请核对链接。')
        setRun(value); setRunError('')
        if (active(value.status)) timer = window.setTimeout(() => void poll(), 5000)
      } catch (error) {if (!controller.signal.aborted) setRunError(message(error))}
      finally {if (!controller.signal.aborted) setRunLoading(false)}
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [enabled, page, planId, runId, revision, refreshToken])
  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (!enabled || actionController.current) return
    const controller = new AbortController(); actionController.current = controller; setBusy(label); setError(''); setNotice('')
    try {await work(controller.signal)} catch (error) {if (!controller.signal.aborted) setError(message(error))}
    finally {if (!controller.signal.aborted) setBusy(''); if (actionController.current === controller) actionController.current = null}
  }
  const choosePlan = (id: string) => go({plan: id, area: 'run'})
  const chooseRun = (id: string) => go({plan: effectivePlanId, run: id, area: 'run'})
  const payload = () => {
    if (!canPreview) throw new Error('请选择 2–32 个成员；所有模型必须是与方案匹配的当前 READY 版本。')
    return {name: name.trim(), members: draft.map(item => {
      if (item.source_kind) return {plan_id: item.plan_id, model_id: item.model_id, capture: item.capture, source_kind: item.source_kind, native_budget: item.native_budget}
      const seed = item.seedText.trim() === '' ? null : Number(item.seedText)
      if (seed !== null && (!Number.isInteger(seed) || seed < 0 || seed > 2147483647)) throw new Error('参考种子须为 0 至 2147483647 的整数，或留空沿用方案。')
      return {plan_id: item.plan_id, model_id: item.model_id, capture: item.capture, reference_seed: seed}
    })}
  }
  const idempotency = (body: string) => {
    if (requestKey.current.body !== body) requestKey.current = {body, key: crypto.randomUUID()}
    return {'Idempotency-Key': requestKey.current.key}
  }
  const addMembers = () => {
    if (!sourcePlan || sourcePlan.archived || optionsLoading || optionsError) return
    const next = [...draft], source = sourceOf(sourcePlan), kind = batchSourceKind(source.protocol.id)
    for (const model of modelsFor(source.protocol.id).filter(model => selectedModelIds.includes(model.id))) {
      if (next.some(item => item.plan_id === source.plan_id && item.model_id === model.id)) continue
      next.push({key: crypto.randomUUID(), plan_id: source.plan_id, model_id: model.id, capture: options?.defaults.capture ?? true, reference_seed: null,
        ...(kind ? {source_kind: kind, native_budget: {case_budget: 1, action_budget: 20000, wall_seconds: 1800}} : {}), seedText: '', source, model})
    }
    if (next.length > 32) {setError('批量评测最多容纳 32 个成员，请减少所选模型。'); return}
    markDirty(); setDraft(next); setDraftOffset(boundedMemberOffset(next.length, next.length)); setSelectedModelIds([]); setError(''); setNotice('已加入所选方案与模型；重复成员已跳过。')
  }
  const previewDraft = () => act('检查批量资格', async signal => {const value = await api<Definition>('/composed-evaluations/preview', {method: 'POST', body: JSON.stringify(payload()), signal}); if (!signal.aborted) {setPreview(value); setPreviewOffset(0)}})
  const save = () => act('保存批量定义', async signal => {
    const body = JSON.stringify(payload()), path = draftSourceId ? `/composed-evaluations/plans/${encode(draftSourceId)}/copy` : '/composed-evaluations/plans'
    const value = await api<Definition>(path, {method: 'POST', body, headers: idempotency(`plan:${draftSourceId}:${body}`), signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; clearDraft(); setDefinition(value); choosePlan(value.id!); setRevision(old => old + 1)
  })
  const copy = () => act('复制冻结定义', async signal => {
    const body = JSON.stringify({name: `${selectedDefinition!.name.slice(0, 96)}（副本）`})
    const value = await api<Definition>(`/composed-evaluations/plans/${encode(effectivePlanId)}/copy`, {method: 'POST', body, headers: idempotency(`copy:${effectivePlanId}:${body}`), signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; setDefinition(value); choosePlan(value.id!); setRevision(old => old + 1)
  })
  const reuse = () => {
    if (!selectedDefinition || dirtyRef.current && !window.confirm('使用此定义会覆盖当前未保存草稿，是否继续？')) return
    markDirty(); setDraftSourceId(effectivePlanId); setName(`${selectedDefinition.name.slice(0, 96)}（调整）`)
    setSourcePlan(null); setSelectedModelIds([]); setDraftOffset(0); setPreviewOffset(0)
    setDraft(selectedDefinition.members.map(member => ({...member.selection, key: crypto.randomUUID(), source: member.source, model: member.model || {id: member.selection.model_id, name: '已不可用的模型版本', algorithm: '未知', status: 'BLOCKED'}, seedText: member.selection.reference_seed == null ? '' : String(member.selection.reference_seed)})))
    go({page: 'new', step: '1'})
  }
  const archive = () => act(selectedDefinition?.archived ? '解除归档' : '归档批量定义', async signal => {
    const value = await api<Definition>(`/composed-evaluations/plans/${encode(effectivePlanId)}/archive`, {method: 'POST', body: JSON.stringify({archived: !selectedDefinition?.archived}), signal})
    if (!signal.aborted) {setDefinition(value); setRevision(old => old + 1); setNotice(value.archived ? '已归档，历史与结果继续保留。' : '已解除归档。')}
  })
  const createRun = () => act('创建独立批量运行', async signal => {
    const value = await api<ComposedRun>(`/composed-evaluations/plans/${encode(effectivePlanId)}/runs`, {method: 'POST', body: '{}', headers: idempotency(`run:${effectivePlanId}`), signal})
    if (signal.aborted) return
    requestKey.current = {body: '', key: ''}; setRun(value); chooseRun(value.id); setRevision(old => old + 1)
  })
  const command = (action: 'execute' | 'resume' | 'cancel', partial = false) => act(action === 'cancel' ? '取消批量运行' : action === 'resume' ? '恢复批量运行' : '启动批量运行', async signal => {
    try {
      const value = await api<ComposedRun>(`/composed-evaluations/runs/${encode(runId)}/${action}`, {method: 'POST', ...(action !== 'cancel' ? {body: JSON.stringify({allow_partial: partial})} : {}), signal})
      if (signal.aborted) return
      setRun(value); setNotice(action === 'cancel' ? '已请求取消全部活动子执行。清理完成后可恢复取消或异常案例。' : partial ? '已明确选择仅执行可用子项；未执行项仍保留在原分母中。' : '已提交全部成员，各成员独立记录结果。')
    } finally {if (!signal.aborted) setRevision(old => old + 1)}
  })
  const blockers = selectedRun?.members.some(member => member.status === 'BLOCKED' || !!member.error || memberBlocked(member) > 0) || false
  const runnable = selectedRun?.members.some(member => memberRunnable(member) > 0) || false
  const started = selectedRun?.started ?? selectedRun?.members.some(member => member.execution?.started) ?? false
  const resumable = selectedRun?.can_resume ?? selectedRun?.members.some(member => member.execution?.can_resume) ?? false
  const partialResumable = selectedRun?.creation_complete === false || !!selectedRun?.members.some(member => memberRunnable(member) > 0 && (!member.execution?.started || member.execution?.can_resume)) || !!(selectedRun?.operation && !selectedRun.operation.complete && selectedRun.operation.kind !== 'cancel')
  const retired = !!selectedDefinition?.members.some(member => member.selection.source_kind === 'robotwin_native')
  const unavailable = retired || !!busy || runLoading || !!runError || definitionLoading || !!definitionError || !selectedDefinition || !!selectedDefinition.archived
  const selectedRecord = page === 'run' ? selectedRun : selectedDefinition
  const linkedMemberIndex = selectedRecord?.members.findIndex(member => member.execution_id === executionId) ?? -1
  const memberOffset = boundedMemberOffset(!navigation?.has('memberOffset') && linkedMemberIndex >= 0 ? Math.floor(linkedMemberIndex / memberPageSize) * memberPageSize : route.memberOffset, selectedRecord?.members.length || 0)
  const visibleMembers = selectedRecord?.members.slice(memberOffset, memberOffset + memberPageSize) || []
  const memberPager = <Pager offset={memberOffset} total={selectedRecord?.members.length || 0} size={memberPageSize} loading={false} label="成员" onChange={offset => go({plan: effectivePlanId || undefined, run: runId || undefined, area, memberOffset: String(offset)})}/>
  const previewCards = preview && <><MemberCards members={preview.members.slice(qualificationOffset, qualificationOffset + memberPageSize)} startIndex={qualificationOffset}/><Pager offset={qualificationOffset} total={preview.members.length} size={memberPageSize} loading={!!busy} label="预览成员" onChange={setPreviewOffset}/></>
  return <section className="task-workspace composed-evaluations" aria-label="批量评测工作区">
    <header className="tw-toolbar"><div><h2><Layers3 size={18}/>批量评测</h2><p>组织固定方案与模型版本，每个成员独立保留协议、分母和成绩。</p></div><div className="tw-actions">{page !== 'list' && <button className="text-button" onClick={() => go({page: 'list'})}><ArrowLeft size={15}/>返回批量列表</button>}{dirty && page !== 'new' && <button className="button secondary" onClick={() => go({page: 'new', step: '1'})}>继续草稿</button>}{page !== 'new' && <button className="button primary" disabled={!!busy} onClick={newDraft}><Plus size={15}/>新建批量评测</button>}<button className="icon-button" aria-label="刷新批量评测" disabled={!!busy} onClick={() => setRevision(old => old + 1)}><RefreshCw size={16}/></button></div></header>
    {error && <p className="tw-error" role="alert">{error}</p>}{notice && <p className="ce-notice" role="status">{notice}</p>}{busy && <p className="ce-loading" role="status"><LoaderCircle size={15} className="spin"/>{busy}…</p>}
    {page === 'list' && <article className="tw-card" aria-label="批量定义列表"><div className="ce-heading"><h3>已保存的批量评测</h3><span>{count(plans.total)} 条</span></div><p className="tw-note">定义保存固定成员，可反复创建独立运行。每批 2–32 个成员，不计算跨协议总分。</p>{plansError && <p className="tw-error" role="alert">{plansError}</p>}{plansLoading && <p role="status">正在读取批量列表…</p>}<div className="tw-table-scroll"><table className="tw-record-table"><thead><tr><th>批量名称</th><th>成员</th><th>状态</th><th>保存时间</th><th>操作</th></tr></thead><tbody>{plans.items.map(item => <tr key={item.id}><td>{item.name}</td><td>{item.members.length}</td><td>{item.archived ? '已归档' : '已保存'}</td><td>{item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '—'}</td><td><button className="text-button" disabled={plansLoading} onClick={() => choosePlan(item.id!)}>查看详情</button></td></tr>)}</tbody></table></div>{!plansLoading && !plansError && !plans.items.length && <p className="tw-empty">暂无批量评测。新建后保存固定成员，再创建独立运行。</p>}<Pager offset={planOffset} total={plans.total} loading={plansLoading} label="批量" onChange={offset => go({page: 'list', offset: String(offset)})}/></article>}
    {page === 'new' && <article className="tw-card" aria-label="新建批量评测"><div className="ce-heading"><h3>新建批量评测</h3><span>{draft.length} / 32 个成员</span></div><ol className="tw-steps">{['方案与模型', '检查资格', '确认保存'].map((title, index) => <li key={title}><button aria-current={step === index + 1 ? 'step' : undefined} disabled={!!busy || index === 1 && !canPreview || index === 2 && (!preview || !canPreview)} onClick={() => go({page: 'new', step: String(index + 1)})}>{index + 1}. {title}</button></li>)}</ol>
      {optionsLoading && <p role="status">正在读取方案与当前模型…</p>}{optionsError && <p className="tw-error" role="alert">选项读取失败：{optionsError}<button className="text-button" onClick={() => setRevision(old => old + 1)}>重试</button></p>}
      {step === 1 && <fieldset disabled={!!busy}><legend>为每个固定方案选择模型</legend><p className="tw-note">仅展示与方案执行配置匹配的当前 READY 模型；外部版本独立保留。加入成员后可继续选择其他方案。</p><div className="ce-selector-grid"><div><label>评测方案<select aria-label="批量来源方案" value={sourcePlan?.id || ''} disabled={optionsLoading || !!optionsError} onChange={event => {setSourcePlan(options?.source_plans.items.find(plan => plan.id === event.target.value) || null); setSelectedModelIds([]); markDirty()}}><option value="">选择已保存的固定方案</option>{sourcePlan && !options?.source_plans.items.some(item => item.id === sourcePlan.id) && <option value={sourcePlan.id}>{sourcePlan.name}</option>}{options?.source_plans.items.map(plan => <option key={plan.id} value={plan.id} disabled={plan.archived || plan.plan.protocol.id === 'robotwin-easy-hard.v2'}>{plan.plan.protocol.id === 'robotwin-easy-hard.v2' ? '已退役 · ' : ''}{plan.name} · {plan.plan.protocol.id}</option>)}</select></label><Pager offset={optionsOffset} total={options?.source_plans.total || 0} loading={optionsLoading} label="方案" onChange={setOptionsOffset}/>{!optionsLoading && !optionsError && !options?.source_plans.items.length && <p className="tw-empty">没有已保存方案。<a href={workspaceHref('evaluation', 'protocols')}>前往评测方案</a>保存后返回。</p>}{sourcePlan && <p className="tw-note">实际请求 {count(sourcePlan.plan.requested_cases)} · 固定分母 {count(sourcePlan.plan.effective_case_denominator)}</p>}</div><div><h4>匹配的当前模型版本</h4>{sourcePlan ? <div className="ce-options" aria-label="批量模型版本">{modelsFor(sourcePlan.plan.protocol.id).map(model => <label className="ce-option" key={model.id}><input type="checkbox" disabled={optionsLoading || !!optionsError} checked={selectedModelIds.includes(model.id)} onChange={event => {setSelectedModelIds(old => event.target.checked ? [...old, model.id] : old.filter(id => id !== model.id)); markDirty()}}/><span>{modelOptionLabel(model)}</span></label>)}{!optionsLoading && !optionsError && !modelsFor(sourcePlan.plan.protocol.id).length && <p className="tw-note">此方案暂无匹配的当前 READY 模型。请完成对应模型准入后刷新。</p>}</div> : <p className="tw-note">先选择方案，再选择匹配模型。</p>}</div></div><div className="tw-actions"><button className="button secondary" disabled={!sourcePlan || !selectedModelIds.length || optionsLoading || !!optionsError} onClick={addMembers}><Plus size={14}/>加入所选成员</button></div>
      {draftSourceId && <p className="tw-note">由历史定义复用。固定版本保持原样；不符合当前条件的成员须显式重选或移除，历史定义不变。</p>}
      {!!invalidMembers.length && <p className="tw-warning" role="alert">{invalidMembers.length} 个历史成员的模型已非当前 READY 或不匹配，须显式重选后才能检查资格。</p>}
      {!draft.length ? <p className="tw-empty">先加入至少两个方案与模型成员。</p> : <div className="ce-members">{draft.slice(editorOffset, editorOffset + memberPageSize).map((item, position) => {const index = editorOffset + position; return <article className="ce-member" key={item.key}><details className="ce-draft-member"><summary><strong>{index + 1}. {item.source.name}</strong><span>{modelOptionLabel(item.model)} · 固定分母 {count(item.source.denominators.effective_case_denominator)}</span><span>{modelEligible(item) ? '展开调整成员' : '当前版本不可用，展开重选'}</span></summary><div className="ce-heading"><h3>{index + 1}. {item.source.name}</h3><button className="icon-button" aria-label={`移除成员 ${index + 1}`} onClick={() => {markDirty(); setDraft(old => old.filter(value => value.key !== item.key))}}><X size={15}/></button></div><label>固定模型版本<select aria-label={`成员 ${index + 1} 模型版本`} value={item.model_id} disabled={optionsLoading || !!optionsError} onChange={event => {const model = modelsFor(item.source.protocol.id).find(model => model.id === event.target.value); if (!model) return; if (draft.some(value => value.key !== item.key && value.plan_id === item.plan_id && value.model_id === model.id)) {setError('该方案与模型成员已存在，请移除重复项。'); return} markDirty(); setDraft(old => old.map(value => value.key === item.key ? {...value, model_id: model.id, model} : value))}}>{!modelEligible(item) && <option value={item.model_id} disabled>{modelOptionLabel(item.model)} · 原固定版本，须重选</option>}{modelsFor(item.source.protocol.id).map(model => <option key={model.id} value={model.id}>{modelOptionLabel(model)}</option>)}</select></label><p className="tw-note">{item.source.protocol.id} · 固定分母 {count(item.source.denominators.effective_case_denominator)}</p><details><summary>采集、种子与执行预算</summary>{item.source_kind && <div className="ce-member-inputs">{(item.source_kind === 'robotwin_native' ? [['candidate_budget', '每配置候选累计上限', 1, 100000], ['wall_seconds', '每配置累计秒数', 10, 2592000], ['candidate_wall_seconds', '单候选秒数', 10, 7200]] as const : [['case_budget', '每种子本次完成案例上限', 1, 2500], ['action_budget', '每种子本次动作预算', 1, 20000000], ['wall_seconds', '每种子本次秒数', 1, 86400]] as const).map(([field, label, min, max]) => <label key={field}>{label}<input aria-label={`成员 ${index + 1} ${label}`} type="number" min={min} max={max} value={item.native_budget?.[field] ?? ''} onChange={event => {markDirty(); setDraft(old => old.map(value => value.key === item.key ? {...value, native_budget: {...value.native_budget, [field]: Number(event.target.value)}} : value))}}/></label>)}</div>}<label className="ce-checkbox"><input type="checkbox" checked={item.capture} onChange={event => {markDirty(); setDraft(old => old.map(value => value.key === item.key ? {...value, capture: event.target.checked} : value))}}/>保存首尾相机图像</label>{referenceProtocols.includes(item.source.protocol.id) && <label>参考评测种子<input aria-label={`成员 ${index + 1} 参考种子`} type="number" min={0} max={2147483647} step={1} placeholder="沿用方案显式种子" value={item.seedText} onChange={event => {markDirty(); setDraft(old => old.map(value => value.key === item.key ? {...value, seedText: event.target.value} : value))}}/></label>}<DenominatorFacts source={item.source}/><p>原固定模型版本：<code>{item.model_id}</code> · 清单 {short(item.model.manifest_sha256)}</p></details></details></article>})}</div>}
      {!!draft.length && <Pager offset={editorOffset} total={draft.length} size={memberPageSize} loading={!!busy} label="编辑成员" onChange={setDraftOffset}/>}
      <div className="tw-actions"><button className="button primary" disabled={!canPreview} onClick={() => go({page: 'new', step: '2'})}>下一步：检查资格</button></div></fieldset>}
      {step === 2 && <><p className="tw-note">检查当前环境与模型资格。未满足条件的成员保留原分母；保存不会启动运行。</p>{!canPreview && <p className="tw-warning">请返回第一步补齐至少两个匹配的当前模型成员。</p>}<div className="tw-actions"><button className="button secondary" disabled={!!busy} onClick={() => go({page: 'new', step: '1'})}>返回方案与模型</button><button className="button primary" disabled={!canPreview || !!busy} onClick={() => void previewDraft()}>检查批量资格</button><button className="button primary" disabled={!preview || !canPreview || !!busy} onClick={() => go({page: 'new', step: '3'})}>下一步：确认保存</button></div>{preview && <div aria-label="批量资格预览"><Status status={preview.status}/>{previewCards}</div>}</>}
      {step === 3 && preview && <fieldset disabled={!!busy}><legend>确认保存固定成员</legend><label>批量名称<input aria-label="批量名称" value={name} maxLength={100} onChange={event => {setName(event.target.value); dirtyRef.current = true; setDirty(true)}}/></label><p>{draft.length} 个成员 · <Status status={preview.status}/></p><p className="tw-note">可保存存在环境阻塞的定义；运行启动前会再次检查。各协议独立评分，不形成混合总分或官方排行榜成绩。</p><div className="tw-actions"><button className="button secondary" onClick={() => go({page: 'new', step: '2'})}>返回检查资格</button><button className="button primary" disabled={!canPreview || !name.trim()} onClick={() => void save()}>保存批量定义</button></div><details><summary>查看将保存的成员</summary>{previewCards}</details></fieldset>}
    </article>}
    {['definition', 'run'].includes(page) && <article className="tw-card" aria-label={page === 'run' ? '批量运行详情' : '批量定义详情'}>
      {definitionLoading && <p role="status">正在读取批量定义…</p>}{definitionError && <p className="tw-error" role="alert">{definitionError}</p>}{runLoading && <p role="status">正在读取批量运行…</p>}{runError && <p className="tw-error" role="alert">{runError}</p>}
      {selectedRecord && <><div className="ce-heading"><div><h3>{selectedRecord.name}</h3><p className="tw-note">{page === 'run' ? '独立批量运行' : '固定批量定义'} · {selectedRecord.members.length} 个成员{selectedRecord.created_at && ` · ${new Date(selectedRecord.created_at).toLocaleString('zh-CN')}`}</p></div>{page === 'run' ? <Status status={selectedRecord.status}/> : <span className="badge status-queued">{selectedDefinition?.archived ? '已归档' : '已保存'}</span>}</div>
      {selectedDefinition?.archived && <p className="tw-warning">定义已归档。历史仍可查看，解除归档后才能新建运行或恢复。</p>}
      <div className="tw-actions">{page === 'run' ? <button className="button secondary" onClick={() => choosePlan(effectivePlanId)}>查看批量定义</button> : <><button className="button primary" disabled={!!busy || definitionLoading || !!definitionError || !!selectedDefinition?.archived || retired} onClick={() => void createRun()}><Plus size={14}/>创建独立运行</button><button className="button secondary" disabled={!!busy} onClick={reuse}><Copy size={14}/>调整成员后另存</button><button className="button secondary" disabled={!!busy || retired} onClick={() => void copy()}>原样复制定义</button></>}</div>
      {executionId && !selectedRecord.members.some(member => member.execution_id === executionId) && <p className="tw-error" role="alert">指定子执行不属于此批量运行，请从下列成员进入。</p>}
      {retired && <p className="tw-warning" role="status">此批量包含已退役的 RoboTwin v2 成员，仅供查看历史记录。请通过 RoboTwin 原生串行 v3 页面创建新任务。</p>}
      <nav className="tw-tabs" aria-label="批量详情区域">{([['run', page === 'run' ? '运行与进度' : '运行记录'], ['members', '成员与结果'], ['identity', '身份与管理']] as const).map(([value, label]) => <button key={value} aria-pressed={area === value} onClick={() => detailGo(value)}>{label}</button>)}</nav>
      {area === 'run' && page === 'definition' && <>{runsError && <p className="tw-error" role="alert">{runsError}</p>}{runsLoading && <p role="status">正在读取运行记录…</p>}<div className="tw-table-scroll"><table className="tw-record-table"><thead><tr><th>创建时间</th><th>成员</th><th>状态</th><th>操作</th></tr></thead><tbody>{runs.items.map(item => <tr key={item.id}><td>{item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : item.name}</td><td>{item.members.length}</td><td><Status status={item.status}/></td><td><button className="text-button" disabled={runsLoading} onClick={() => chooseRun(item.id)}>查看本次运行</button></td></tr>)}</tbody></table></div>{!runsLoading && !runsError && !runs.items.length && <p className="tw-empty">暂无运行。创建独立运行后，核对资格再启动。</p>}<Pager offset={runOffset} total={runs.total} loading={runsLoading || !!busy} label="运行" onChange={offset => go({plan: planId, area: 'run', runOffset: String(offset)})}/></>}
      {area === 'run' && selectedRun && <>{selectedRun.error && <p className="tw-error" role="alert">{selectedRun.error}</p>}{blockers && <p className="tw-warning">存在条件未满足的成员或案例。仅执行可用子项需要明确选择；未执行项仍保留在原分母中。</p>}{(selectedRun.allow_partial || selectedRun.operation?.allow_partial) && <p className="tw-warning">本次已选择部分执行，已完成子项不能视为完整批量成绩。</p>}<div className="tw-actions"><button className="button primary" disabled={unavailable || started || blockers || !runnable} onClick={() => void command('execute')}>启动全部成员</button>{!started && blockers && <button className="button secondary ce-partial" disabled={unavailable || !runnable} onClick={() => void command('execute', true)}>仅执行可用子项</button>}<button className="button secondary" disabled={!!busy || !active(selectedRun.status)} onClick={() => void command('cancel')}>取消批量运行</button><button className="button secondary" disabled={unavailable || !resumable || blockers || !!(selectedRun.operation && !selectedRun.operation.complete && selectedRun.operation.allow_partial)} onClick={() => void command('resume')}>恢复取消／异常案例</button>{resumable && partialResumable && (blockers || selectedRun.operation?.allow_partial) && <button className="button secondary ce-partial" disabled={unavailable} onClick={() => void command('resume', true)}>仅恢复可用子项</button>}</div><p className="tw-note">{active(selectedRun.status) ? '每 5 秒刷新本次运行。' : '当前运行不自动刷新，可点击顶部刷新。'}恢复保留正常结束的结果，仅追加取消或异常案例的尝试。</p><MemberCards members={visibleMembers} startIndex={memberOffset} links/>{memberPager}</>}
      {area === 'members' && <><p className="tw-note">每个成员独立计分；不计算跨成员总分。案例与证据在对应任务详情查看。</p><MemberCards members={visibleMembers} startIndex={memberOffset} executionId={executionId} links={page === 'run'}/>{memberPager}</>}
      {area === 'identity' && <><p className="tw-note">历史记录按保存时的固定身份读取，不替换为当前模型。</p><p>批量定义：<code>{effectivePlanId}</code>{page === 'run' && <> · 运行：<code>{runId}</code></>}</p><div className="tw-actions"><a className="button secondary" href={`/api/composed-evaluations/plans/${encode(effectivePlanId)}/export`} download><Download size={14}/>下载完整定义</a><button className="button secondary" disabled={!!busy || !selectedDefinition || definitionLoading || !!definitionError} onClick={() => void archive()}><Archive size={14}/>{selectedDefinition?.archived ? '解除归档' : '归档定义'}</button></div>{visibleMembers.map((member, index) => <MemberIdentity key={member.member_id || index} member={member}/>)}{memberPager}</>}
      </>}
    </article>}
  </section>
}
