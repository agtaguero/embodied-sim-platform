import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import {currentReadyModels, isSingleArmModel} from './external-models'
import type {ModelOptionIdentity} from './external-models'
import type { Reference } from './ResourceCenter'
import { sameReference } from './generation-navigation'
import type { GenerationNavigation } from './generation-navigation'
import './model-generation-history.css'
import Pagination from './Pagination'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from './workspace-navigation'
import { dataReturnParams, useDataDraft } from './data-workspace-state'

type Options = {models: ModelOptionIdentity[]; instances: {instance: Reference; name: string; task_name: string; max_steps: number; seed_text: string}[]}
type Attempt = {id: string; ordinal: number; run_id: string; run_status: string; status: string; policy_seed: number; outcome?: string; steps?: number; error?: string; asset_version_id?: string}
type Plan = {id: string; created_at?: string; status: string; archived: boolean; reason?: string; request: Record<string, unknown>; conditions: string[]; attempts: Attempt[]; outcomes: Record<string, number>; published_episodes: number; unique_source_families: number; elapsed_seconds: number; reserved_storage_bytes: number; candidate_policy_seeds: number[]; storage_budget_scope: string; reasons?: string[]}
export type RolloutVersion = {id: string; archived: boolean; availability: string; integrity: string; readability: string; task_result: string; notice?: string; descriptor: {files: {path: string; size_bytes: number | null}[]}; rollout_binding?: {report: {outcome: string; steps: number; frames: number; model_id: string; policy_seed: number; snapshot_sha256: string; implementation_sha256: string}}}
const errorMessage = (error: unknown) => error instanceof Error ? error.message : '请求失败'
const names: Record<string, string> = {READY: '已冻结', RUNNING: '采集中', CANCELLING: '停止清理中', CANCELLED: '已停止', COMPLETE: '目标已完成', BUDGET_EXHAUSTED: '预算耗尽', BLOCKED: '需处理', SUCCESS: '任务成功', TASK_FAILURE: '到达时限，任务未成功', EXECUTION_ERROR: '执行异常', PENDING: '等待处理', PUBLISHED: '已发布', DIAGNOSTIC: '仅诊断', queued: '排队', running: '执行', succeeded: '执行完成', failed: '异常', cancelled: '已取消'}
const running = (plan: Plan | null) => !!plan && ['RUNNING', 'CANCELLING'].includes(plan.status)
const mib = (value: number) => `${(value / 1024 ** 2).toFixed(1)} MiB`

