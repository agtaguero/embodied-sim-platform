import { useEffect, useMemo, useRef, useState } from 'react'
import { CheckCircle2, Database, Download, FlaskConical, LoaderCircle, Pause, Play, RefreshCw, Square, Upload, XCircle } from 'lucide-react'
import { api } from './api'
import Pagination from './Pagination'
import { usePolledResource } from './usePolledResource'
import { DatasetOperations, DatasetRetention } from './DatasetOperations'
import './generation.css'
import ModelGenerationPanel from './ModelGenerationPanel'
import GenerationCapabilitiesPanel from './GenerationCapabilitiesPanel'
import GenerationBatchWorkbench from './GenerationBatchWorkbench'
import type { GenerationDestination, GenerationNavigation } from './generation-navigation'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from './workspace-navigation'
import { DataReturnLink, useDataDraft } from './data-workspace-state'
import './data-workspace.css'

type Recipe = {id: string; name: string; benchmark_id: string; task_id: string; backend_id: string; method: string; robot_id: string | string[]; control_mode: string; description: string; available: boolean; reason: string; validation_status: string; sampling_preset: string; source_episode_count?: number; source_kind?: 'dataset'|'official'; validation_accepted_episodes?: number; validation_target_episodes?: number; validation_quantity_shortfall?: boolean; validation_note?: string}
type Coverage = {benchmark_id: string; total_tasks: number; implemented_script_tasks: number; validated_script_tasks: number; implemented_policy_tasks: number; validated_policy_tasks: number; validated_augmentation_tasks: number; implemented_source_replay_tasks: number; validated_source_replay_tasks: number; remaining_reason: string}
type CatalogStatus = {state: 'loading'|'ready'|'error'; checked_at: string | null; error: string | null; refreshing: boolean; cached?: boolean; stale?: boolean}
type Catalog = {items: Recipe[]; coverage: Coverage[]; catalog_status: CatalogStatus}
const catalogPending = (value: Catalog) => value.catalog_status.state === 'loading' || value.catalog_status.refreshing
type GenerationRequest = {recipe_id: string; target_episodes: number; max_candidates: number; max_wall_seconds: number; max_steps: number; seed: number; max_bytes: number; split: 'TRAIN'|'DEV'; source_dataset_id?: string}
type Plan = {id: string; status: 'READY'|'BLOCKED'; reasons: string[]; request: GenerationRequest; recipe: Recipe; sha256: string}
type Job = {id: string; plan_id: string; recipe_id: string; status: string; created_at: string; requested_episodes: number; accepted_episodes: number; rejected_candidates: number; attempted_candidates: number; dataset_id?: string; error?: string; stopped_reason?: string}
type Episode = {id?: string; episode_id?: string; candidate_id?: string; T?: number; steps?: number; metadata?: Record<string, unknown>}
type Dataset = {native_success_verified?: boolean; format_verified?: boolean; id: string; status: string; task_id: string; recipe_id?: string; accepted_episodes: number; target_episodes: number; created_at: string; size_bytes: number; split: string; episodes: Episode[]; source_dataset_ids?: string[]; provenance?: Record<string, unknown>; execution?: Record<string, unknown>}
type EpisodeDetail = {frames: number; image_keys: string[]; fields: Record<string, {shape: number[]; dtype: string}>; metadata?: Record<string, unknown>}
const labels: Record<string, string> = {queued: '排队中', running: '生成中', succeeded: '已完成', partial: '部分完成', failed: '失败', cancelled: '已取消', interrupted: '已中断', READY: '可用', PARTIAL: '部分完成', REJECTED: '未通过'}
const active = (status: string) => status === 'queued' || status === 'running'
const failure = (error: unknown) => error instanceof Error ? error.message : '请求失败'
const date = (value: string) => new Date(value).toLocaleString('zh-CN', {month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'})
const bytes = (value: number) => `${((value || 0) / 1024 ** 2).toFixed(1)} MiB`

export default function GenerationCenter({view, refreshToken, showNotice, navigation, onOpenDestination}: {view: 'generations'|'datasets'; refreshToken: number; showNotice: (text: string, error?: boolean) => void; navigation: GenerationNavigation | null; onOpenDestination: (target: GenerationDestination) => void}) {
  const route = useWorkspaceRoute()
  const page = route.section === 'data' ? route.view : view === 'datasets' ? 'datasets' : 'routes'
  const jobId = route.params.get('job_id') || ''
  const datasetId = route.params.get('dataset_id') || ''
  const listPage = Math.max(1, Math.trunc(Number(route.params.get('list_page'))) || 1), pageSize = 10
  const changeListPage = (value: number) => navigateWorkspace('data', page, {...Object.fromEntries(route.params), list_page: String(value)})
  const closeJob = () => navigateWorkspace('data', 'jobs', {...Object.fromEntries(route.params), job_id: undefined})
  const closeDataset = () => navigateWorkspace('data', 'datasets', {...Object.fromEntries(route.params), dataset_id: undefined, return_view: undefined, return_id: undefined})
  const [selected, setSelected] = useState<Job | null>(null)
  const [selectionError, setSelectionError] = useState('')
  const openDataset = (id: string, returnView = page, returnId = jobId || route.params.get('batch_id') || '') => navigateWorkspace('data', 'datasets', {dataset_id: id, return_view: returnView, return_id: returnId, list_page: page === 'datasets' ? route.params.get('list_page') || undefined : undefined})
  const [logs, setLogs] = useState<{time: string; level: string; message: string}[]>([])
  const [logError, setLogError] = useState('')
  const [revision, setRevision] = useState(0)
  const [importing, setImporting] = useState(false)
  const refresh = () => setRevision(value => value + 1)
  const catalog = usePolledResource<Catalog>('/generation-recipes?background=true', {
    enabled: page === 'recipes', intervalMs: 2000, refreshToken, pollWhile: catalogPending,
  })
  const jobResource = usePolledResource<{items: Job[]}>('/generations', {
    enabled: page === 'jobs' && !jobId, intervalMs: 4000, refreshToken: refreshToken + revision,
  })
  const datasetResource = usePolledResource<{items: Dataset[]}>('/datasets', {
    enabled: page === 'recipes' || (page === 'datasets' && !datasetId), intervalMs: 4000, refreshToken: refreshToken + revision,
  })
  const recipes = catalog.data?.items || []
  const jobs = jobResource.data?.items || []
  const datasets = datasetResource.data?.items || []
  const totalItems = page === 'jobs' ? jobs.length : datasets.length
  const effectivePage = Math.min(listPage, Math.max(1, Math.ceil(totalItems / pageSize)))
  const visibleJobs = jobs.slice((effectivePage - 1) * pageSize, effectivePage * pageSize)
  const visibleDatasets = datasets.slice((effectivePage - 1) * pageSize, effectivePage * pageSize)
  const checkingCatalog = catalog.loading || (!catalog.error && !!(catalog.data && catalogPending(catalog.data)))
  const catalogError = catalog.error || catalog.data?.catalog_status.error || ''
  useEffect(() => {
    if (jobResource.data) setSelected(previous => previous ? jobResource.data!.items.find(job => job.id === previous.id) || previous : null)
  }, [jobResource.data])

  useEffect(() => {
    setSelected(null); setSelectionError('')
    if (page !== 'jobs' || !jobId) return
    const controller = new AbortController(); let timer = 0
    const poll = async () => {
      try {
        const value = await api<Job>(`/generations/${encodeURIComponent(jobId)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        setSelected(value); setSelectionError('')
        if (active(value.status)) timer = window.setTimeout(() => void poll(), 4000)
      } catch (error) {
        if (!controller.signal.aborted) {setSelectionError(failure(error)); timer = window.setTimeout(() => void poll(), 4000)}
      }
    }
    void poll()
    return () => {controller.abort(); window.clearTimeout(timer)}
  }, [jobId, page, revision])

  const selectedId = selected?.id
  const selectedStatus = selected?.status
  useEffect(() => {
    setLogs([]); setLogError('')
    if (!selectedId || page !== 'jobs') return
    let disposed = false, timer = 0, cursor = 0
    const controller = new AbortController()
    const poll = async () => {
      try {
        const result = await api<{lines: {time: string; level: string; message: string}[]; cursor: number}>(`/generations/${encodeURIComponent(selectedId)}/logs?cursor=${cursor}`, {signal: controller.signal})
        if (disposed) return
        cursor = result.cursor
        setLogError('')
        setLogs(previous => [...previous, ...result.lines].slice(-500))
      } catch (err) {if (!disposed) setLogError(failure(err))}
      if (!disposed && active(selectedStatus || '')) timer = window.setTimeout(() => void poll(), 2000)
    }
    void poll()
    return () => {disposed = true; controller.abort(); window.clearTimeout(timer)}
  }, [selectedId, selectedStatus, page])

  const operate = async (job: Job, operation: 'cancel'|'retry') => {
    try {const result = await api<Job>(`/generations/${encodeURIComponent(job.id)}/${operation}`, {method: 'POST'}); setSelected(result); refresh(); showNotice(operation === 'cancel' ? '已请求停止生成，完整数据会保留' : '已提交候选重试')} catch (err) {showNotice(failure(err), true)}
  }
  const importFile = async (file?: File) => {
    if (!file) return
    if (file.size > 512 * 1024 ** 2) {showNotice('导入 ZIP 不能超过 512 MiB，请拆分为较小的数据集版本', true); return}
    setImporting(true)
    try {
      const response = await fetch('/api/datasets/import', {method: 'POST', headers: {'Content-Type': 'application/zip'}, body: file})
      const result = await response.json()
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : '示范数据校验失败')
      openDataset(result.id, 'import'); refresh(); showNotice('示范数据已导入并通过格式校验；原生成功尚未重放验证')
    } catch (err) {showNotice(failure(err), true)} finally {setImporting(false)}
  }
  return <div className="generation-center data-workspace">
    <DataReturnLink/>
    {page === 'routes' && <GenerationCapabilitiesPanel refreshToken={refreshToken} onOpen={onOpenDestination}/>}
    {page === 'batches' && <GenerationBatchWorkbench showNotice={showNotice} onOpenDataset={id => openDataset(id)}/>}
    {page === 'model' && <ModelGenerationPanel key={navigation?.entrypoint.kind === 'model_collection' ? navigation.requestId : 'model'} navigation={navigation?.entrypoint.kind === 'model_collection' ? navigation : null} showNotice={showNotice}/>}
    {page === 'recipes' && <>
      <p className="data-draft-note">配置草稿在本次页面会话内保留；离开此页会停止目录轮询。</p>
      {datasetResource.error && <ResourceError text={`源数据集读取失败：${datasetResource.error}`} onRetry={() => void datasetResource.refresh()}/>}
      <GenerationForm key={navigation?.entrypoint.kind === 'recipe' ? navigation.requestId : 'recipe'} navigation={navigation?.entrypoint.kind === 'recipe' ? navigation : null} recipes={recipes} datasets={datasets} checking={checkingCatalog} catalogError={catalogError} historical={!!(catalog.data?.catalog_status.cached || catalog.data?.catalog_status.stale)} checkedAt={catalog.data?.catalog_status.checked_at || null} refreshing={catalog.refreshing || checkingCatalog} onRefresh={() => void catalog.refresh('/generation-recipes?background=true&refresh=true')} onCreated={job => {setSelected(job); refresh(); navigateWorkspace('data', 'jobs', {job_id: job.id})}} showNotice={showNotice}/>
    </>}
    {page === 'jobs' && <>
      {!jobId && <section className="section-panel generation-section">
        <div className="section-heading"><div><h2>生成作业 <span className="count-badge">{jobs.length}</span></h2><p>目标数量、实际产出与失败候选分别记录。</p></div><button className="text-button" onClick={refresh}><RefreshCw size={14}/>刷新</button></div>
        {jobResource.loading && <p className="generation-empty" role="status">正在读取生成作业…</p>}
        {jobResource.error && <ResourceError text={`作业读取失败：${jobResource.error}`} onRetry={() => void jobResource.refresh()}/>}
        <div className="generation-table-scroll"><table className="generation-table"><thead><tr><th>任务／配方</th><th>状态</th><th>合格／目标</th><th>尝试／拒绝</th><th>创建时间</th><th>操作</th></tr></thead><tbody>{visibleJobs.map(job => <tr key={job.id} className={selectedId === job.id ? 'selected' : ''}>
          <td><button className="generation-task" onClick={() => navigateWorkspace('data', 'jobs', {...Object.fromEntries(route.params), job_id: job.id})}>{recipes.find(recipe => recipe.id === job.recipe_id)?.name || job.recipe_id}<small>{job.id}</small></button></td><td>{labels[job.status] || job.status}</td><td>{job.accepted_episodes || 0} / {job.requested_episodes}</td><td>{job.attempted_candidates || 0} / {job.rejected_candidates || 0}</td><td>{date(job.created_at)}</td><td><div className="generation-actions">{active(job.status) ? <button className="text-button" onClick={() => void operate(job, 'cancel')}><Square size={13}/>停止</button> : ['partial', 'failed', 'interrupted', 'cancelled'].includes(job.status) && <button className="text-button" onClick={() => void operate(job, 'retry')}>重试</button>}{job.dataset_id && <button className="text-button" onClick={() => openDataset(job.dataset_id!, 'jobs', job.id)}>查看数据</button>}</div></td>
        </tr>)}</tbody></table>{!jobs.length && !jobResource.loading && !jobResource.error && <p className="generation-empty">还没有生成作业。选择已验证配方，创建第一批数据。</p>}</div>
        <Pagination page={effectivePage} total={jobs.length} pageSize={pageSize} onPageChange={changeListPage}/>
      </section>}
      {jobId && <button className="button secondary" onClick={closeJob}>返回生成记录</button>}
      {jobId && !selected && !selectionError && <p role="status">正在读取指定作业…</p>}
      {selectionError && <ResourceError text={`指定作业读取失败：${selectionError}`} onRetry={refresh}/>}
      {selected?.id === jobId && <section className="section-panel generation-section"><div className="section-heading"><div><h2>作业详情 · {labels[selected.status] || selected.status}</h2><p>{selected.id}</p></div><button className="text-button" onClick={closeJob}>返回记录</button></div><div className="generation-body">
        <progress max={selected.requested_episodes} value={selected.accepted_episodes || 0} aria-label="合格轨迹产出进度"/>
        {selected.error && <p className="generation-error" role="alert">{selected.error}</p>}{selected.stopped_reason && <p>停止原因：{selected.stopped_reason}</p>}
        {logError && <p className="generation-error" role="alert">{logError}</p>}
        <pre className="generation-logs" aria-label="生成日志">{logs.length ? logs.map(line => `[${line.time}] ${line.message}`).join('\n') : '等待作业日志…'}</pre>
      </div></section>}

    </>}
    {page === 'import' && <section id="dataset-import-entry" className="section-panel generation-section generation-entry-target"><div className="section-heading"><div><h2>导入示范数据</h2><p>上传符合平台格式的 ZIP；导入不会执行模型或验证原生任务成功。</p></div></div><div className="generation-body">
      {navigation?.entrypoint.kind === 'dataset_import' && <p className="generation-entry-notice" role="status">来自四路线索引：{navigation.benchmark_id} / {navigation.task_name}。实际任务与 profile 由数据包内容独立校验，尚未绑定或确认与此任务兼容。</p>}
      <p>单个 ZIP 最大 512 MiB。选择文件后才提交导入，完成后进入该数据集的回放与导出页。</p>
      <label className="button secondary generation-upload">{importing ? <LoaderCircle size={14} className="spin"/> : <Upload size={14}/>}选择 ZIP 并导入<input type="file" accept=".zip,application/zip" disabled={importing} onChange={event => {void importFile(event.target.files?.[0]); event.target.value = ''}}/></label>
    </div></section>}
    {page === 'datasets' && !datasetId && <section className="section-panel generation-section"><div className="section-heading"><div><h2><Database size={18}/>数据集回放与导出</h2><p>选择明确的数据集版本查看轨迹；已发布数据独立保留。</p></div><a className="button secondary" href={workspaceHref('data', 'import')}>导入数据</a></div>
      {datasetResource.error && <ResourceError text={`数据集读取失败：${datasetResource.error}`} onRetry={() => void datasetResource.refresh()}/>}
      {datasetResource.loading && <p className="generation-empty" role="status">正在读取数据集…</p>}
      <div className="generation-table-scroll"><table className="generation-table"><thead><tr><th>任务／版本</th><th>状态</th><th>轨迹数</th><th>划分</th><th>体积</th><th>操作</th></tr></thead><tbody>{visibleDatasets.map(dataset => <tr key={dataset.id}><td><button className="generation-task" onClick={() => openDataset(dataset.id)}>{dataset.task_id}<small>{dataset.id}</small></button></td><td>{labels[dataset.status] || dataset.status}<small className="generation-validation">{dataset.native_success_verified ? '原生成功已验证' : '导入示范 · 仅格式已核验'}</small></td><td>{dataset.accepted_episodes}</td><td>{dataset.split}</td><td>{bytes(dataset.size_bytes)}</td><td><a className="text-button" href={`/api/datasets/${encodeURIComponent(dataset.id)}/download`}><Download size={13}/>下载</a></td></tr>)}</tbody></table>{!datasets.length && !datasetResource.loading && !datasetResource.error && <p className="generation-empty">生成成功或导入示范后，数据集版本会显示在这里。</p>}</div>
      <Pagination page={effectivePage} total={datasets.length} pageSize={pageSize} onPageChange={changeListPage}/>
      <DatasetRetention key={revision} onSelect={id => openDataset(id)}/>
    </section>}
    {page === 'datasets' && datasetId && <DatasetDetail key={datasetId} id={datasetId} onClose={closeDataset} onDeleted={() => {closeDataset(); refresh(); showNotice('已删除该已发布版本，源家族账本与作业记录继续保留')}}/>}
  </div>
}

function ResourceError({text, onRetry}: {text: string; onRetry: () => void}) {
  return <div className="alert error" role="alert"><XCircle size={18}/><span>{text}</span><button className="text-button" onClick={onRetry}>重试</button></div>
}

function GenerationForm({recipes, datasets, checking, catalogError, historical, checkedAt, refreshing, onRefresh, onCreated, showNotice, navigation}: {navigation: GenerationNavigation | null; recipes: Recipe[]; datasets: Dataset[]; checking: boolean; catalogError: string; historical?: boolean; checkedAt: string | null; refreshing: boolean; onRefresh: () => void; onCreated: (job: Job) => void; showNotice: (text: string, error?: boolean) => void}) {
  const draftKey = `recipe:${navigation?.entrypoint.kind === 'recipe' ? navigation.entrypoint.recipe_id : 'manual'}:`
  const [benchmark, setBenchmark] = useDataDraft(draftKey + 'benchmark', navigation?.benchmark_id || 'maniskill')
  const [entryNotice, setEntryNotice] = useState(navigation ? '正在核对指定配方…' : '')
  const entryApplied = useRef(false)
  const [method, setMethod] = useDataDraft(draftKey + 'method', 'SCRIPT_PLANNER')
  const [recipeId, setRecipeId] = useDataDraft(draftKey + 'recipeId', '')
  const [source, setSource] = useDataDraft(draftKey + 'source', '')
  const [target, setTarget] = useDataDraft(draftKey + 'target', 20)
  const [candidates, setCandidates] = useDataDraft(draftKey + 'candidates', 100)
  const [seconds, setSeconds] = useDataDraft(draftKey + 'seconds', 1800)
  const [steps, setSteps] = useDataDraft(draftKey + 'steps', 1000)
  const [seed, setSeed] = useDataDraft(draftKey + 'seed', 42)
  const [capacity, setCapacity] = useDataDraft(draftKey + 'capacity', 1024)
  const [split, setSplit] = useDataDraft<'TRAIN'|'DEV'>(draftKey + 'split', 'TRAIN')
  const [plan, setPlan] = useState<Plan | null>(null)
  const [busy, setBusy] = useState(false)
  const choices = useMemo(() => recipes.filter(recipe => recipe.benchmark_id === benchmark && recipe.method === method), [recipes, benchmark, method])
  const recipe = choices.find(item => item.id === recipeId)
  const quantityShortfall = recipe?.validation_status === 'validated_partial' || recipe?.validation_quantity_shortfall === true
  const quantityNote = recipe?.validation_note || (recipe?.validation_accepted_episodes !== undefined && recipe?.validation_target_episodes !== undefined
    ? `已验证 ${recipe.validation_accepted_episodes} / ${recipe.validation_target_episodes} 条成功轨迹，数量目标未达成。`
    : '已有合格成功轨迹，数量目标尚未达成。')
  const officialMimicGen = method === 'DEMO_AUGMENT' && [
    'PickPlaceCounterToSink', 'OpenDrawer', 'CloseDrawer',
    'CloseFridgeDrawer', 'OpenFridgeDrawer', 'SlideDishwasherRack',
    'SlideOvenRack', 'SlideToasterOvenRack',
    'OpenOven', 'CloseOven',
    'OpenToasterOvenDoor', 'CloseToasterOvenDoor',
    'OpenDishwasher', 'CloseDishwasher',
    'OpenMicrowave', 'CloseMicrowave',
    'OpenStandMixerHead', 'CloseStandMixerHead',
    'OpenElectricKettleLid', 'CloseElectricKettleLid',
    'TurnOnElectricKettle',
    'TurnOnSinkFaucet', 'TurnOffSinkFaucet',
    'AdjustWaterTemperature', 'TurnSinkSpout', 'TurnOnToaster',
    'AdjustToasterOvenTemperature', 'TurnOnToasterOven',
    'TurnOnMicrowave', 'TurnOffMicrowave',
    'TurnOnStove', 'TurnOffStove',
    'PreheatOven',
    'OpenBlenderLid', 'CloseBlenderLid', 'TurnOnBlender',
    'CoffeeServeMug', 'CoffeeSetupMug', 'StartCoffeeMachine',
    'CloseCabinet', 'CloseFridge', 'OpenCabinet', 'OpenFridge',
  ].some(task => recipe?.id === `robocasa.${task}.mimicgen.v1`) && recipe?.source_kind === 'official'
  const requiresSource = (method === 'DEMO_AUGMENT' && !officialMimicGen) || (method === 'SOURCE_REPLAY' && recipe?.source_kind === 'dataset')
  const sourceCount = recipe?.source_kind === 'dataset' ? datasets.find(item => item.id === source)?.accepted_episodes || 0 : recipe?.source_episode_count || 0
  useEffect(() => {
    if (navigation?.entrypoint.kind !== 'recipe' || entryApplied.current) return
    const id = navigation.entrypoint.recipe_id
    const targetRecipe = recipes.find(item => item.id === id && item.task_id === navigation.task_id && item.benchmark_id === navigation.benchmark_id)
    if (!targetRecipe && checking) return
    entryApplied.current = true
    setPlan(null); setRecipeId(targetRecipe?.id || '')
    setBenchmark(targetRecipe?.benchmark_id || navigation.benchmark_id); setMethod(targetRecipe?.method || '')
    setEntryNotice(targetRecipe ? `已定位 ${navigation.task_name} 的配方 ${id}。请核对预算与源示范；尚未预检或创建作业。` : `无法定位指定配方 ${id}，或其任务归属已变化。已清空选择，请刷新目录或手动选择；未替换为其他配方。`)
  }, [navigation, recipes, checking])
  useEffect(() => {
    if (!navigation) return
    const timer = window.setTimeout(() => document.getElementById('generation-recipe-entry')?.scrollIntoView({behavior: 'smooth', block: 'start'}), 50)
    return () => window.clearTimeout(timer)
  }, [navigation])
  useEffect(() => {setPlan(null)}, [benchmark, method, recipeId, source, target, candidates, seconds, steps, seed, capacity, split])
  useEffect(() => {const parent = datasets.find(item => item.id === source); if (requiresSource && parent && ['TRAIN', 'DEV'].includes(parent.split)) setSplit(parent.split as 'TRAIN'|'DEV')}, [source, requiresSource, datasets])
  useEffect(() => {const count = sourceCount; if (method === 'SOURCE_REPLAY' && count) {setCandidates(value => Math.min(value, count)); setTarget(value => Math.min(value, count))}}, [method, recipeId, sourceCount])
  const sources = datasets.filter(dataset => dataset.status === 'READY' && dataset.task_id === recipe?.task_id && dataset.split !== 'TEST')
  const valid = recipe?.available && [target, candidates, seconds, steps, seed].every(Number.isInteger) && target >= 1 && target <= 1000 && candidates >= target && candidates <= (method === 'SOURCE_REPLAY' ? sourceCount : 10000) && seconds >= 10 && seconds <= 86400 && steps >= 1 && steps <= 200000 && capacity >= 1 && capacity <= 8192 && seed >= 0 && seed <= 2147483647 && (!requiresSource || sources.some(dataset => dataset.id === source))
  const check = async () => {
    if (!valid) return
    setBusy(true); setPlan(null)
    const request: GenerationRequest = {recipe_id: recipeId, target_episodes: target, max_candidates: candidates, max_wall_seconds: seconds, max_steps: steps, seed, max_bytes: Math.round(capacity * 1024 ** 2), split, ...(requiresSource ? {source_dataset_id: source} : {})}
    try {setPlan(await api<Plan>('/generation-plans', {method: 'POST', body: JSON.stringify(request)}))} catch (err) {showNotice(failure(err), true)} finally {setBusy(false)}
  }
  const refreshRecipes = () => {if (navigation && entryNotice) entryApplied.current = false; onRefresh()}
  const start = async () => {
    if (!plan || plan.status !== 'READY') return
    setBusy(true)
    try {const job = await api<Job>('/generations', {method: 'POST', headers: {'Idempotency-Key': plan.id}, body: JSON.stringify({plan_id: plan.id})}); onCreated(job); setPlan(null); showNotice('生成作业已提交')} catch (err) {showNotice(failure(err), true)} finally {setBusy(false)}
  }
  return <section id="generation-recipe-entry" className="section-panel generation-entry-target"><div className="section-heading"><div><h2><FlaskConical size={18}/>创建数据合成</h2><p>选择生成方法和已验证后端，再设置目标与预算。</p></div><button className="text-button" disabled={refreshing} onClick={refreshRecipes}><RefreshCw size={14} className={refreshing ? 'spin' : ''}/>刷新配方</button></div><div className="generation-body">
    {entryNotice && <p className="generation-entry-notice" role="status">{entryNotice}</p>}
    <p role="status">{checking ? checkedAt ? '正在后台更新配方，当前展示上次检查结果。' : '正在检查本机配方，作业和数据集可先查看。' : checkedAt ? `${historical ? '历史展示快照，上次检查' : '配方检查时间'}：${date(checkedAt)}。` : '配方尚未完成检查。'}{checkedAt && checking && ` 上次检查：${date(checkedAt)}。`} 冻结计划和执行前会再次核验。</p>
    {catalogError && <ResourceError text={`配方检查失败：${catalogError}`} onRetry={refreshRecipes}/>}
    <div className="generation-form-grid">
      <label>任务目录<select value={benchmark} disabled={busy} onChange={event => {setBenchmark(event.target.value); setRecipeId(''); setEntryNotice('')}}>{navigation && <option value="">选择任务目录</option>}{navigation && !['maniskill', 'robotwin', 'portable', 'robocasa', 'libero', 'simpler'].includes(navigation.benchmark_id) && <option value={navigation.benchmark_id}>{navigation.benchmark_id}</option>}{['maniskill', 'robotwin', 'portable', 'robocasa', 'libero', 'simpler'].map(name => <option key={name} value={name}>{name === 'portable' ? '同任务多引擎' : name}</option>)}</select></label>
      <label>生成方法<select value={method} disabled={busy} onChange={event => {setMethod(event.target.value); setRecipeId(''); setEntryNotice('')}}>{navigation && <option value="">选择生成方法</option>}<option value="SCRIPT_PLANNER">脚本／运动规划</option><option value="POLICY_ROLLOUT">专家策略（含 PPO）</option><option value="DEMO_AUGMENT">示范扩增</option><option value="SOURCE_REPLAY">示范重放</option></select></label>
      <label className="generation-wide">任务与后端配方<select value={recipeId} disabled={busy || !choices.length} onChange={event => {setRecipeId(event.target.value); setEntryNotice('')}}>{choices.length > 0 && <option value="">明确选择此目录的配方</option>}{!choices.length && <option value="">{checking ? '正在检查配方…' : catalogError ? '配方检查暂不可用' : '该目录尚无此方法的生成配方'}</option>}{choices.map(item => <option key={item.id} value={item.id}>{item.name} · {item.backend_id}{!item.available ? '（待就绪）' : ''}</option>)}</select></label>
      {requiresSource && <label className="generation-wide">源示范数据集<select value={source} disabled={busy} onChange={event => setSource(event.target.value)}><option value="">选择同任务的合格源示范…</option>{sources.map(dataset => <option key={dataset.id} value={dataset.id}>{dataset.id} · {dataset.accepted_episodes} 条 · {dataset.split}</option>)}</select></label>}
      {officialMimicGen && <p className="generation-wide">使用配方固定的 {sourceCount} 条官方源示范，通过官方 MimicGen 生成新场景轨迹。整个源池及其原示范始终保持同一 TRAIN/DEV 划分。</p>}
      {method === 'SOURCE_REPLAY' && <p className="generation-wide">{recipe?.source_kind === 'dataset' ? '所选数据集' : '官方源'}包含 {sourceCount} 条示范。种子决定源轨迹的选择起点；候选不重复，场景不扩增。同一源轨迹始终保持同一数据划分。</p>}
      <label>目标合格轨迹<input type="number" min={1} max={1000} value={target} disabled={busy} onChange={event => setTarget(Number(event.target.value))}/></label>
      <label>最多尝试候选<input type="number" min={target} max={method === 'SOURCE_REPLAY' ? sourceCount : 10000} value={candidates} disabled={busy} onChange={event => setCandidates(Number(event.target.value))}/></label>
      <label>时间预算（秒）<input type="number" min={10} max={86400} value={seconds} disabled={busy} onChange={event => setSeconds(Number(event.target.value))}/></label>
      <label>每条轨迹最多控制步<input type="number" min={1} max={200000} value={steps} disabled={busy} onChange={event => setSteps(Number(event.target.value))}/></label>
      <label>随机种子<input type="number" min={0} max={2147483647} value={seed} disabled={busy} onChange={event => setSeed(Number(event.target.value))}/></label>
      <label>数据容量预算（MiB）<input type="number" min={1} max={8192} value={capacity} disabled={busy} onChange={event => setCapacity(Number(event.target.value))}/></label>
      <label>数据划分<select value={split} disabled={busy || requiresSource} onChange={event => setSplit(event.target.value as 'TRAIN'|'DEV')}><option value="TRAIN">TRAIN · 训练</option><option value="DEV">DEV · 开发验证</option></select><small>{requiresSource ? '派生数据继承源示范的划分。' : '同源派生数据保持同一划分。'}</small></label>
    </div>
    {recipe && <div className={`generation-recipe-note ${recipe.available ? quantityShortfall ? 'partial' : '' : 'unavailable'}`}><strong>{!recipe.available ? '此组合暂不可提交' : quantityShortfall ? historical ? '上次检查此组合按部分成功准入（数量未达标）' : '此组合按部分成功准入（数量未达标）' : historical ? '上次检查此组合已通过生成验收' : '此组合已通过生成验收'}</strong>{recipe.available && quantityShortfall && <p>{quantityNote}</p>}<p>{recipe.available ? recipe.description : recipe.reason}</p><small>{Array.isArray(recipe.robot_id) ? recipe.robot_id.join(" + ") : recipe.robot_id} · {recipe.control_mode} · {recipe.sampling_preset}</small></div>}
    {!choices.length && !checking && !catalogError && <p className="generation-empty">该任务目录的生成方法尚未接入。已有任务评测能力与数据合成能力分别验收。</p>}
    <div className="generation-actions"><button className="button secondary" disabled={!valid || busy} onClick={() => void check()}>{busy ? <LoaderCircle size={15} className="spin"/> : <CheckCircle2 size={15}/>}检查并冻结计划</button>{plan && <><span className="generation-plan-status">{plan.status === 'READY' ? '计划就绪，执行版本已固定' : plan.reasons.join('；')}</span><button className="button primary" disabled={plan.status !== 'READY' || busy} onClick={() => void start()}><Play size={14}/>开始生成</button></>}</div>
  </div></section>
}

export function DatasetDetail({id, onClose, onDeleted}: {id: string; onClose: () => void; onDeleted: () => void}) {
  const [dataset, setDataset] = useState<Dataset | null>(null)
  const [episodeId, setEpisodeId] = useState('')
  const [detail, setDetail] = useState<EpisodeDetail | null>(null)
  const [frame, setFrame] = useState(0)
  const [field, setField] = useState('')
  const [playing, setPlaying] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    void api<Dataset>(`/datasets/${encodeURIComponent(id)}`, {signal: controller.signal}).then(value => {if (controller.signal.aborted) return; setDataset(value); const first = value.episodes?.[0]; setEpisodeId(first?.id || first?.episode_id || first?.candidate_id || '')}).catch(err => {if (!controller.signal.aborted) setError(failure(err))})
    return () => controller.abort()
  }, [id])
  useEffect(() => {
    setPlaying(false); setFrame(0); setDetail(null); setError('')
    if (!episodeId) return
    const controller = new AbortController()
    void api<EpisodeDetail>(`/datasets/${encodeURIComponent(id)}/episodes/${encodeURIComponent(episodeId)}`, {signal: controller.signal}).then(value => {if (controller.signal.aborted) return; setDetail(value); setField(value.image_keys?.[0] || '')}).catch(err => {if (!controller.signal.aborted) setError(failure(err))})
    return () => controller.abort()
  }, [id, episodeId])
  useEffect(() => {
    if (!playing || !detail) return
    const timer = window.setInterval(() => setFrame(previous => {if (previous + 1 >= detail.frames) {setPlaying(false); return previous} return previous + 1}), 100)
    return () => window.clearInterval(timer)
  }, [playing, detail])
  const imageUrl = detail && field ? `/api/datasets/${encodeURIComponent(id)}/episodes/${encodeURIComponent(episodeId)}/frame?index=${frame}&field=${encodeURIComponent(field)}` : ''
  return <section className="section-panel generation-section"><div className="section-heading"><div><h2>数据集详情与回放</h2><p>{id}</p></div><div className="generation-actions"><a className="button secondary" href={`/api/datasets/${encodeURIComponent(id)}/download`}><Download size={14}/>下载 ZIP</a><button className="text-button" onClick={onClose}>收起</button></div></div><div className="generation-body">
    {error && <p className="generation-error" role="alert">{error}</p>}
    {dataset && <><div className="generation-dataset-summary"><span>{dataset.task_id}</span><span>{labels[dataset.status] || dataset.status}</span><span>{dataset.accepted_episodes} 条轨迹</span><span>{dataset.split}</span><span>{bytes(dataset.size_bytes)}</span><span>{dataset.native_success_verified ? '原生成功已验证' : '导入示范：格式已核验，原生成功未重放'}</span></div>
      <div className="generation-form-grid"><label>轨迹<select value={episodeId} onChange={event => setEpisodeId(event.target.value)}>{dataset.episodes.map((episode, index) => {const key = episode.id || episode.episode_id || episode.candidate_id || String(index); return <option key={key} value={key}>轨迹 {index + 1} · {key}</option>})}</select></label>{detail && <label>相机<select value={field} onChange={event => {setField(event.target.value); setError('')}}>{detail.image_keys.map(key => <option key={key}>{key}</option>)}</select></label>}</div>
      {imageUrl && <div className="generation-player"><img src={imageUrl} alt={`真实轨迹 ${episodeId} 的第 ${frame} 帧`} onError={() => {setPlaying(false); setError('图像读取失败，请检查数据完整性')}}/><div className="generation-actions"><button className="button secondary" onClick={() => {if (frame === (detail?.frames || 1) - 1) setFrame(0); setPlaying(value => !value)}}>{playing ? <Pause size={14}/> : <Play size={14}/>} {playing ? '暂停' : '播放'}</button><input aria-label="轨迹帧" type="range" min={0} max={(detail?.frames || 1) - 1} value={frame} onChange={event => {setPlaying(false); setFrame(Number(event.target.value))}}/><span>{frame + 1} / {detail?.frames}</span></div><small>逐帧查看采集的真实观测；播放速度为 10 帧／秒。</small></div>}
      {detail && <details className="generation-metadata"><summary>查看数据字段、单位与执行来源</summary><pre>{JSON.stringify({fields: detail.fields, metadata: detail.metadata}, null, 2)}</pre></details>}
      <DatasetOperations id={id} onDeleted={onDeleted}/>
    </>}
  </div></section>
}
