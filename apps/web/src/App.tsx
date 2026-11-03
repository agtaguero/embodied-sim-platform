import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Activity, ArrowDownToLine, ArrowRight, ArrowUpRight, Box, BrainCircuit, Check, CheckCircle2, ChevronRight, CircleHelp, Clock3, Cpu, Database, FlaskConical, Gauge, HardDrive, Layers3, LayoutDashboard, LoaderCircle, Menu, Play, Plus, RefreshCw, Save, Search, Settings2, ShieldCheck, Square, Terminal, Trash2, Video, Workflow, X, XCircle } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { api } from './api'
import { usePolledResource } from './usePolledResource'
import RunMedia from './RunMedia'
import Pagination from './Pagination'
import ModelCenter from './ModelCenter'
import GenerationCenter from './GenerationCenter'
import type { GenerationDestination, GenerationNavigation } from './generation-navigation'
import CaptureCenter from './CaptureCenter'
import ResourceCenter from './ResourceCenter'
import DataAssetCenter from './DataAssetCenter'
import RuntimeInspectionNotice from './RuntimeInspectionNotice'
import ExecutionCapacityPanel from './ExecutionCapacityPanel'
import {navigateWorkspace, useWorkspaceRoute, workspaceHref, workspaceSections} from './workspace-navigation'
import type {WorkspaceSection} from './workspace-navigation'
import type { Batch, Benchmark, BenchmarkTask, CaptureMode, CreateBatch, CreateRun, LogLine, NativeOptions, Overview, Run, RunPage, RunResult, Settings, SystemInfo } from './api'

const moduleCards = [
  {section: 'resources' as const, view: 'overview', name: '资产与场景', icon: Box, step: '01', summary: '组织可复用的资产、场景和任务', flow: '资产 → 场景模板 → 任务定义 → 任务实例'},
  {section: 'evaluation' as const, view: 'models', name: '模型评测', icon: BrainCircuit, step: '02', summary: '按固定方案评测三个算法', flow: '选择算法 → 评测方案 → 执行 → 对比结果'},
  {section: 'data' as const, view: 'routes', name: '数据合成', icon: FlaskConical, step: '03', summary: '生成、检查并管理可追溯的数据', flow: '选择路线 → 配置生成 → 生成记录 → 数据集'},
]
const auxiliaryNav = [
  {section: 'runs' as const, view: 'history', name: '运行记录', icon: Activity},
  {section: 'capture' as const, view: 'live', name: '示范采集', icon: Video},
  {section: 'system' as const, view: 'environment', name: '本机环境', icon: Cpu},
]
const sectionDescriptions: Record<WorkspaceSection, string> = {
  overview: '从三个业务入口开始，逐步完成场景准备、模型评测和数据生产。',
  resources: '用固定版本连接资产、场景、任务与实例，让每个任务的组成和来源可见。',
  evaluation: '选择算法和评测方案，在独立页面执行、查看进度和比较结果。',
  data: '按生成路线组织配置、作业和数据，保留来源与版本关系。',
  runs: '查看运行进度、录像和结果，按需进入一条记录。',
  system: '管理运行环境、执行容量及环境检查。',
  capture: '记录真实观测和控制命令，校验后保存示范。',
}
function readGenerationContext(value: string | null): GenerationDestination | null {
  if (!value || value.length > 20000) return null
  try {
    const target = JSON.parse(value)
    if (!target || !['benchmark_id', 'task_id', 'task_name'].every(key => typeof target[key] === 'string')) return null
    const entry = target.entrypoint
    if (!entry || !['recipe', 'model_collection', 'resource_expert', 'official_source', 'dataset_import'].includes(entry.kind)) return null
    if (entry.kind === 'recipe' && typeof entry.recipe_id !== 'string' || entry.kind === 'official_source' && typeof entry.source_id !== 'string') return null
    for (const key of ['task_ref', 'instance_ref']) {
      const ref = entry[key]
      if (ref != null && (ref.kind !== (key === 'task_ref' ? 'task' : 'instance') || !['resource_id', 'version_id', 'content_sha256'].every(field => typeof ref[field] === 'string' && ref[field]))) return null
    }
    return target as GenerationDestination
  } catch { return null }
}
const generationRuntimeNames: Record<string, string> = {'generation-maniskill': 'ManiSkill · 数据合成', 'generation-mujoco': 'MuJoCo · 数据合成', 'generation-isaacsim': 'Isaac Sim · 数据合成'}
const statusLabels: Record<Run['status'], string> = {queued: '排队中', running: '运行中', succeeded: '已完成', failed: '失败', cancelled: '已取消'}
const formatTime = (value?: string) => value && Number.isFinite(new Date(value).getTime()) ? new Date(value).toLocaleString('zh-CN', {month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false}) : '—'
const number = (value?: number, digits = 1) => typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString('zh-CN', {maximumFractionDigits: digits}) : '—'
const isModelEvaluation = (run: Run) => run.purpose === 'model_evaluation' || run.result?.validation_kind === 'model_evaluation'
const completedCount = (run: Run) => run.source_kind === 'robotwin_native' ? run.result?.state?.next_slot ?? run.completed_episodes ?? 0 : run.source_kind === 'robocasa_native_stream' ? run.result?.cursor ?? run.completed_episodes ?? 0 : run.completed_episodes ?? run.result?.episodes?.length ?? 0
const isActive = (run: Pick<Run, 'status'>) => run.status === 'running' || run.status === 'queued'

function Status({status}: {status: Run['status']}) { return <span className={`badge status-${status}`}><span className="status-dot" />{statusLabels[status] || status}</span> }
function Empty({icon: Icon = Box, title, text}: {icon?: LucideIcon; title: string; text: string}) { return <div className="empty-state"><span className="empty-icon"><Icon size={25}/></span><strong>{title}</strong><p>{text}</p></div> }