export function RolloutStatus({version, onChanged}: {version: RolloutVersion; onChanged: () => void | Promise<void>}) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [frame, setFrame] = useState(0)
  const [preview, setPreview] = useState<{frame: number; agentview_png_base64: string; wrist_png_base64: string} | null>(null)
  useEffect(() => {setFrame(0); setPreview(null); setError('')}, [version.id])
  const showFrame = async (index: number) => {
    setBusy(true); setError('')
    try {setPreview(await api(`/data-asset-versions/${version.id}/rollout-preview?frame=${index}`)); setFrame(index)}
    catch (e) {setError(errorMessage(e))} finally {setBusy(false)}
  }
  const report = version.rollout_binding?.report
  if (!report) return null
  return <section className="registry-section"><h3>真实模型 rollout</h3>
    <p>{names[report.outcome] || report.outcome} · {report.steps} 个动作 / {report.frames} 个观测 · 策略 seed {report.policy_seed}</p>
    <p>文件 {version.availability} · 完整性 {version.integrity} · 格式 {version.readability}</p>
    <p>保存双相机、机器人状态、原始与执行动作、物理判据和 integration state。格式通过不代表成功示范、官方成绩或训练准入。</p>
    {!version.archived && <p><a className="button secondary" href={`/api/data-asset-versions/${version.id}/rollout-download`} download>下载完整数据集 ZIP</a> · 打包时独立核验全部文件，临时副本在下载结束或断开后清理。</p>}
    <div className="generation-actions"><button type="button" className="button secondary" disabled={busy || version.archived} onClick={() => void showFrame(0)}>首帧双相机</button><button type="button" className="button secondary" disabled={busy || version.archived} onClick={() => void showFrame(report.steps)}>末帧双相机</button><label>观测帧编号<input aria-label="Rollout 观测帧编号" type="number" min={0} max={report.steps} value={frame} onChange={e => setFrame(Number(e.target.value))}/></label><button type="button" className="button secondary" disabled={busy || version.archived || !Number.isInteger(frame) || frame < 0 || frame > report.steps} onClick={() => void showFrame(frame)}>预览指定帧</button></div>
    {busy && <p role="status">CPU 文件校验与读回中…</p>}
    {preview && <div><p>第 {preview.frame} / {report.steps} 帧 · 原数组保存模型输入方向；以下展示经 180° 逆转回原生相机方向。</p><div style={{display: 'flex', flexWrap: 'wrap', gap: '1rem'}}><figure><img width={256} height={256} src={`data:image/png;base64,${preview.agentview_png_base64}`} alt={`Rollout 第${preview.frame}帧场景相机`}/><figcaption>场景相机 · 原生显示方向</figcaption></figure><figure><img width={256} height={256} src={`data:image/png;base64,${preview.wrist_png_base64}`} alt={`Rollout 第${preview.frame}帧腕部相机`}/><figcaption>腕部相机 · 原生显示方向</figcaption></figure></div></div>}
    <button type="button" className="button secondary" disabled={busy || version.archived} onClick={() => {setBusy(true); setError(''); void api(`/data-asset-versions/${version.id}/rollout-check`, {method: 'POST'}).then(onChanged).catch(e => setError(errorMessage(e))).finally(() => setBusy(false))}}>{busy ? '独立 CPU 检查中…' : '重新校验与格式读回'}</button>
    {error && <p role="alert" className="generation-error">{error}</p>}
    <details><summary>冻结身份与文件读回</summary><p>模型 {report.model_id}<br/>快照 <code>{report.snapshot_sha256}</code><br/>采集实现 <code>{report.implementation_sha256}</code></p>
      {version.descriptor.files.map(file => <div key={file.path}><a href={`/api/data-asset-versions/${version.id}/rollout-files/${file.path}`} download>{file.path}</a> · {mib(file.size_bytes || 0)}</div>)}
    </details>
  </section>
}

type PlanPage = {items: Plan[]; total: number; page: number; pages: number; page_size: number}
const planStatuses = ['READY', 'RUNNING', 'CANCELLING', 'CANCELLED', 'COMPLETE', 'BUDGET_EXHAUSTED', 'BLOCKED']

function ModelGenerationHistory({revision, selectedId, selectedName, onSelect}: {revision: number; selectedId: string; selectedName?: string; onSelect: (id: string) => void}) {
  const [data, setData] = useState<PlanPage | null>(null), [loading, setLoading] = useState(true), [error, setError] = useState('')
  const [page, setPage] = useState(1), [pageSize, setPageSize] = useState(20), [refresh, setRefresh] = useState(0)
  const [query, setQuery] = useState(''), [search, setSearch] = useState(''), [status, setStatus] = useState(''), [archived, setArchived] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    const params = new URLSearchParams({page: String(page), page_size: String(pageSize)})
    if (search) params.set('q', search)
    if (status) params.set('status', status)
    if (archived) params.set('archived', archived)
    setLoading(true); setError(''); setData(null)
    void api<PlanPage>(`/model-generation/plans?${params}`, {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return
      setData(value)
      if (value.page !== page) setPage(value.page)
    }).catch(reason => {if (!controller.signal.aborted) setError(errorMessage(reason))}).finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [page, pageSize, search, status, archived, revision, refresh])
  return <section className="model-history" aria-label="模型采集计划历史">
    <div className="model-history-heading"><div><h3>模型采集计划历史</h3><p>查询全部已保存计划；筛选和翻页不会更改上方采集配置。</p></div><button type="button" className="text-button" disabled={loading} onClick={() => setRefresh(value => value + 1)}>刷新计划历史</button></div>
    <form className="model-history-filters" onSubmit={event => {event.preventDefault(); setSearch(query.trim()); setPage(1)}}>
      <label>搜索计划名称、ID 或模型 ID<input aria-label="搜索采集计划" value={query} maxLength={200} onChange={event => setQuery(event.target.value)} placeholder="名称、计划或模型 ID"/></label>
      <label>计划状态<select aria-label="采集计划状态" value={status} onChange={event => {setStatus(event.target.value); setPage(1)}}><option value="">全部状态</option>{planStatuses.map(value => <option key={value} value={value}>{names[value]}</option>)}</select></label>
      <label>归档范围<select aria-label="采集计划归档范围" value={archived} onChange={event => {setArchived(event.target.value); setPage(1)}}><option value="">全部计划</option><option value="false">未归档</option><option value="true">已归档</option></select></label>
      <button type="submit" className="button secondary">查询计划</button>
    </form>
    {selectedId && <p className="model-history-selection" role="status">当前查看：{selectedName || selectedId}{selectedName && <small>{selectedId}</small>}{data && !data.items.some(item => item.id === selectedId) && ' · 当前计划不在本页结果中，详情仍保留。'}</p>}
    {loading && <p role="status">正在读取计划历史…</p>}
    {error && <p className="generation-error" role="alert">计划历史读取失败：{error}。<button type="button" className="text-button" onClick={() => setRefresh(value => value + 1)}>重试计划历史</button></p>}
    {data && <>
      {data.items.length ? <div className="generation-table-scroll"><table className="generation-table"><thead><tr><th>计划名称与 ID</th><th>状态</th><th>已发布 / 目标</th><th>创建时间</th></tr></thead><tbody>{data.items.map(item => <tr key={item.id} className={selectedId === item.id ? 'selected' : ''}><td><button type="button" className="generation-task" aria-pressed={selectedId === item.id} onClick={() => onSelect(item.id)}>{String(item.request.name || item.id)}<small>{item.id}</small></button></td><td>{names[item.status] || item.status}<small>{item.archived ? '已归档' : '未归档'}</small></td><td>{item.published_episodes} / {String(item.request.target_episodes)}</td><td>{item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '—'}</td></tr>)}</tbody></table></div> : <p className="generation-empty">没有匹配的采集计划。可调整状态、归档范围或搜索条件。</p>}
      <nav className="model-history-pagination" aria-label="模型采集计划分页"><span aria-live="polite">共 {data.total} 条计划 · 第 {data.page} / {data.pages} 页</span><label>每页计划数<select aria-label="每页计划数" value={pageSize} onChange={event => {setPageSize(Number(event.target.value)); setPage(1)}}>{[20, 50, 100].map(size => <option key={size} value={size}>{size} 条</option>)}</select></label><div className="generation-actions"><button type="button" className="button secondary" disabled={data.page <= 1} onClick={() => setPage(data.page - 1)}>上一页计划</button><button type="button" className="button secondary" disabled={data.page >= data.pages} onClick={() => setPage(data.page + 1)}>下一页计划</button></div></nav>
    </>}
  </section>
}