export default function App() {
  const route = useWorkspaceRoute()
  const {section, view} = route
  const visitedEvaluation = useRef(section === 'evaluation')
  if (section === 'evaluation') visitedEvaluation.current = true
  const contextValue = route.params.get('context')
  const navigationSequence = useRef(0)
  const generationNavigation = useMemo<GenerationNavigation | null>(() => {
    const target = readGenerationContext(contextValue)
    return target ? {...target, requestId: ++navigationSequence.current} : null
  }, [contextValue])
  const invalidGenerationContext = contextValue !== null && !generationNavigation
  const rememberedRoutes = useRef(new Map<string, Record<string, string>>())
  const overviewEnabled = !['resources', 'data'].includes(section)
  useEffect(() => {
    rememberedRoutes.current.set(`${section}/${view}`, Object.fromEntries(route.params))
    setMobileNav(false); setSearch('')
    window.scrollTo({top: 0})
  }, [route, section, view])
  const {data: overview, setData: setOverview, loading, error: connectionError, refresh} = usePolledResource<Overview>('/overview', {enabled: overviewEnabled, intervalMs: 5000})
  const [notice, setNotice] = useState<{message: string; error?: boolean} | null>(null)
  const [selectedBenchmark, setSelectedBenchmark] = useState('')
  const [selectedRun, setSelectedRun] = useState<Run | null>(null)
  const [logs, setLogs] = useState<LogLine[]>([])
  const [logError, setLogError] = useState('')
  const [mobileNav, setMobileNav] = useState(false)
  const [search, setSearch] = useState('')
  const [runsRefreshToken, setRunsRefreshToken] = useState(0)
  const [deleteCandidate, setDeleteCandidate] = useState<Run | null>(null)
  const deletedRunIds = useRef(new Set<string>())
  const [refreshing, setRefreshing] = useState(false)
  const [checkingEnvironment, setCheckingEnvironment] = useState(false)
  const [modelsRefreshToken, setModelsRefreshToken] = useState(0)
  const [batchesRefreshToken, setBatchesRefreshToken] = useState(0)
  const [runError, setRunError] = useState('')
  const benchmarks = overview?.benchmarks || []
  const runs = overview?.runs || []
  const system = overview?.system || {}
  const showNotice = useCallback((message: string, error = false) => setNotice({message, error}), [])
  useEffect(() => { if (!notice) return; const timer = window.setTimeout(() => setNotice(null), 6500); return () => window.clearTimeout(timer) }, [notice])
  useEffect(() => { if (benchmarks.length && !benchmarks.some(b => b.id === selectedBenchmark)) setSelectedBenchmark((benchmarks.find(b => b.backends.some(x => x.available) && b.tasks.some(task => task.available !== false)) || benchmarks[0]).id) }, [benchmarks, selectedBenchmark])
  const selectedId = section === 'runs' ? route.params.get('run') || undefined : undefined
  useEffect(() => {
    if (!selectedId) { setSelectedRun(null); setRunError(''); return }
    setSelectedRun(current => current?.id === selectedId ? current : null); setRunError('')
    let disposed = false, polling = false, cursor = 0
    setLogs([]); setLogError('')
    const poll = async () => {
      if (polling) return
      polling = true
      const results = await Promise.allSettled([api<Run>(`/runs/${encodeURIComponent(selectedId)}`), api<{lines: LogLine[]; cursor: number}>(`/runs/${encodeURIComponent(selectedId)}/logs?cursor=${cursor}`)])
      polling = false
      if (disposed || deletedRunIds.current.has(selectedId)) return
      if (results[0].status === 'fulfilled') { setSelectedRun(results[0].value); setRunError('') }
      else setRunError(results[0].reason instanceof Error ? results[0].reason.message : '运行记录不可用')
      if (results[1].status === 'fulfilled') { const incoming = results[1].value; cursor = incoming.cursor || cursor; setLogs(current => [...current, ...(incoming.lines || [])].slice(-1000)); setLogError('') }
      else setLogError(results[1].reason instanceof Error ? results[1].reason.message : '日志暂时不可用')
    }
    void poll(); const timer = window.setInterval(() => void poll(), 2000)
    return () => { disposed = true; window.clearInterval(timer) }
  }, [selectedId])

  const navigate = (next: WorkspaceSection, nextView: string, params?: Record<string, string | undefined>) => {
    navigateWorkspace(next, nextView, params ?? rememberedRoutes.current.get(`${next}/${nextView}`))
  }
  const openGenerationDestination = (target: GenerationDestination) => {
    const kind = target.entrypoint.kind
    const next: WorkspaceSection = kind === 'resource_expert' ? 'resources' : 'data'
    const nextView = kind === 'resource_expert' ? (target.entrypoint.instance_ref ? 'instances' : 'tasks') : kind === 'official_source' ? 'sources' : kind === 'dataset_import' ? 'import' : kind === 'recipe' ? 'recipes' : 'model'
    navigate(next, nextView, {context: JSON.stringify(target)})
  }
  const selectRun = (run: Run) => { setSelectedRun(run); navigate('runs', 'history', {run: run.id, return_view: section === 'runs' ? view : 'history'}) }
  const closeRun = () => navigate('runs', route.params.get('return_view') === 'batches' ? 'batches' : 'history', {})
  const manualRefresh = async () => { setRunsRefreshToken(value => value + 1); setModelsRefreshToken(value => value + 1); setBatchesRefreshToken(value => value + 1); setRefreshing(true); if (overviewEnabled) await refresh(); setRefreshing(false) }
  const checkEnvironment = async () => {
    setCheckingEnvironment(true)
    try { await api<SystemInfo>('/system?refresh=true'); await refresh(); showNotice('运行环境检查已完成，请查看各任务的就绪状态') }
    catch (error) { await refresh(); showNotice(error instanceof Error ? error.message : '环境检查失败', true) }
    finally { setCheckingEnvironment(false) }
  }
  const createFromBenchmark = (b: Benchmark) => { setSelectedBenchmark(b.id); navigate('system', 'checks', {benchmark: b.id}) }
  useEffect(() => { const benchmark = route.params.get('benchmark'); if (section === 'system' && view === 'checks' && benchmark) setSelectedBenchmark(benchmark) }, [route, section, view])
  const onBatchCreated = async (batch: Batch) => { setRunsRefreshToken(value => value + 1); setBatchesRefreshToken(value => value + 1); navigate('runs', 'batches', {}); await refresh(); showNotice(`已提交整套环境检查：${batch.planned_tasks} 个任务`) }
  const onCreated = async (run: Run) => { setRunsRefreshToken(value => value + 1); selectRun(run); await refresh(); showNotice(isModelEvaluation(run) ? '固定协议模型评测已提交，可查看真实画面与结果' : '运行已提交，可查看实时日志') }
  const cancel = async (run: Run) => { try { await api(`/runs/${run.id}/cancel`, {method: 'POST'}); setRunsRefreshToken(value => value + 1); await refresh(); const updated = await api<Run>(`/runs/${run.id}`); setSelectedRun(updated); showNotice('已请求停止运行') } catch (error) { showNotice(error instanceof Error ? error.message : '停止失败', true) } }
  const available = benchmarks.filter(b => b.backends.some(x => x.available) && b.tasks.some(task => task.available !== false)).length
  const active = overview?.summary?.active_runs ?? runs.filter(isActive).length
  const completed = overview?.summary?.completed_runs ?? runs.filter(r => r.status === 'succeeded').length
  const totalRuns = overview?.summary?.total_runs ?? runs.length
  const filteredBenchmarks = benchmarks.filter(b => `${b.name} ${b.description} ${b.tags?.join(' ')}`.toLowerCase().includes(search.toLowerCase()))
  const deleteRun = async (run: Run) => {
    await api(`/runs/${encodeURIComponent(run.id)}`, {method: 'DELETE'})
    deletedRunIds.current.add(run.id)
    setSelectedRun(current => current?.id === run.id ? null : current)
    setDeleteCandidate(null)
    if (selectedId === run.id) closeRun()
    setRunsRefreshToken(value => value + 1)
    setBatchesRefreshToken(value => value + 1)
    setModelsRefreshToken(value => value + 1)
    setOverview(current => current ? {...current, runs: current.runs.filter(item => item.id !== run.id)} : current)
    await refresh()
    showNotice('已删除运行记录及本地日志、录像和结果数据')
  }

  const viewNames = workspaceSections[section].views as Record<string, string>
  const title = selectedId && section === 'runs' ? '运行详情' : viewNames[view]
  const secondaryNav = (target: WorkspaceSection) => <nav className="workspace-subnav" aria-label={`${workspaceSections[target].name}二级导航`}>{Object.entries(workspaceSections[target].views).map(([key, label]) => <a key={key} href={workspaceHref(target, key, rememberedRoutes.current.get(`${target}/${key}`))} aria-current={view === key && section === target ? 'page' : undefined} onClick={event => {event.preventDefault(); navigate(target, key)}}>{label}</a>)}</nav>
  return <div className="app-shell workspace-app">
    {mobileNav && <button className="nav-scrim" aria-label="收起导航" onClick={() => setMobileNav(false)}/>}
    <aside className={`sidebar ${mobileNav ? 'is-open' : ''}`}>
      <a className="brand" href={workspaceHref('overview', 'home')}><span className="brand-mark"><Box size={23} strokeWidth={1.65}/></span><span>SIM<span className="brand-light">LAB</span><small>具身仿真工作台</small></span></a>
      <div className="workspace"><span className="workspace-icon">L</span><div>本地工作空间<small>Local workspace</small></div><span className="workspace-status" title="本地模式"/></div>
      <div className="workspace-navigation-scroll">
        <a className={`nav-item ${section === 'overview' ? 'active' : ''}`} href={workspaceHref('overview', 'home')} aria-current={section === 'overview' ? 'page' : undefined}><LayoutDashboard size={19}/><span>工作台</span></a>
        <div className="nav-caption">核心功能</div>
        <nav aria-label="主导航">{moduleCards.map(item => <div key={item.section}><a className={`nav-item ${section === item.section ? 'active' : ''}`} href={workspaceHref(item.section, item.view)} aria-current={section === item.section ? 'page' : undefined} onClick={event => {event.preventDefault(); navigate(item.section, item.view)}}><item.icon size={19}/><span>{item.name}</span><small className="nav-step">{item.step}</small></a>{section === item.section && secondaryNav(item.section)}</div>)}</nav>
        <div className="nav-caption">运行与管理</div>
        <nav aria-label="辅助导航">{auxiliaryNav.map(item => <div key={item.section}><a className={`nav-item ${section === item.section ? 'active' : ''}`} href={workspaceHref(item.section, item.view)} aria-current={section === item.section ? 'page' : undefined} onClick={event => {event.preventDefault(); navigate(item.section, item.view)}}><item.icon size={19}/><span>{item.name}</span>{item.section === 'runs' && active > 0 && <span className="nav-count">{active}</span>}</a>{section === item.section && Object.keys(workspaceSections[item.section].views).length > 1 && secondaryNav(item.section)}</div>)}</nav>
      </div>
      <div className="sidebar-footer">{overviewEnabled && <span className={`connection-dot ${connectionError ? 'offline' : ''}`}/>}<span>{overviewEnabled && connectionError ? '本地服务连接异常' : '本地工作空间'}</span><small>v0.11.0-dev</small></div>
    </aside>
    <div className="main-shell">
      <header className="topbar"><div className="breadcrumb"><button className="icon-button mobile-menu" aria-label="打开导航" onClick={() => setMobileNav(true)}><Menu size={21}/></button><a href={workspaceHref('overview', 'home')}>工作空间</a><ChevronRight size={14}/><span>{workspaceSections[section].name}</span><ChevronRight size={14}/><strong>{title}</strong></div><div className="topbar-right"><span className="local-badge"><span/> 本机运行</span><span className="user-avatar">L</span></div></header>
      <main>
        <div className="page-heading"><div><div className="eyebrow">{workspaceSections[section].name}</div><h1>{section === 'overview' ? '开始今天的工作' : title}</h1><p>{sectionDescriptions[section]}</p></div><button className="button secondary refresh-button" disabled={refreshing} onClick={() => void manualRefresh()}><RefreshCw size={15} className={refreshing ? 'spin' : ''}/>刷新状态</button></div>
        {invalidGenerationContext && <div className="alert error" role="alert">生成入口的上下文无效，请重新选择任务与路线。<a className="text-button" href={workspaceHref('data', 'routes')}>返回生成路线</a></div>}
        {overviewEnabled && connectionError && <div className="alert error" role="alert"><XCircle size={18}/><div><strong>无法更新工作台数据</strong><p>{connectionError}。请确认本地 API 服务已启动。{overview ? '当前显示上次成功获取的数据。' : ''}</p></div><button className="text-button" onClick={() => void manualRefresh()}>重试</button></div>}
        {invalidGenerationContext ? null : section === 'resources' ? <ResourceCenter navigation={generationNavigation} showNotice={showNotice} refreshToken={modelsRefreshToken}/>
          : section === 'data' ? ['sources', 'versions'].includes(view) ? <DataAssetCenter navigation={generationNavigation} showNotice={showNotice} refreshToken={modelsRefreshToken}/> : <GenerationCenter view={['datasets', 'import'].includes(view) ? 'datasets' : 'generations'} refreshToken={modelsRefreshToken} showNotice={showNotice} navigation={generationNavigation} onOpenDestination={openGenerationDestination}/>
          : loading && !overview ? <div className="loading-surface"><LoaderCircle size={26} className="spin"/><strong>正在读取工作台</strong></div>
          : !overview ? <Empty icon={Workflow} title="等待本地服务连接" text="数据连接成功后，将显示真实环境、模型与运行记录。"/>
          : <>
            {section === 'overview' && <>
              <div className="workspace-module-cards">{moduleCards.map(item => <a key={item.section} className="workspace-module-card" href={workspaceHref(item.section, item.view)}><div className="workspace-module-top"><span>{item.step}</span><item.icon size={25}/></div><h2>{item.name}</h2><p>{item.summary}</p><small>{item.flow}</small><strong>进入工作区 <ArrowRight size={16}/></strong></a>)}</div>
              <div className="workspace-status-strip"><span><Activity size={16}/>正在执行 <b>{active}</b></span><span><CheckCircle2 size={16}/>已完成 <b>{completed}</b></span><span><Layers3 size={16}/>可运行基准 <b>{system.runtime_inspection && !system.runtime_inspection.checked_at ? '待检查' : `${available} / ${benchmarks.length}`}</b></span><a href={workspaceHref('system', 'environment')}>环境配置 <ArrowUpRight size={14}/></a></div>
              <section className="section-panel recent-panel"><div className="section-heading"><div><h2><Clock3 size={18}/>最近运行</h2><p>共 {totalRuns} 次运行，点击一条记录查看详情</p></div><a className="text-button" href={workspaceHref('runs', 'history')}>全部记录 <ArrowRight size={14}/></a></div><RunTable runs={runs.slice(0, 5)} benchmarks={benchmarks} selectedId={selectedId} onSelect={selectRun}/></section>
            </>}
            {section === 'evaluation' && view === 'benchmarks' && <section className="section-panel directory-panel"><div className="section-heading"><div><h2>Benchmark 目录 <span className="count-badge">{benchmarks.length}</span></h2><p>查看任务与后端；环境检查在独立入口配置</p></div><SearchInput value={search} onChange={setSearch} placeholder="搜索 Benchmark…"/></div><div className="benchmark-grid directory-grid">{filteredBenchmarks.map(b => <BenchmarkCard key={b.id} benchmark={b} onSelect={() => createFromBenchmark(b)}/>)}</div>{!filteredBenchmarks.length && <Empty icon={Search} title="没有匹配的 Benchmark" text="尝试其他名称，或检查后端目录配置。"/>}</section>}
            {section === 'runs' && (selectedId ? <><button className="button secondary workspace-back" onClick={closeRun}>返回{route.params.get('return_view') === 'batches' ? '检查批次' : '运行历史'}</button>{runError && <div className="alert error" role="alert">无法读取该运行：{runError}</div>}{selectedRun?.id === selectedId ? <section className="section-panel run-detail"><RunDetail run={selectedRun} logs={logs} logError={logError} benchmarks={benchmarks} onCancel={() => void cancel(selectedRun)} onDelete={() => setDeleteCandidate(selectedRun)} onClose={closeRun}/></section> : !runError && <p role="status">正在读取运行详情…</p>}</> : view === 'batches' ? <BatchPanel benchmarks={benchmarks} refreshToken={batchesRefreshToken} onSelect={selectRun} showNotice={showNotice}/> : <RunHistory benchmarks={benchmarks} selectedId={selectedId} onSelect={selectRun} onDelete={setDeleteCandidate} refreshToken={runsRefreshToken}/>)}
            {section === 'capture' && <CaptureCenter/>}
            {section === 'system' && <>
              {view !== 'capacity' && <RuntimeInspectionNotice status={system.runtime_inspection} busy={checkingEnvironment} onCheck={() => void checkEnvironment()}/>}
              {view === 'environment' && <SystemPanel system={system} benchmarks={benchmarks} refresh={refresh} showNotice={showNotice}/>}
              {view === 'capacity' && <ExecutionCapacityPanel/>}
              {view === 'checks' && <div className="workspace-environment-check"><CreateRunPanel benchmarks={benchmarks} selected={selectedBenchmark} setSelected={setSelectedBenchmark} onCreated={onCreated} onBatchCreated={onBatchCreated} showNotice={showNotice} disabled={!!connectionError}/></div>}
            </>}
          </>}
        {visitedEvaluation.current && <div hidden={invalidGenerationContext || section !== 'evaluation' || view === 'benchmarks'}><ModelCenter onSelectRun={selectRun} onCreated={onCreated} showNotice={showNotice} refreshToken={modelsRefreshToken} benchmarks={benchmarks}/></div>}
        <footer className="page-footer"><span><Box size={13}/> SIMLAB 本地仿真工作台</span><span>资产与场景 · 模型评测 · 数据合成</span></footer>
      </main>
    </div>
    {deleteCandidate && <DeleteRunDialog key={deleteCandidate.id} run={deleteCandidate} onClose={() => setDeleteCandidate(null)} onConfirm={() => deleteRun(deleteCandidate)}/>}
    {notice && <div className={`toast ${notice.error ? 'toast-error' : ''}`} role={notice.error ? 'alert' : 'status'}>{notice.error ? <XCircle size={19}/> : <CheckCircle2 size={19}/>}<span>{notice.message}</span><button className="icon-button" aria-label="关闭提示" onClick={() => setNotice(null)}><X size={16}/></button></div>}
  </div>
}