export default function ModelGenerationPanel({showNotice, navigation = null, refreshToken = 0}: {refreshToken?: number; showNotice: (message: string, error?: boolean) => void; navigation?: GenerationNavigation | null}) {
  const route = useWorkspaceRoute()
  const routePlanId = route.params.get('plan_id') || ''
  const draftKey = `model:${navigation?.entrypoint.kind === 'model_collection' ? navigation.entrypoint.instance_ref?.version_id || navigation.task_id : 'manual'}:`
  const showForm = !routePlanId && ((route.view === 'create' && route.params.get('method') === 'model') || route.params.get('action') === 'new' || (!!navigation && route.params.get('action') !== 'history'))
  const [options, setOptions] = useState<Options | null>(null), [optionsError, setOptionsError] = useState(''), [optionsLoading, setOptionsLoading] = useState(true)
  const [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const [modelId, setModelId] = useDataDraft(draftKey + 'modelId', ''), [instanceId, setInstanceId] = useDataDraft(draftKey + 'instanceId', '')
  const [name, setName] = useDataDraft(draftKey + 'name', '模型采集'), [instruction, setInstruction] = useDataDraft(draftKey + 'instruction', 'Push the cube to the goal marker.'), [locale, setLocale] = useDataDraft(draftKey + 'locale', 'en')
  const [seed, setSeed] = useDataDraft(draftKey + 'seed', 42), [steps, setSteps] = useDataDraft(draftKey + 'steps', 360), [target, setTarget] = useDataDraft(draftKey + 'target', 1), [candidates, setCandidates] = useDataDraft(draftKey + 'candidates', 1)
  const [seconds, setSeconds] = useDataDraft(draftKey + 'seconds', 1800), [attemptSeconds, setAttemptSeconds] = useDataDraft(draftKey + 'attemptSeconds', 600), [storage, setStorage] = useDataDraft(draftKey + 'storage', 2048), [attemptStorage, setAttemptStorage] = useDataDraft(draftKey + 'attemptStorage', 512), [free, setFree] = useDataDraft(draftKey + 'free', 1024), [split, setSplit] = useDataDraft(draftKey + 'split', 'TRAIN')
  const [plan, setPlan] = useState<Plan | null>(null), [preview, setPreview] = useState<{status: string; reasons?: string[]; conditions?: string[]} | null>(null)
  const [selectedPlanId, setSelectedPlanId] = useState(''), [detailLoading, setDetailLoading] = useState(false), [detailError, setDetailError] = useState(''), [pollError, setPollError] = useState('')
  const [optionsRevision, setOptionsRevision] = useState(0), [historyRevision, setHistoryRevision] = useState(0)
  const [detailTab, setDetailTab] = useState('overview'), [attemptPage, setAttemptPage] = useState(1)
  const keys = useRef(new Map<string, string>())
  const requestedInstance = navigation?.entrypoint.kind === 'model_collection' ? navigation.entrypoint.instance_ref : undefined
  const [entryNotice, setEntryNotice] = useState(navigation ? '正在核对指定固定实例…' : '')
  const [savedReference, setSavedReference] = useDataDraft<Reference | null>(draftKey + 'reference', requestedInstance || null)
  const selectedReference = useRef<Reference | null>(savedReference)
  const optionsLoaded = useRef(false), mounted = useRef(true), selectionSequence = useRef(0)
  const detailRequest = useRef<AbortController | null>(null), pollRequest = useRef<AbortController | null>(null)
  useEffect(() => {
    mounted.current = true
    return () => {mounted.current = false; selectionSequence.current++; detailRequest.current?.abort(); pollRequest.current?.abort()}
  }, [])
  useEffect(() => {
    if (!showForm) return
    const controller = new AbortController()
    setOptionsLoading(true); setOptionsError('')
    void api<Options>('/model-generation/options', {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return
      const models = currentReadyModels(value.models).filter(isSingleArmModel)
      setOptions({...value, models}); setPreview(null)
      setModelId(current => models.some(model => model.id === current) ? current : '')
      const previous = selectedReference.current
      const firstRead = !optionsLoaded.current
      const target = previous ? value.instances.find(item => sameReference(item.instance, previous)) : undefined
      optionsLoaded.current = true
      selectedReference.current = target?.instance || null; setSavedReference(selectedReference.current)
      setInstanceId(target?.instance.version_id || '')
      if (firstRead && target && !savedReference) setSteps(Math.min(360, target.max_steps))
      if (!target) setPreview(null)
      if (firstRead && navigation) setEntryNotice(target ? `已定位 ${navigation.task_name} 的固定实例 ${target.instance.version_id}。请选择模型并核对指令；尚未预检或冻结采集计划。` : `无法定位 ${navigation.task_name} 的有效固定实例${requestedInstance ? `（${requestedInstance.version_id}）` : '：目录未提供已保存实例'}。未自动选择其他任务，请先保存并验证此任务的实例。`)
      else if (previous && !target) setEntryNotice(`无法定位原选固定实例 ${previous.version_id}：实例已移除或完整引用发生变化。已清空选择，请重新核对实例；未替换为其他任务。`)
    }).catch(e => {if (!controller.signal.aborted) setOptionsError(errorMessage(e))}).finally(() => {if (!controller.signal.aborted) setOptionsLoading(false)})
    return () => controller.abort()
  }, [optionsRevision, showForm, refreshToken]) // History queries never refresh or reselect configuration inputs.
  const selectPlan = (id: string, known?: Plan, updateRoute = true) => {
    const sequence = ++selectionSequence.current
    detailRequest.current?.abort(); pollRequest.current?.abort()
    if (updateRoute) navigateWorkspace('data', 'model', {...Object.fromEntries(route.params), plan_id: id || undefined, action: undefined})
    setSelectedPlanId(id); setPlan(known || null); setDetailError(''); setPollError(''); setError('')
    setDetailLoading(!!id && !known)
    if (!id || known) return
    const controller = new AbortController(); detailRequest.current = controller
    void api<Plan>(`/model-generation/plans/${encodeURIComponent(id)}`, {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted && sequence === selectionSequence.current) setPlan(value)
    }).catch(e => {if (!controller.signal.aborted && sequence === selectionSequence.current) setDetailError(errorMessage(e))}).finally(() => {
      if (!controller.signal.aborted && sequence === selectionSequence.current) setDetailLoading(false)
    })
  }
  useEffect(() => {selectPlan(routePlanId, undefined, false)}, [routePlanId, refreshToken])
  useEffect(() => {setDetailTab(route.params.get('detail_tab') === 'attempts' ? 'attempts' : 'overview'); setAttemptPage(Math.max(1, Math.trunc(Number(route.params.get('attempt_page'))) || 1))}, [routePlanId])
  useEffect(() => {
    if (!running(plan) || busy) return
    const controller = new AbortController(); pollRequest.current = controller
    const sequence = selectionSequence.current, id = plan!.id
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const next = await api<Plan>(`/model-generation/plans/${encodeURIComponent(id)}`, {signal: controller.signal})
        if (controller.signal.aborted || sequence !== selectionSequence.current) return
        setPlan(next); setPollError('')
        if (running(next)) timer = setTimeout(() => void poll(), 1500)
        else setHistoryRevision(value => value + 1)
      } catch (e) {
        if (!controller.signal.aborted && sequence === selectionSequence.current) {setPollError(errorMessage(e)); timer = setTimeout(() => void poll(), 4000)}
      }
    }
    timer = setTimeout(() => void poll(), 1000)
    return () => {controller.abort(); clearTimeout(timer)}
  }, [plan?.id, plan?.status, busy])
  useEffect(() => {
    if (!navigation) return
    const timer = window.setTimeout(() => document.getElementById('model-generation-entry')?.scrollIntoView({behavior: 'smooth', block: 'start'}), 50)
    return () => window.clearTimeout(timer)
  }, [navigation])
  const selected = options?.instances.find(item => item.instance.version_id === instanceId && selectedReference.current && sameReference(item.instance, selectedReference.current))
  const request = {name, model_id: modelId, instances: selected ? [selected.instance] : [], instruction_text: instruction, instruction_locale: locale, policy_seed: seed, max_steps: steps, capture: true, max_wall_seconds: attemptSeconds, target_episodes: target, max_candidates: candidates, max_total_seconds: seconds, max_storage_bytes: storage * 1024 ** 2, max_attempt_bytes: attemptStorage * 1024 ** 2, minimum_free_bytes: free * 1024 ** 2, split}
  const act = async (callback: () => Promise<void>) => {
    const sequence = selectionSequence.current
    pollRequest.current?.abort(); setBusy(true); setError('')
    try {await callback()} catch (e) {if (mounted.current && sequence === selectionSequence.current) {setError(errorMessage(e)); showNotice(errorMessage(e), true)}} finally {if (mounted.current) setBusy(false)}
  }
  const freeze = async () => {
    if (!selected || !options?.models.some(model => model.id === modelId) || optionsLoading || optionsError) return
    const sequence = selectionSequence.current, body = JSON.stringify(request)
    let key = keys.current.get(body); if (!key) {key = crypto.randomUUID(); keys.current.set(body, key)}
    const created = await api<Plan>('/model-generation/plans', {method: 'POST', headers: {'Idempotency-Key': key}, body})
    if (!mounted.current) return
    setHistoryRevision(value => value + 1)
    if (sequence === selectionSequence.current) selectPlan(created.id, created)
  }
  const operate = async (operation: string) => {
    if (!plan) return
    const sequence = selectionSequence.current, id = plan.id
    const result = await api<Plan>(`/model-generation/plans/${encodeURIComponent(id)}/${operation}`, {method: 'POST'})
    if (!mounted.current) return
    setHistoryRevision(value => value + 1)
    if (sequence === selectionSequence.current) {setPlan(result); setPollError('')}
  }
  return <section id="model-generation-entry" className="section-panel generation-section generation-entry-target">
    <div className="section-heading"><div><h2>真实模型采集</h2><p>从已保存的 Panda 实例启动已验证模型。成功与正常到达时限的失败回合分别发布；异常和取消仅保留诊断。本地串行。</p></div>{showForm && <button className="text-button" disabled={optionsLoading} onClick={() => setOptionsRevision(x => x + 1)}>刷新模型与实例</button>}</div>
    <div className="generation-body">
      <div className="data-workspace-actions"><a className="button secondary" href={workspaceHref('data', 'tasks', {kind: 'model', list_page: route.params.get('list_page') || undefined, q: route.params.get('q') || undefined})}>返回生成任务</a>{showForm ? <a className="text-button" href={workspaceHref('data', 'create')}>重新选择生成方式</a> : <a className="text-button" href={workspaceHref('data', 'model', {action: 'new'})}>配置新的采集计划</a>}</div>
      {showForm && <>
      <p className="data-draft-note">本次页面会话保留配置草稿；切换页面不会继续轮询此页。</p>
      {entryNotice && <p className="generation-entry-notice" role="status">{entryNotice}</p>}
      {optionsLoading && <p role="status">读取可用模型与固定实例…</p>}
      {optionsError && <p role="alert" className="generation-error">模型与实例读取失败：{optionsError}。<button type="button" className="text-button" onClick={() => setOptionsRevision(value => value + 1)}>重试模型与实例</button></p>}
      {options && (!options.models.length || !options.instances.length) && <p>需要一个已验证 READY 模型和已验证的固定 Panda 实例。可先在模型管理及任务实例中完成准备。</p>}
      <form className="generation-form-grid model-collection-form" onChange={() => setPreview(null)} onSubmit={event => {event.preventDefault(); void act(freeze)}}>
        <h3 className="generation-stage-heading">1. 选择模型、任务与指令</h3>
        <label>计划名称<input aria-label="计划名称" value={name} maxLength={120} required onChange={e => setName(e.target.value)}/></label>
        <label>已验证模型<select aria-label="已验证模型" value={modelId} required onChange={e => {setModelId(e.target.value); setPreview(null)}}><option value="">选择模型</option>{options?.models.map(m => <option key={m.id} value={m.id}>{m.name || m.id}</option>)}</select></label>
        <label className="generation-wide">固定任务实例<select aria-label="固定任务实例" value={instanceId} required onChange={e => {const item = options?.instances.find(x => x.instance.version_id === e.target.value); selectedReference.current = item?.instance || null; setSavedReference(selectedReference.current); setInstanceId(item?.instance.version_id || ''); setEntryNotice(''); if (item) setSteps(item.max_steps); setPreview(null)}}><option value="">选择已保存实例</option>{options?.instances.map(i => <option key={i.instance.version_id} value={i.instance.version_id}>{i.task_name} · {i.name} · 物理 seed {i.seed_text}</option>)}</select></label>
        <label className="generation-wide">指令<textarea aria-label="指令" value={instruction} required maxLength={2000} onChange={e => setInstruction(e.target.value)}/></label>
        <label>指令语言<select aria-label="指令语言" value={locale} onChange={e => setLocale(e.target.value)}><option value="en">英语</option><option value="zh">中文</option><option value="und">未指定</option></select></label>
        <h3 className="generation-stage-heading">2. 设置回合目标</h3>
        <label>完整回合目标（包含正常任务失败）<input aria-label="完整回合目标（包含正常任务失败）" type="number" min={1} max={100} required value={target} onChange={e => setTarget(Number(e.target.value))}/></label>
        <label>候选尝试上限<input aria-label="候选尝试上限" type="number" min={target} max={100} required value={candidates} onChange={e => setCandidates(Number(e.target.value))}/></label>
        <label>数据划分<select aria-label="数据划分" value={split} onChange={e => setSplit(e.target.value)}><option>TRAIN</option><option>DEV</option><option>TEST</option></select></label>
        <details className="generation-advanced"><summary>高级执行与存储预算 · 单回合 {steps} 步 / 计划 {seconds} 秒</summary><div className="generation-form-grid">{([
          ['起始策略 seed', seed, setSeed, 0, 2147483547], ['每回合控制步上限', steps, setSteps, 1, selected?.max_steps || 600],
          ['计划累计时间（秒，含模型加载）', seconds, setSeconds, 10, 86400], ['单回合原生时间（秒）', attemptSeconds, setAttemptSeconds, 10, 7200],
          ['累计 rollout 存储（MiB，含独立副本）', storage, setStorage, 2, 65536], ['单候选 rollout（MiB）', attemptStorage, setAttemptStorage, 1, 16384], ['保留空闲存储（MiB）', free, setFree, 0, 1048576],
        ] as const).map(([label, value, setter, min, max]) => <label key={label}>{label}<input aria-label={label} type="number" value={value} min={min} max={max} step={1} required onChange={e => setter(Number(e.target.value))}/></label>)}</div></details>
        <h3 className="generation-stage-heading">3. 预检并冻结计划</h3>
        <div className="generation-wide generation-actions"><button type="button" className="button secondary" disabled={busy || optionsLoading || !!optionsError || !selected || !options?.models.some(model => model.id === modelId)} onClick={() => void act(async () => setPreview(await api('/model-generation/preview', {method: 'POST', body: JSON.stringify(request)})))}>预检冻结条件</button><button className="button" disabled={busy || optionsLoading || !!optionsError || !selected || !options?.models.some(model => model.id === modelId)}>冻结采集计划</button></div>
      </form>
      {preview && <div><p>{preview.status === 'READY' ? '预检通过；冻结后才能开始采集' : '预检未通过'}</p><ul>{(preview.reasons?.length ? preview.reasons : preview.conditions || []).map(text => <li key={text}>{text}</li>)}</ul></div>}
      </>}
      {error && <p role="alert" className="generation-error">{error}</p>}
      {!showForm && <>
      {!selectedPlanId && <ModelGenerationHistory revision={historyRevision + refreshToken} selectedId={selectedPlanId} selectedName={plan ? String(plan.request.name || plan.id) : undefined} onSelect={selectPlan}/>}
      {selectedPlanId && <div className="model-history-detail-heading"><div><h3>采集计划详情</h3><p>{selectedPlanId}</p></div><button type="button" className="text-button" disabled={detailLoading || busy} onClick={() => selectPlan(selectedPlanId)}>刷新当前计划</button></div>}
      {detailLoading && <p role="status">正在读取所选计划详情…</p>}
      {detailError && <p className="generation-error" role="alert">所选计划详情读取失败：{detailError}。<button type="button" className="text-button" onClick={() => selectPlan(selectedPlanId)}>重试计划详情</button></p>}
      {pollError && <p className="generation-error" role="alert">当前计划状态更新失败：{pollError}。已保留上次状态，正在自动重试。<button type="button" className="text-button" onClick={() => selectPlan(selectedPlanId)}>重试读取当前计划</button></p>}
      {plan && <div className="model-history-detail" aria-label="所选采集计划详情"><h3>{String(plan.request.name)} · {names[plan.status] || plan.status}</h3><p><code>{plan.id}</code></p>
        <nav className="generation-view-tabs" aria-label="采集计划详情区域">{[['overview', '进度与操作'], ['attempts', '候选与产物'], ['identity', '冻结条件']].map(([value, label]) => <button type="button" key={value} aria-pressed={detailTab === value} onClick={() => setDetailTab(value)}>{label}</button>)}</nav>
        {detailTab === 'overview' && <>
        <p>已发布 {plan.published_episodes} / {String(plan.request.target_episodes)} · 尝试 {plan.attempts.length} / {String(plan.request.max_candidates)} · 成功 {plan.outcomes.SUCCESS} · 正常失败 {plan.outcomes.TASK_FAILURE} · 异常 {plan.outcomes.EXECUTION_ERROR}</p>
        <p>{plan.unique_source_families} 个物理来源家族 · 累计 {plan.elapsed_seconds.toFixed(1)} 秒 · 已预留 {mib(plan.reserved_storage_bytes)}</p><p>{plan.storage_budget_scope}</p>
        {plan.reason && <p role="status">{plan.reason}</p>}
        <div className="generation-actions">{plan.status === 'READY' && !plan.archived && <button className="button" disabled={busy} onClick={() => void act(() => operate('execute'))}>开始真实模型采集</button>}{running(plan) && <button className="button secondary" disabled={busy} onClick={() => void act(() => operate('cancel'))}>取消并保留诊断</button>}{!running(plan) && !['READY', 'COMPLETE'].includes(plan.status) && !plan.archived && <button className="button secondary" disabled={busy} onClick={() => void act(() => operate('resume'))}>恢复剩余预算</button>}{!running(plan) && !plan.archived && <button className="text-button" disabled={busy} onClick={() => void act(() => operate('archive'))}>归档计划</button>}</div>
        </>}
        {detailTab === 'identity' && <div className="generation-detail-region"><h4>冻结条件与候选策略 seed</h4><pre>{JSON.stringify(plan.request, null, 2)}</pre><p>{plan.candidate_policy_seeds.join('、')}</p><ul>{plan.conditions.map(text => <li key={text}>{text}</li>)}</ul></div>}
        {detailTab === 'attempts' && <>
        <div className="generation-table-scroll"><table className="generation-table"><thead><tr><th>候选 / 策略 seed</th><th>执行 / 结果</th><th>回合 / 数据资产</th></tr></thead><tbody>{plan.attempts.slice((Math.min(attemptPage, Math.max(1, Math.ceil(plan.attempts.length / 20))) - 1) * 20, Math.min(attemptPage, Math.max(1, Math.ceil(plan.attempts.length / 20))) * 20).map(item => <tr key={item.id}><td>#{item.ordinal + 1} / {item.policy_seed}<small>{item.run_id}</small></td><td>{names[item.run_status] || item.run_status} · {names[item.status] || item.status}<br/>{names[item.outcome || ''] || item.outcome}{item.error && <p>{item.error}</p>}</td><td>{item.steps !== undefined && `${item.steps} 步`}{item.asset_version_id && <button className="text-button" onClick={() => navigateWorkspace('data', 'versions', {...dataReturnParams({...route, params: new URLSearchParams({...Object.fromEntries(route.params), detail_tab: 'attempts', attempt_page: String(attemptPage)})}), version_id: item.asset_version_id})}>查看发布文件与读回</button>}</td></tr>)}</tbody></table></div>
        {!plan.attempts.length && <p>尚无候选尝试或发布产物。</p>}<Pagination page={Math.min(attemptPage, Math.max(1, Math.ceil(plan.attempts.length / 20)))} total={plan.attempts.length} pageSize={20} onPageChange={setAttemptPage}/>
        </>}
      </div>}
      </>}
    </div>
  </section>
}