function SearchInput({value, onChange, placeholder}: {value: string; onChange: (value: string) => void; placeholder: string}) { return <label className="search-input"><Search size={16}/><input aria-label={placeholder} placeholder={placeholder} value={value} onChange={e => onChange(e.target.value)}/></label> }

function RunHistory({benchmarks, selectedId, onSelect, onDelete, refreshToken}: {
  benchmarks: Benchmark[]; selectedId?: string; onSelect: (run: Run) => void; onDelete: (run: Run) => void; refreshToken: number
}) {
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [status, setStatus] = useState('all')
  const [query, setQuery] = useState('')
  const [data, setData] = useState<RunPage | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let disposed = false, timer = 0
    const controller = new AbortController()
    setData(null); setError('')
    const poll = async () => {
      try {
        const params = new URLSearchParams({page: String(page), page_size: String(pageSize), status, query})
        const result = await api<RunPage>(`/runs?${params}`, {signal: controller.signal})
        if (disposed) return
        setData(result); setError('')
        if (result.page !== page) setPage(result.page)
      } catch (failure) {
        if (!disposed) setError(failure instanceof Error ? failure.message : '运行记录暂时不可用')
      }
      if (!disposed) timer = window.setTimeout(() => void poll(), 5000)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [page, pageSize, status, query, refreshToken, retry])
  return <section className="section-panel run-history" aria-label="运行记录列表">
    <div className="section-heading runs-heading"><div><h2>运行记录 {data && <span className="count-badge">{data.total}</span>}</h2><p>按创建时间倒序排列；删除已结束的运行会同时清理本地数据。</p></div>
      <div className="table-filters"><label className="sr-only" htmlFor="run-status-filter">按运行状态筛选</label><select id="run-status-filter" value={status} onChange={event => {setStatus(event.target.value); setPage(1)}}><option value="all">全部状态</option>{Object.entries(statusLabels).map(([value, name]) => <option key={value} value={value}>{name}</option>)}</select><SearchInput value={query} onChange={value => {setQuery(value); setPage(1)}} placeholder="搜索运行 / 任务…"/></div>
    </div>
    {error && <div className="batch-error" role="alert">{error}<button className="text-button" onClick={() => setRetry(value => value + 1)}>重试</button></div>}
    {!data && !error && <div className="history-loading" role="status"><LoaderCircle size={18} className="spin"/>正在加载运行记录…</div>}
    {data && <>{data.items.length ? <RunTable runs={data.items} benchmarks={benchmarks} selectedId={selectedId} onSelect={onSelect} onDelete={onDelete}/> : status !== 'all' || query.trim() ? <Empty icon={Search} title="没有匹配的运行记录" text="尝试其他关键词或运行状态。搜索范围包含全部历史记录。"/> : <Empty icon={Workflow} title="还没有运行记录" text="创建环境检查或模型评测后，可在这里查看和管理运行数据。"/>}
      <Pagination page={data.page} total={data.total} pageSize={pageSize} onPageChange={setPage} onPageSizeChange={size => {setPageSize(size); setPage(1)}}/>
    </>}
  </section>
}

function DeleteRunDialog({run, onClose, onConfirm}: {run: Run; onClose: () => void; onConfirm: () => Promise<void>}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  const confirm = async () => {
    if (busy) return
    setBusy(true); setError('')
    try { await onConfirm() }
    catch (failure) { setError(failure instanceof Error ? failure.message : '删除失败，请重试'); setBusy(false) }
  }
  return <dialog ref={dialog} className="delete-run-dialog" aria-labelledby="delete-run-title" aria-describedby="delete-run-description" onCancel={event => {event.preventDefault(); if (!busy) onClose()}}>
    <h2 id="delete-run-title"><Trash2 size={19}/>删除运行及本地数据</h2>
    <p className="delete-run-task">{run.task_id}<small>{formatTime(run.created_at)} · {run.id}</small></p>
    <p id="delete-run-description">将永久删除这条运行记录，以及对应的日志、录像、预览和结果文件，无法恢复。所属批次会标记数据已清理，不再生成完整汇总成绩。</p>
    {error && <p className="delete-run-error" role="alert">{error}</p>}
    <div className="delete-run-actions"><button className="button secondary" autoFocus disabled={busy} onClick={onClose}>取消</button><button className="button danger" disabled={busy} onClick={() => void confirm()}>{busy ? <LoaderCircle size={14} className="spin"/> : <Trash2 size={14}/>} {busy ? '正在删除…' : '确认删除'}</button></div>
  </dialog>
}

function BenchmarkCard({benchmark: b, selected, onSelect}: {benchmark: Benchmark; selected?: boolean; onSelect: () => void}) {
  const unchecked = !!b.runtime_inspection && !b.runtime_inspection.checked_at
  const readyTasks = b.backends.some(x => x.available) ? b.tasks.filter(task => task.available !== false).length : 0
  const available = readyTasks > 0
  const palette = /mujoco|gym|classic/i.test(b.id) ? 'blue' : /isaac/i.test(b.id) ? 'green' : /maniskill|sapien/i.test(b.id) ? 'orange' : 'purple'
  return <article className={`benchmark-card ${selected ? 'selected' : ''}`}><div className="benchmark-card-top"><span className={`benchmark-symbol ${palette}`}><Box size={23} strokeWidth={1.6}/></span><span className={`availability ${available ? 'available' : ''}`}><span/>{unchecked ? '尚未检查' : available ? '上次检查可运行' : '待配置'}</span></div><div className="benchmark-title"><h3>{b.name}</h3>{(unchecked || b.version) && <span>{unchecked ? '版本待检查' : b.version}</span>}</div><p className="benchmark-description">{b.description || '连接本机环境，执行任务验证。'}</p><div className="benchmark-tags">{b.backends.map(backend => <span key={backend.id} title={backend.reason || backend.name}><span className={`engine-dot ${backend.available ? 'ready' : ''}`}/>{backend.name}</span>)}</div><div className="benchmark-card-bottom"><span>{unchecked ? '—' : readyTasks} / {b.tasks.length} 个{b.id === 'simpler' ? '入口' : '任务'}可提交 <span className="tiny-separator">·</span> {b.category || '环境验证'}</span><button onClick={onSelect} className={available ? 'card-action' : 'card-action muted'} aria-label={`查看 ${b.name}`}>{available ? '创建运行' : '查看任务'}<ArrowUpRight size={14}/></button></div></article>
}

function CreateRunPanel({benchmarks, selected, setSelected, onCreated, onBatchCreated, showNotice, disabled}: {benchmarks: Benchmark[]; selected: string; setSelected: (id: string) => void; onCreated: (run: Run) => Promise<void>; onBatchCreated: (batch: Batch) => Promise<void>; showNotice: (message: string, error?: boolean) => void; disabled: boolean}) {
  const benchmark = benchmarks.find(item => item.id === selected)
  const unchecked = !!benchmark?.runtime_inspection && !benchmark.runtime_inspection.checked_at
  const [suite, setSuite] = useState('')
  const [taskSearch, setTaskSearch] = useState('')
  const [task, setTask] = useState('')
  const [backend, setBackend] = useState('')
  const [policy, setPolicy] = useState('')
  const [episodes, setEpisodes] = useState(1)
  const [steps, setSteps] = useState(200)
  const [batchStepOverride, setBatchStepOverride] = useState(false)
  const [seed, setSeed] = useState(42)
  const [initStateIndex, setInitStateIndex] = useState(0)
  const [captureMode, setCaptureMode] = useState<CaptureMode>('none')
  const [robot, setRobot] = useState('')
  const [controlMode, setControlMode] = useState('')
  const [observationMode, setObservationMode] = useState('')
  const [simulationBackend, setSimulationBackend] = useState<''|'physx_cpu'|'physx_cuda'>('')
  const [robotwinConfig, setRobotwinConfig] = useState<'clean'|'randomized'>('clean')
  const [datasetSplit, setDatasetSplit] = useState<'target'|'pretrain'>('target')
  const [simplerPreset, setSimplerPreset] = useState('')
  const [submitting, setSubmitting] = useState<'single'|'batch'|null>(null)
  const submissionRef = useRef<{body: string; key: string} | null>(null)
  const batchSubmissionRef = useRef<{body: string; key: string} | null>(null)
  const suites = [...new Set(benchmark?.tasks.map(item => item.suite).filter((item): item is string => !!item))]
  const suiteTasks = benchmark?.tasks.filter(item => !suite || item.suite === suite) || []
  const filteredTasks = suiteTasks.filter(item => `${item.id} ${item.name}`.toLowerCase().includes(taskSearch.toLowerCase()))
  const selectedTask = filteredTasks.find(item => item.id === task) || filteredTasks[0]
  const defaultRobot = selectedTask?.default_robot
  const defaultRobotLabel = Array.isArray(defaultRobot)
    ? defaultRobot.length === 2 && defaultRobot.every(value => value === 'panda_wristcam') ? '双 Panda（腕部相机）' : defaultRobot.join(' + ')
    : defaultRobot
  const taskAvailability = (item: BenchmarkTask) => selected === 'robotwin' ? item.task_config_availability?.[robotwinConfig] || item : item
  const selectedTaskAvailability = selectedTask ? taskAvailability(selectedTask) : undefined
  const blockedSuiteTasks = suiteTasks.filter(item => taskAvailability(item).available === false)
  const selectedPreset = selectedTask?.protocol_presets?.find(item => item.id === simplerPreset)
  const selectedBackend = benchmark?.backends.find(item => item.id === backend)
  const capabilities = selectedBackend?.capabilities
  const gpuPhysicsUnavailable = selected === 'maniskill' && capabilities?.gpu_physics_available === false
  const rendererUnavailable = selected === 'maniskill' && capabilities?.render_device_available === false
  const observationModes = [...new Set(selectedTask?.supported_observation_modes?.flatMap(mode => mode === 'any_textures' ? ['rgb', 'rgbd', 'rgb+segmentation'] : [mode]) || [])]
  const visualObservation = (mode: string) => !['state', 'state_dict', 'none'].includes(mode)
  const hardwareIssue = selected === 'maniskill' && simulationBackend === 'physx_cuda' && gpuPhysicsUnavailable ? 'CUDA 物理依赖尚未就绪，请选择 PhysX CPU 或安装 CUDA 物理依赖。' : rendererUnavailable && captureMode !== 'none' ? 'SAPIEN 渲染设备不可用，请关闭画面采集或配置 GPU。' : ''
  const selectedObservation = observationMode || selectedTask?.default_observation_mode || 'state'
  const observationIssue = selected === 'maniskill' && visualObservation(selectedObservation) && (capabilities?.cuda_available === false || rendererUnavailable) ? '此视觉观测需要 CUDA PyTorch 与可用的 SAPIEN GPU 渲染设备。' : ''
  useEffect(() => {
    setSuite(''); setTaskSearch(''); setTask('')
    setBackend((benchmark?.backends.find(item => item.available) || benchmark?.backends[0])?.id || '')
    setPolicy(benchmark?.policies[0]?.id || '')
  }, [selected, benchmark?.id])
  useEffect(() => {
    setRobot(''); setControlMode(''); setObservationMode(''); setSimplerPreset('')
  }, [selectedTask?.id, selectedTask?.max_episode_steps])
  useEffect(() => {
    setSteps(selectedPreset?.max_episode_steps || selectedTask?.max_episode_steps || 200)
  }, [selectedTask?.id, selectedTask?.max_episode_steps, selectedPreset?.id, selectedPreset?.max_episode_steps])
  const validCommon = Number.isInteger(episodes) && episodes >= 1 && episodes <= 50 && Number.isInteger(seed) && seed >= 0 && seed + episodes - 1 <= 2147483647 && (selected !== 'libero' || Number.isInteger(initStateIndex) && initStateIndex >= 0 && initStateIndex < 50)
  const ready = !!selectedBackend?.available && !!selectedTask && selectedTaskAvailability?.available !== false && !!policy && !disabled && !hardwareIssue && !observationIssue && validCommon && Number.isInteger(steps) && steps >= 1 && steps <= 20000
  const batchReady = !!selectedBackend?.available && suiteTasks.length > 0 && !blockedSuiteTasks.length && !!policy && !disabled && !hardwareIssue && validCommon && (!batchStepOverride || Number.isInteger(steps) && steps >= 1 && steps <= 20000)
  const nativeOptions = (batch: boolean): NativeOptions => ({
    ...(selected === 'libero' ? {init_state_index: initStateIndex} : {}),
    ...(selected === 'robotwin' ? {robotwin_task_config: robotwinConfig} : {}),
    ...(selected === 'robocasa' ? {dataset_split: datasetSplit} : {}),
    ...(selected === 'simpler' && !batch && selectedPreset ? {simpler_preset: selectedPreset.id} : {}),
    ...(selected === 'maniskill' ? {...(simulationBackend ? {simulation_backend: simulationBackend} : {}),
      ...(!batch && robot ? {robot_id: robot} : {}), ...(!batch && controlMode.trim() ? {control_mode: controlMode.trim()} : {}),
      ...(!batch && observationMode ? {observation_mode: observationMode} : {})} : {}),
  })
  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const batch = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'batch'
    if (submitting || (batch ? !batchReady : !ready)) return
    setSubmitting(batch ? 'batch' : 'single')
    try {
      if (batch) {
        const body: CreateBatch = {benchmark_id: selected, ...(suite ? {suite} : {}), ...(batchStepOverride ? {max_steps: steps} : {}), episodes, seed, policy_id: policy, capture_mode: captureMode, ...nativeOptions(true)}
        const serialized = JSON.stringify(body)
        if (batchSubmissionRef.current?.body !== serialized) batchSubmissionRef.current = {body: serialized, key: crypto.randomUUID()}
        const result = await api<Batch>('/batches', {method: 'POST', body: serialized, headers: {'Idempotency-Key': batchSubmissionRef.current.key}})
        batchSubmissionRef.current = null
        await onBatchCreated(result)
      } else {
        if (!selectedTask) return
        const body: CreateRun = {benchmark_id: selected, task_id: selectedTask.id, backend_id: backend, policy_id: policy, episodes, max_steps: steps, seed, capture_mode: captureMode, ...nativeOptions(false)}
        const serialized = JSON.stringify(body)
        if (submissionRef.current?.body !== serialized) submissionRef.current = {body: serialized, key: crypto.randomUUID()}
        const run = await api<Run>('/runs', {method: 'POST', body: serialized, headers: {'Idempotency-Key': submissionRef.current.key}})
        submissionRef.current = null
        await onCreated(run)
      }
    } catch (error) { showNotice(error instanceof Error ? error.message : '创建运行失败', true) }
    finally { setSubmitting(null) }
  }
  return <aside className="create-panel section-panel" id="create-run"><div className="create-heading"><span className="create-icon"><Plus size={20}/></span><div><h2>创建环境运行</h2><p>选择单个任务或完整套件</p></div></div><form onSubmit={event => void submit(event)}>
    <div className="form-section-label"><span>01</span> 环境与任务</div>
    <label className="field">Benchmark<select value={selected} onChange={event => setSelected(event.target.value)} required disabled={!benchmarks.length}>{!benchmarks.length && <option value="">暂无目录</option>}{benchmarks.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
    <label className="field">套件 / 任务分类<select value={suite} onChange={event => {setSuite(event.target.value); setTask(''); setTaskSearch('')}}><option value="">全部任务（{benchmark?.tasks.length || 0}）</option>{suites.map(name => <option key={name} value={name}>{name}（{benchmark?.tasks.filter(item => item.suite === name).length}）</option>)}</select></label>
    <label className="field">搜索任务<input type="search" placeholder="任务名称或 ID" value={taskSearch} onChange={event => setTaskSearch(event.target.value)}/></label>
    <label className="field">任务（{filteredTasks.length}）<select value={selectedTask?.id || ''} onChange={event => setTask(event.target.value)} required>{!filteredTasks.length && <option value="">没有匹配任务</option>}{filteredTasks.map(item => <option key={item.id} value={item.id}>{item.name}{unchecked ? ' · 尚未检查' : taskAvailability(item).available === false ? ' · 待配置' : ''}</option>)}</select></label>
    {selectedTask && <div className={`backend-hint ${selectedTaskAvailability?.available === false ? 'warning' : ''}`}><span className="status-dot"/>{unchecked ? '运行环境尚未检查，请先检查运行环境' : selectedTaskAvailability?.available === false ? selectedTaskAvailability.reason || '任务资产尚未准备完成' : `任务已就绪 · 默认时长 ${selectedPreset?.max_episode_steps || selectedTask.max_episode_steps || 200} 步`}</div>}
    <label className="field">物理后端<select value={backend} onChange={event => setBackend(event.target.value)} required>{!benchmark?.backends.length && <option value="">暂无后端</option>}{benchmark?.backends.map(item => <option key={item.id} value={item.id}>{item.name}{unchecked ? ' · 尚未检查' : item.available ? '' : ' · 待配置'}</option>)}</select></label>
    {selectedBackend && !selectedBackend.available && <div className="backend-hint warning"><span className="status-dot"/>{unchecked ? '运行环境尚未检查，请先检查运行环境' : selectedBackend.reason || '运行时尚未就绪'}</div>}
    {selected === 'robotwin' && <label className="field">RoboTwin 场景配置<select value={robotwinConfig} onChange={event => setRobotwinConfig(event.target.value as typeof robotwinConfig)}><option value="clean">Clean</option><option value="randomized">Randomized</option></select></label>}
    {selected === 'robocasa' && <label className="field">RoboCasa 数据划分<select value={datasetSplit} onChange={event => setDatasetSplit(event.target.value as typeof datasetSplit)}><option value="target">Target</option><option value="pretrain">Pretrain</option></select></label>}
    {selected === 'simpler' && <label className="field">官方协议预设<select value={selectedPreset?.id || ''} onChange={event => setSimplerPreset(event.target.value)}><option value="">原生便捷预设</option>{selectedTask?.protocol_presets?.map(item => <option key={item.id} value={item.id}>{item.name} · {item.max_episode_steps} 步</option>)}</select></label>}
    {selected === 'maniskill' && <details className="native-options"><summary>原生机器人与控制选项</summary>
      <label className="field">机器人<select value={robot} onChange={event => setRobot(event.target.value)}><option value="">任务原生默认{defaultRobotLabel ? ` · ${defaultRobotLabel}` : ''}</option>{selectedTask?.supported_robots?.filter((value): value is string => typeof value === 'string').map(value => <option key={value} value={value}>{value}</option>)}</select></label>
      <label className="field">控制模式<input value={controlMode} placeholder="留空使用机器人原生默认" onChange={event => setControlMode(event.target.value)} list="native-control-modes"/><datalist id="native-control-modes">{selectedTask?.supported_control_modes?.map(value => <option key={value} value={value}/>)}</datalist></label>
      <label className="field">观测模式<select value={observationMode} onChange={event => setObservationMode(event.target.value)}><option value="">任务原生默认</option>{observationModes.map(value => <option key={value} value={value} disabled={visualObservation(value) && (capabilities?.cuda_available === false || rendererUnavailable)}>{value}</option>)}</select></label>
      <label className="field">物理设备<select value={simulationBackend} onChange={event => setSimulationBackend(event.target.value as typeof simulationBackend)}><option value="">任务原生默认</option><option value="physx_cpu">PhysX CPU</option><option value="physx_cuda" disabled={gpuPhysicsUnavailable}>PhysX CUDA{unchecked ? ' · 尚未检查' : gpuPhysicsUnavailable ? ' · 未就绪' : ''}</option></select></label>
    </details>}
    <div className="form-divider"/><div className="form-section-label"><span>02</span> 运行参数</div>
    <label className="field">环境检查策略<select value={policy} onChange={event => setPolicy(event.target.value)} required>{!benchmark?.policies.length && <option value="">暂无策略</option>}{benchmark?.policies.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
    <div className="form-row"><label className="field">每任务回合数<input type="number" min={1} max={50} step={1} value={episodes} onChange={event => setEpisodes(Number(event.target.value))} required/></label><label className="field">单任务步数上限<input type="number" min={1} max={20000} step={1} value={steps} onChange={event => setSteps(Number(event.target.value))} required/></label></div>
    <label className="field">随机种子<input type="number" min={0} max={2147483647 - episodes + 1} step={1} value={seed} onChange={event => setSeed(Number(event.target.value))} required/></label>
    {selected === 'libero' && <label className="field">官方初态索引<input type="number" min={0} max={49} step={1} value={initStateIndex} onChange={event => setInitStateIndex(Number(event.target.value))} required/><small>每个环境检查回合使用同一官方初态。</small></label>}
    <label className="field capture-field">画面采集<select value={captureMode} onChange={event => setCaptureMode(event.target.value as CaptureMode)}><option value="none">不采集画面</option><option value="video" disabled={rendererUnavailable}>视频录制＋实时预览</option><option value="preview" disabled={rendererUnavailable}>仅实时预览</option></select></label>
    {(hardwareIssue || observationIssue) && <div className="backend-hint warning"><span className="status-dot"/>{unchecked ? '运行环境尚未检查，请先检查运行环境' : hardwareIssue || observationIssue}</div>}
    <button className="button primary launch-button" type="submit" value="single" disabled={!ready || !!submitting}>{submitting === 'single' ? <LoaderCircle size={16} className="spin"/> : <Play size={16}/>}启动单任务环境检查</button>
    <div className="batch-launch"><label className="batch-horizon-override"><input type="checkbox" checked={batchStepOverride} onChange={event => setBatchStepOverride(event.target.checked)}/>整套统一使用上方步数上限</label><button className="button secondary" type="submit" value="batch" formNoValidate disabled={!batchReady || !!submitting}>{submitting === 'batch' ? <LoaderCircle size={16} className="spin"/> : <Layers3 size={16}/>}运行{suite ? '所选套件' : '全部任务'} · {suiteTasks.length} 个{selected === 'simpler' ? '入口' : '任务'}</button><p>{batchStepOverride ? `整套每回合最多 ${steps} 步` : '整套使用各任务原生步数上限'}，机器人与控制模式使用各任务默认值，任务搜索不改变整套范围。{selected === 'simpler' && 'SimplerEnv 整套使用原生默认预设，别名与场景入口可能覆盖同一任务。'}单机依次运行，结果属于环境检查。</p>{!batchReady && blockedSuiteTasks.length > 0 && <p className="batch-blocked">{unchecked ? '所选范围尚未检查，请先检查运行环境后确认可提交任务。' : `所选范围有 ${blockedSuiteTasks.length} 个任务未就绪，需全部就绪后提交。`}</p>}</div>
  </form></aside>
}

function BatchPanel({benchmarks, refreshToken, onSelect, showNotice}: {benchmarks: Benchmark[]; refreshToken: number; onSelect: (run: Run) => void; showNotice: (message: string, error?: boolean) => void}) {
  const [items, setItems] = useState<Batch[]>([])
  const [selectedId, setSelectedId] = useState('')
  const [detail, setDetail] = useState<Batch | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [refreshIndex, setRefreshIndex] = useState(0)
  const [page, setPage] = useState(1)
  const runCount = detail?.run_ids.length || 0
  const currentPage = Math.min(page, Math.max(1, Math.ceil(runCount / 10)))
  useEffect(() => { setPage(1) }, [selectedId])
  useEffect(() => { setPage(currentPage) }, [currentPage])
  useEffect(() => {
    let disposed = false, timer = 0
    const controller = new AbortController()
    const poll = async () => {
      try {
        const data = await api<{items: Batch[]}>('/batches', {signal: controller.signal})
        if (disposed) return
        setItems(data.items)
        const id = data.items.some(item => item.id === selectedId) ? selectedId : data.items[0]?.id || ''
        setSelectedId(id)
        if (id) {
          const value = await api<Batch>(`/batches/${encodeURIComponent(id)}`, {signal: controller.signal})
          if (!disposed) setDetail(value)
        } else setDetail(null)
        if (!disposed) setError('')
      } catch (failure) { if (!disposed) setError(failure instanceof Error ? failure.message : '批次暂时不可用') }
      if (!disposed) timer = window.setTimeout(() => void poll(), 3000)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [selectedId, refreshToken, refreshIndex])
  const cancel = async () => {
    if (!detail || busy) return
    setBusy(true)
    try { setDetail(await api<Batch>(`/batches/${encodeURIComponent(detail.id)}/cancel`, {method: 'POST'})); setRefreshIndex(value => value + 1); showNotice('已请求停止整套环境运行') }
    catch (failure) { showNotice(failure instanceof Error ? failure.message : '取消失败', true) }
    finally { setBusy(false) }
  }
  const chooseRun = async (id: string) => {
    try { onSelect(await api<Run>(`/runs/${encodeURIComponent(id)}`)) }
    catch (failure) { showNotice(failure instanceof Error ? failure.message : '读取运行失败', true) }
  }
  const finished = detail ? detail.finished_tasks ?? detail.completed_tasks + detail.failed_tasks + detail.cancelled_tasks + (detail.deleted_tasks || 0) : 0
  return <section className="section-panel batch-panel"><div className="section-heading"><div><h2><Layers3 size={18}/>整套环境运行 <span className="count-badge">{items.length}</span></h2><p>查看任务覆盖、原生环境结果与中断情况</p></div></div>
    {error && <div className="batch-error" role="alert">{error}</div>}
    {!items.length ? <div className="batch-empty">在总览选择 Benchmark 与套件后，可提交整套环境检查。</div> : <div className="batch-body"><label className="field">运行批次<select value={selectedId} onChange={event => {setSelectedId(event.target.value); setDetail(null)}}>{items.map(item => <option key={item.id} value={item.id}>{benchmarks.find(b => b.id === item.benchmark_id)?.name || item.benchmark_id} · {item.suite || '全部任务'} · {item.id.slice(-8)}</option>)}</select></label>
      {detail && detail.id === selectedId && <><div className="batch-status">{!isActive(detail) && !!detail.deleted_tasks ? <span className="badge status-cleaned"><span className="status-dot"/>数据已清理</span> : <Status status={detail.status}/>}<span>{detail.planned_tasks} 个计划任务</span>{isActive(detail) && <button className="text-button" disabled={busy} onClick={() => void cancel()}><Square size={13}/>{busy ? '正在停止…' : '停止整套运行'}</button>}</div>
        <div className="run-progress"><span>已结束 {finished} / {detail.planned_tasks}</span><div className="progress-track"><div style={{width: `${Math.min(100, finished / Math.max(1, detail.planned_tasks) * 100)}%`}}/></div></div>
        <div className="batch-metrics"><span>完成 <strong>{detail.completed_tasks}</strong></span><span>失败 <strong>{detail.failed_tasks}</strong></span><span>取消 <strong>{detail.cancelled_tasks}</strong></span>{!!detail.deleted_tasks && <span>已删除 <strong>{detail.deleted_tasks}</strong></span>}<span>结果覆盖率 <strong>{number(detail.coverage * 100)}%</strong></span><span>环境检查原生成功率 <strong>{typeof detail.environment_success_rate === 'number' ? `${number(detail.environment_success_rate * 100)}%` : '未生成'}</strong></span></div>
        <p className="batch-note">全部任务成功执行且每回合都有原生成功标记后才生成汇总成功率。环境检查统计不作为模型成绩。选择任务可查看详情。</p>
        {!!detail.deleted_tasks && <p className="deleted-runs-note">已删除 {detail.deleted_tasks} 项运行数据，批次结果不完整，不生成汇总成功率。</p>}
        {!runCount && <p className="batch-note">本批次运行数据已全部删除。</p>}
        <div className="batch-run-list">{detail.run_ids.slice((currentPage - 1) * 10, currentPage * 10).map(id => {const run = detail.runs?.find(item => item.id === id); return <button key={id} onClick={() => void chooseRun(id)}><span>{run?.task_id || id}</span>{run && <Status status={run.status}/>}<ArrowUpRight size={14}/></button>})}</div>
        {runCount > 0 && <Pagination page={currentPage} total={runCount} pageSize={10} onPageChange={setPage}/>}
      </>}
    </div>}
  </section>
}

function RunTable({runs, benchmarks, selectedId, onSelect, onDelete}: {runs: Run[]; benchmarks: Benchmark[]; selectedId?: string; onSelect: (run: Run) => void; onDelete?: (run: Run) => void}) {
  if (!runs.length) return <Empty icon={Workflow} title="还没有运行记录" text="选择一个已就绪的 Benchmark，创建环境检查，或到模型中心发起固定协议评测。"/>
  return <div className="table-scroll"><table className="run-table"><thead><tr><th>任务 / 运行</th><th>状态</th><th>回合</th><th>创建时间</th><th aria-label="操作"/></tr></thead><tbody>{runs.map(run => <tr key={run.id} className={selectedId === run.id ? 'selected-row' : ''}><td><button className="run-name" onClick={() => onSelect(run)}>{benchmarks.find(b => b.id === run.benchmark_id)?.name || run.benchmark_id}<small>{isModelEvaluation(run) ? '模型评测' : '环境检查'} · {run.task_id} <span>· {run.id.slice(-8)}</span></small></button></td><td><Status status={run.status}/></td><td className="mono">{run.source_kind === 'robocasa_native_stream' && run.result?.cursor == null ? '—' : completedCount(run)}<span className="muted"> / {run.episodes}</span></td><td className="table-time">{formatTime(run.created_at)}</td><td><div className="run-row-actions"><button className="icon-button" aria-label={`查看运行 ${run.id}`} onClick={() => onSelect(run)}><ArrowUpRight size={17}/></button>{onDelete && <button className="icon-button delete-run-button" disabled={isActive(run)} title={isActive(run) ? '运行结束后可删除' : '删除运行及本地数据'} aria-label={`删除运行 ${run.id}`} onClick={() => onDelete(run)}><Trash2 size={15}/></button>}</div></td></tr>)}</tbody></table></div>
}

function RunDetail({run, logs, logError, benchmarks, onCancel, onDelete, onClose}: {run: Run; logs: LogLine[]; logError: string; benchmarks: Benchmark[]; onCancel: () => void; onDelete: () => void; onClose: () => void}) {
  const [view, setView] = useState<'media'|'logs'|'results'|'trajectory'>(['robotwin_native', 'robocasa_native_stream'].includes(run.source_kind || '') ? 'results' : run.capture_mode && run.capture_mode !== 'none' ? 'media' : 'logs')
  const [stopping, setStopping] = useState(false)
  useEffect(() => { setView(['robotwin_native', 'robocasa_native_stream'].includes(run.source_kind || '') ? 'results' : run.capture_mode && run.capture_mode !== 'none' ? 'media' : 'logs'); setStopping(false) }, [run.id])
  const completed = completedCount(run)
  const progress = Math.min(100, Math.max(0, run.episodes ? completed / run.episodes * 100 : 0))
  const download = () => { const blob = new Blob([JSON.stringify(run, null, 2)], {type: 'application/json'}); const url = URL.createObjectURL(blob); const anchor = document.createElement('a'); anchor.href = url; anchor.download = `${run.id}.json`; anchor.click(); window.setTimeout(() => URL.revokeObjectURL(url), 1000) }
  return <><div className="section-heading detail-heading"><div><div className="detail-kicker">{isModelEvaluation(run) ? 'MODEL EVALUATION' : 'ENVIRONMENT CHECK'} <span className="mono">{run.id}</span></div><h2>{benchmarks.find(b => b.id === run.benchmark_id)?.name || run.benchmark_id}<ChevronRight size={16}/><span>{run.task_id}</span><Status status={run.status}/></h2></div><div className="detail-actions">{isActive(run) && <button className="button danger-outline" disabled={stopping} onClick={() => {setStopping(true); onCancel(); window.setTimeout(() => setStopping(false), 2000)}}><Square size={13}/>{stopping ? '正在停止…' : '停止'}</button>}{!isActive(run) && <button className="button danger-outline" onClick={onDelete}><Trash2 size={14}/>删除数据</button>}<button className="button secondary" onClick={download}><ArrowDownToLine size={14}/>导出记录</button><button className="icon-button" aria-label="关闭运行详情" onClick={onClose}><X size={18}/></button></div></div><div className="run-config-strip"><span>后端 <b>{run.backend_id}</b></span><span>{isModelEvaluation(run) ? '模型' : '策略'} <b>{run.model_id || run.policy_id}</b></span><span>Seed <b>{run.seed}</b></span>{run.benchmark_id === 'libero' && <span>官方初始状态 <b>{run.init_state_index ?? 0}</b></span>}<span>步数上限 <b>{run.max_steps}</b></span><span>开始 <b>{formatTime(run.started_at)}</b></span><span>结束 <b>{formatTime(run.finished_at)}</b></span></div><div className="run-progress"><span>{run.source_kind === 'robotwin_native' ? '有效位置进度' : '回合进度'}</span><div className="progress-track"><div style={{width: `${progress}%`}}/></div><span className="mono">{run.source_kind === 'robocasa_native_stream' && run.result?.cursor == null ? '—' : completed} / {run.episodes}</span></div>{run.error && <div className="run-error" role="alert"><XCircle size={16}/><span>{run.error}</span></div>}
    <div className="detail-tabs" role="tablist" aria-label="运行详情视图">{[{id: 'media', name: '画面与回放', icon: Video}, {id: 'logs', name: '运行日志', icon: Terminal}, {id: 'results', name: '回合结果', icon: Database}, {id: 'trajectory', name: '观测轨迹', icon: Activity}].map(item => <button key={item.id} role="tab" aria-selected={view === item.id} onClick={() => setView(item.id as typeof view)} className={view === item.id ? 'active' : ''}><item.icon size={15}/>{item.name}{item.id === 'logs' && isActive(run) && <span className="live-dot"/>}</button>)}<span className="detail-disclaimer">{isModelEvaluation(run) ? ['libero', 'maniskill', 'simpler', 'robocasa', 'robotwin'].includes(run.benchmark_id) ? 'VLA 模型评测 · 原生任务判定' : '固定协议评测 · 连续控制基线' : '环境验证 · 非模型评分'}</span></div>
    <div className="detail-body" role="tabpanel">{view === 'logs' && <div className="log-terminal"><div className="terminal-top"><span><span/><span/><span/></span><small>worker / stdout & stderr</small><span className="terminal-live">{isActive(run) ? 'LIVE' : 'LOG'}</span></div>{logError ? <div className="terminal-empty">日志读取失败：{logError}</div> : !logs.length ? <div className="terminal-empty">{isActive(run) ? '正在等待 Worker 输出日志…' : '本次运行没有日志输出。'}</div> : <div className="log-lines" tabIndex={0} aria-label="运行日志内容">{logs.slice(-300).map((line, i) => <div className={`log-line level-${line.level?.toLowerCase()}`} key={`${i}-${line.time}`}><time>{line.time ? line.time.includes('T') ? new Date(line.time).toLocaleTimeString('zh-CN', {hour12: false}) : line.time : '—'}</time><span className="log-level">{line.level || 'INFO'}</span><span>{line.message}</span></div>)}</div>}</div>}
      {view === 'media' && (run.source_kind === 'robocasa_native_stream' ? <Results run={run}/> : <RunMedia key={run.id} run={run}/>)} {view === 'results' && <Results run={run}/>} {view === 'trajectory' && (run.source_kind === 'robocasa_native_stream' ? <Results run={run}/> : <Trajectory result={run.result}/>)}
    </div></>
}

function Results({run}: {run: Run}) {
  const result = run.result
  if (run.source_kind === 'robocasa_native_stream') {
    const completed = result?.cursor
    return <div className="results-view" aria-label="RoboCasa 原生顺序评测结果">
      <div className="evaluation-result-context"><ShieldCheck size={19}/><div><strong>RoboCasa 原生顺序评测结果</strong><p>逐回合结果、初末三相机画面和恢复状态请在「模型评测 → π0.5 → RoboCasa 工作台」查看。</p><code>执行 {run.robocasa_execution_id || '见来源记录'} · 种子流 {run.robocasa_stream_id || '见来源记录'}</code></div></div>
      <div className="result-summary"><div><span>请求案例</span><strong>{run.episodes}</strong></div><div><span>累计完成案例</span><strong>{completed ?? '—'}</strong></div><div><span>本批新增完成</span><strong>{result?.new_cases ?? '—'}</strong></div><div><span>请求内未执行</span><strong>{completed == null ? '—' : Math.max(0, run.episodes - completed)}</strong></div></div>
      <p className="partial-evaluation-note">完成案例同时包含任务成功和正常失败。中断案例保留到显式恢复；重放 {number(result?.replayed_actions, 0)} 个动作不增加计分次数。分批结果不代表完整协议成绩。尚未发布的数字显示为“—”，实际累计进度请查看工作台。</p>
      {result ? <details className="provenance"><summary>查看本批运行结果与恢复摘要</summary><pre>{JSON.stringify(result, null, 2)}</pre></details> : <p className="partial-evaluation-note">本批结果尚未落盘；实时案例状态见 RoboCasa 工作台。</p>}
    </div>
  }
  if (run.source_kind === 'robotwin_native') {
    const completed = completedCount(run), requested = result?.requested_slots ?? run.episodes
    return <div className="results-view" aria-label="RoboTwin 原生双臂配置结果">
      <div className="evaluation-result-context"><ShieldCheck size={19}/><div><strong>RoboTwin 原生双臂配置结果</strong><p>双臂有效位置、候选账本与三相机首尾图请在「模型评测 → RoboTwin 原生双臂工作台」查看。</p><code>执行 {run.robotwin_execution_id || '见来源记录'} · 配置流 {run.robotwin_stream_id || '见来源记录'}</code></div></div>
      <div className="result-summary"><div><span>此配置完整分母</span><strong>{result?.official_denominator ?? 100}</strong></div><div><span>请求有效位置</span><strong>{requested}</strong></div><div><span>已计分位置</span><strong>{completed}</strong></div><div><span>请求内未执行</span><strong>{Math.max(0, requested - completed)}</strong></div></div>
      <p className="partial-evaluation-note">候选拒绝、计分成功与失败分别保留在双臂账本中；配置子集不代表完整协议成绩。</p>
      {result ? <details className="provenance"><summary>查看原始配置结果与状态</summary><pre>{JSON.stringify(result, null, 2)}</pre></details> : <p className="partial-evaluation-note">配置结果尚未落盘；当前候选与执行状态见双臂工作台。</p>}
    </div>
  }
  if (!result?.episodes?.length) return <Empty icon={Database} title="暂无回合结果" text="运行完成并生成结果后，将显示每个回合的真实奖励、步数与终止原因。"/>
  const episodes = result.episodes
  const totalSteps = episodes.reduce((sum, episode) => sum + episode.steps, 0)
  const meanReward = episodes.reduce((sum, episode) => sum + episode.reward, 0) / episodes.length
  const evaluation = isModelEvaluation(run)
  const vlaEvaluation = evaluation && ['libero', 'maniskill', 'simpler', 'robocasa', 'robotwin'].includes(run.benchmark_id)
  const coverage = run.episodes ? episodes.length / run.episodes : 0
  const successes = episodes.filter(episode => episode.success === true).length
  const successDefined = episodes.every(episode => typeof episode.success === 'boolean')
  return <div className="results-view">
    {evaluation && <div className="evaluation-result-context"><ShieldCheck size={19}/><div><strong>{vlaEvaluation ? `VLA 模型评测 · ${run.benchmark_id}` : '固定协议模型评测 · 连续控制基线'}</strong><p>{vlaEvaluation ? `成功由原生任务条件判定；最多 ${run.max_steps} 次控制命令。结果覆盖当前任务与案例，适配模式和实际模拟时长见执行来源。` : `成功定义为存活至 ${run.max_steps} 个控制步；采用平台协议，不等同于官方 success 指标。`}</p><code>模型 {run.model_id || String(result.model_identity?.model_id || '身份见来源记录')} · {run.task_id}</code></div><span className={`coverage-badge ${coverage >= 1 ? 'complete' : ''}`}>{coverage >= 1 ? '用例已覆盖' : '部分结果'}</span></div>}
    <div className="result-summary"><div><span>{evaluation ? '用例覆盖率' : '已记录回合'}</span><strong>{evaluation ? `${number(coverage * 100, 0)}%` : episodes.length}</strong>{evaluation && <small>{episodes.length} / {run.episodes} 回合</small>}</div><div><span>{evaluation ? '已记录回合协议成功率' : '累计控制步'}</span><strong>{evaluation ? successDefined ? `${number(successes / episodes.length * 100, 1)}%` : '—' : number(totalSteps, 0)}</strong>{evaluation && <small>{successDefined ? `${successes} / ${episodes.length} 回合${vlaEvaluation ? '完成任务' : '存活至上限'}` : '成功字段未完整提供'}</small>}</div><div><span>平均回合奖励</span><strong>{number(meanReward, 3)}</strong></div><div><span>{evaluation ? '累计控制步' : '验证类型'}</span><strong className={evaluation ? '' : 'summary-text'}>{evaluation ? number(totalSteps, 0) : '环境冒烟测试'}</strong></div></div>
    {evaluation && coverage < 1 && <p className="partial-evaluation-note">当前仅覆盖部分计划用例，上述成功率仅描述已记录回合，不能作为完整评测成绩。</p>}
    {vlaEvaluation && run.status === 'succeeded' && !!result.provenance?.action_trace && <p><a className="button secondary" href={`/api/runs/${encodeURIComponent(run.id)}/artifacts/policy-actions.jsonl`} download><ArrowDownToLine size={14}/>下载逐步动作记录</a></p>}
    <div className="table-scroll"><table className="run-table result-table"><thead><tr><th>回合</th><th>累计奖励</th><th>控制步数</th><th>{evaluation ? '协议成功' : '任务成功'}</th>{evaluation && <th>评测结论</th>}<th>环境终止</th><th>截断（Truncated）</th></tr></thead><tbody>{episodes.map((episode, index) => <tr key={`${episode.episode}-${index}`}><td className="mono">{episode.episode}</td><td className="mono">{number(episode.reward, 4)}</td><td className="mono">{episode.steps}</td><td>{typeof episode.success === 'boolean' ? episode.success ? '是' : '否' : '未定义'}</td>{evaluation && <td title={episode.policy_error || undefined}>{episode.outcome === 'POLICY_ERROR' ? '策略错误（有效失败）' : episode.outcome === 'SUCCESS' ? '成功' : episode.outcome ? '未达成协议目标' : '—'}</td>}<td>{episode.terminated ? '是' : '否'}</td><td>{episode.truncated ? '是' : '否'}</td></tr>)}</tbody></table></div>
    {(result.provenance || result.model_identity || result.evaluation_protocol || (evaluation && result.summary)) && <details className="provenance"><summary>{evaluation ? '查看模型身份、评测协议与执行来源' : '查看执行来源与版本信息'}</summary><pre>{JSON.stringify(evaluation ? {model_identity: result.model_identity, protocol: result.evaluation_protocol, summary: result.summary, provenance: result.provenance} : result.provenance, null, 2)}</pre></details>}
  </div>
}

function Trajectory({result}: {result?: RunResult | null}) {
  const points = useMemo(() => (result?.trajectory || []).filter(p => p.values?.length), [result])
  if (!points.length) return <Empty icon={Activity} title="暂无观测轨迹" text="执行器提供数值观测记录后，可在这里查看轨迹变化；不生成模拟曲线。"/>
  const channels = Math.min(6, Math.max(...points.map(p => p.values.length)))
  const colors = ['#7360dd', '#2384cb', '#28a182', '#e9a13d', '#cb5e9d', '#64748b']
  const width = 900, height = 230, pad = 28
  const minStep = Math.min(...points.map(p => p.step)), maxStep = Math.max(...points.map(p => p.step))
  return <div className="trajectory-view"><div className="chart-heading"><div><strong>数值观测随控制步变化</strong><p>首回合观测，最多显示前 6 个分量；各维度独立缩放，仅展示执行器记录的数据。</p></div><span className="count-badge">{points.length} 个采样点</span></div><svg className="trajectory-chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`包含 ${points.length} 个真实采样点的观测轨迹折线图`}>{[0, 1, 2, 3, 4].map(i => <line key={i} x1={pad} y1={pad + i * (height - 2 * pad) / 4} x2={width - pad} y2={pad + i * (height - 2 * pad) / 4} stroke="#edf0f5" strokeDasharray="4 4"/>)}{Array.from({length: channels}, (_, c) => { const values = points.map(p => p.values[c]).filter(Number.isFinite); if (!values.length) return null; const min = Math.min(...values), max = Math.max(...values); const data = points.filter(p => Number.isFinite(p.values[c])).map(p => `${pad + (p.step - minStep) / (maxStep - minStep || 1) * (width - pad * 2)},${max === min ? height / 2 : height - pad - (p.values[c] - min) / (max - min) * (height - pad * 2)}`).join(' '); return <polyline key={c} points={data} stroke={colors[c]} fill="none" strokeWidth="2" strokeLinejoin="round"/> })}<text x={pad} y={height - 5} fontSize="11" fill="#8b93a3">step {minStep}</text><text x={width - pad} y={height - 5} fontSize="11" textAnchor="end" fill="#8b93a3">step {maxStep}</text></svg><div className="chart-legend">{Array.from({length: channels}, (_, c) => <span key={c}><i style={{backgroundColor: colors[c]}}/>观测 [{c}]</span>)}</div></div>
}

function SystemPanel({system, benchmarks, refresh, showNotice}: {system: SystemInfo; benchmarks: Benchmark[]; refresh: () => Promise<void>; showNotice: (message: string, error?: boolean) => void}) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)
  const detectedRef = useRef<Record<string, {python: string; source_path: string}>>({})
  detectedRef.current = Object.fromEntries([...new Set([...benchmarks.flatMap(b => b.backends.map(backend => backend.runtime_id).filter((id): id is string => !!id)), ...Object.keys(generationRuntimeNames)])].map(id => { const detected = system.runtimes?.find(runtime => runtime.id === id); return [id, {python: detected?.python || '', source_path: detected?.source_path || ''}] }))
  const load = useCallback(async () => { try { const configured = await api<Settings>('/settings'); setSettings({runtimes: {...detectedRef.current, ...Object.fromEntries(Object.entries(configured.runtimes).filter(([id]) => id in detectedRef.current))}}); setError(''); setDirty(false) } catch (e) { setError(e instanceof Error ? e.message : '配置读取失败') } }, [])
  useEffect(() => { void load() }, [load])
  const update = (id: string, key: string, value: string) => { setSettings(current => current ? {...current, runtimes: {...current.runtimes, [id]: {...current.runtimes[id], [key]: value}}} : current); setDirty(true) }
  const save = async (e: React.FormEvent) => { e.preventDefault(); if (!settings || saving) return; setSaving(true); try { await api('/settings', {method: 'PUT', body: JSON.stringify(settings)}); await api('/system?refresh=true'); await refresh(); await load(); showNotice('运行时配置已保存，环境能力已重新检测') } catch (e) { showNotice(e instanceof Error ? e.message : '保存配置失败', true) } finally { setSaving(false) } }
  const entries = Object.entries(settings?.runtimes || {})
  return <div className="system-grid"><section className="section-panel hardware-panel"><div className="section-heading"><div><h2><Gauge size={18}/>硬件与系统</h2><p>本机服务的最近硬件快照</p></div><span className="badge status-succeeded"><span className="status-dot"/>{system.runtime_inspection && !system.runtime_inspection.checked_at ? '基础信息' : '已检测'}</span></div><div className="hardware-list"><div><span className="hardware-icon blue"><Cpu size={20}/></span><div><strong>CPU</strong><small>{system.platform || '系统信息不可用'}</small></div><b>{system.cpu_count ?? '—'} <small>线程</small></b></div><div><span className="hardware-icon purple"><HardDrive size={20}/></span><div><strong>系统内存</strong><small>可用 {number(system.memory_available_gb)} GB</small></div><b>{number(system.memory_total_gb)} <small>GB</small></b></div><div><span className="hardware-icon green"><Layers3 size={20}/></span><div><strong>GPU</strong><small>{system.runtime_inspection && !system.runtime_inspection.checked_at ? 'GPU 信息尚未检查' : system.gpus?.map(g => `${g.name}${g.memory_total_mb ? ` · ${number(g.memory_total_mb / 1024)} GB` : ''}`).join(' / ') || '未检测到可用 GPU'}</small></div><b>{system.runtime_inspection && !system.runtime_inspection.checked_at ? '—' : system.gpu_available ? system.gpus?.length || 0 : 0} <small>块</small></b></div><div><span className="hardware-icon orange"><Terminal size={20}/></span><div><strong>控制面 Python</strong><small>各仿真器使用独立的运行时环境</small></div><b className="python-version">{system.python_version || '—'}</b></div></div>{system.gpu_error && <div className="hardware-note"><CircleHelp size={15}/><span>{system.gpu_error}</span></div>}<div className="system-info-card"><ShieldCheck size={18}/><p>环境就绪状态按已配置的解释器与依赖检测。真实运行结果以 Worker 日志为准。</p></div></section>
    <section className="section-panel runtime-panel"><div className="section-heading"><div><h2><Settings2 size={18}/>运行时配置</h2><p>独立解释器，隔离各引擎依赖</p></div>{dirty && <span className="unsaved-label">有未保存更改</span>}</div>{error ? <div className="runtime-error"><p>{error}</p><button className="button secondary" onClick={() => void load()}><RefreshCw size={14}/>重新读取</button></div> : !settings ? <div className="inline-loading"><LoaderCircle size={18} className="spin"/>读取运行时配置…</div> : <form onSubmit={e => void save(e)}><div className="runtime-configs">{entries.map(([id, config]) => { const matching = benchmarks.flatMap(b => b.backends.map(backend => ({benchmark: b, backend}))).filter(x => x.backend.runtime_id === id || x.benchmark.id === id); const available = matching.some(x => x.backend.available); return <fieldset className="runtime-config" key={id}><legend><span className="runtime-name"><Box size={16}/>{generationRuntimeNames[id] || matching[0]?.benchmark.name || id}</span><span className={`availability ${available ? 'available' : ''}`}><span/>{id in generationRuntimeNames ? '按生成配方验收' : system.runtime_inspection && !system.runtime_inspection.checked_at ? '尚未检查' : available ? '上次检查可运行' : '待配置 / 检测'}</span></legend><label className="field">Python 解释器路径<input className="path-input" value={String(config.python || '')} onChange={e => update(id, 'python', e.target.value)} placeholder={id in generationRuntimeNames ? '留空使用默认生成环境' : '/path/to/environment/bin/python'} autoComplete="off" spellCheck={false}/></label>{!(id in generationRuntimeNames) && <label className="field">源码目录<input className="path-input" value={String(config.source_path || '')} onChange={e => update(id, 'source_path', e.target.value)} placeholder="/path/to/benchmark（如需要）" autoComplete="off" spellCheck={false}/></label>}{id in generationRuntimeNames && <p className="runtime-reason">修改解释器后需重新验收对应生成配方。</p>}{matching.find(x => !x.backend.available && x.backend.reason) && <p className="runtime-reason">{matching.find(x => !x.backend.available && x.backend.reason)?.backend.reason}</p>}</fieldset> })}{!entries.length && <Empty icon={Settings2} title="暂无运行时配置" text="服务未返回可配置的运行时，请检查后端配置。"/>}</div>{entries.length > 0 && <div className="settings-actions"><span>{dirty ? '保存后重新检测本机环境' : <><Check size={14}/>配置已同步</>}</span><button type="submit" className="button primary" disabled={saving || !dirty}>{saving ? <LoaderCircle size={15} className="spin"/> : <Save size={15}/>} {saving ? '保存并检测中…' : '保存并检查'}</button></div>}</form>}</section>
  </div>
}
