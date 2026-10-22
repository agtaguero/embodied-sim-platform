import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Activity, ArrowDownToLine, ArrowRight, ArrowUpRight, Box, BrainCircuit, Check, CheckCircle2, ChevronRight, CircleHelp, Clock3, Cpu, Database, FlaskConical, Gauge, HardDrive, Layers3, LayoutDashboard, LoaderCircle, Menu, Play, Plus, RefreshCw, Save, Search, Settings2, ShieldCheck, Square, Terminal, Video, Workflow, X, XCircle } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'
import { api } from './api'
import RunMedia from './RunMedia'
import ModelCenter from './ModelCenter'
import type { Benchmark, CaptureMode, CreateRun, LogLine, Overview, Run, RunResult, Settings, SystemInfo } from './api'

type Tab = 'overview' | 'benchmarks' | 'models' | 'runs' | 'system'
const tabs: {id: Tab; name: string; icon: LucideIcon; subtitle: string}[] = [
  {id: 'overview', name: '总览', icon: LayoutDashboard, subtitle: '工作台'},
  {id: 'benchmarks', name: 'Benchmark', icon: Layers3, subtitle: '基准目录'},
  {id: 'models', name: '模型与训练', icon: BrainCircuit, subtitle: '真实模型链路'},
  {id: 'runs', name: '运行记录', icon: Activity, subtitle: '实验与结果'},
  {id: 'system', name: '本机环境', icon: Cpu, subtitle: '运行时配置'},
]
const statusLabels: Record<Run['status'], string> = {queued: '排队中', running: '运行中', succeeded: '已完成', failed: '失败', cancelled: '已取消'}
const formatTime = (value?: string) => value && Number.isFinite(new Date(value).getTime()) ? new Date(value).toLocaleString('zh-CN', {month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false}) : '—'
const number = (value?: number, digits = 1) => typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString('zh-CN', {maximumFractionDigits: digits}) : '—'
const isModelEvaluation = (run: Run) => run.purpose === 'model_evaluation' || run.result?.validation_kind === 'model_evaluation'
const isActive = (run: Run) => run.status === 'running' || run.status === 'queued'

function Status({status}: {status: Run['status']}) { return <span className={`badge status-${status}`}><span className="status-dot" />{statusLabels[status] || status}</span> }
function Empty({icon: Icon = Box, title, text}: {icon?: LucideIcon; title: string; text: string}) { return <div className="empty-state"><span className="empty-icon"><Icon size={25}/></span><strong>{title}</strong><p>{text}</p></div> }
function Metric({icon: Icon, label, value, suffix, note, color}: {icon: LucideIcon; label: string; value: string | number; suffix?: string; note: string; color: string}) { return <div className="metric-card"><div className="metric-top"><span>{label}</span><span className={`metric-icon ${color}`}><Icon size={17}/></span></div><div className="metric-value">{value}<small>{suffix}</small></div><div className="metric-note">{note}</div></div> }

export default function App() {
  const [tab, setTab] = useState<Tab>('overview')
  const [overview, setOverview] = useState<Overview | null>(null)
  const [loading, setLoading] = useState(true)
  const [connectionError, setConnectionError] = useState('')
  const [notice, setNotice] = useState<{message: string; error?: boolean} | null>(null)
  const [selectedBenchmark, setSelectedBenchmark] = useState('')
  const [selectedRun, setSelectedRun] = useState<Run | null>(null)
  const [logs, setLogs] = useState<LogLine[]>([])
  const [logError, setLogError] = useState('')
  const [mobileNav, setMobileNav] = useState(false)
  const [search, setSearch] = useState('')
  const [runFilter, setRunFilter] = useState('all')
  const [refreshing, setRefreshing] = useState(false)
  const [modelsRefreshToken, setModelsRefreshToken] = useState(0)
  const detailRef = useRef<HTMLElement>(null)
  const benchmarks = overview?.benchmarks || []
  const runs = overview?.runs || []
  const system = overview?.system || {}
  const showNotice = useCallback((message: string, error = false) => setNotice({message, error}), [])
  const refresh = useCallback(async () => {
    try { const data = await api<Overview>('/overview'); setOverview(data); setConnectionError('') }
    catch (error) { setConnectionError(error instanceof Error ? error.message : '无法连接本地服务') }
    finally { setLoading(false) }
  }, [])
  useEffect(() => { void refresh(); const timer = window.setInterval(() => void refresh(), 5000); return () => window.clearInterval(timer) }, [refresh])
  useEffect(() => { if (!notice) return; const timer = window.setTimeout(() => setNotice(null), 6500); return () => window.clearTimeout(timer) }, [notice])
  useEffect(() => { if (benchmarks.length && !benchmarks.some(b => b.id === selectedBenchmark)) setSelectedBenchmark((benchmarks.find(b => b.backends.some(x => x.available)) || benchmarks[0]).id) }, [benchmarks, selectedBenchmark])
  const selectedId = selectedRun?.id
  useEffect(() => {
    if (!selectedId) return
    let disposed = false, polling = false, cursor = 0
    setLogs([]); setLogError('')
    const poll = async () => {
      if (polling) return
      polling = true
      const results = await Promise.allSettled([api<Run>(`/runs/${selectedId}`), api<{lines: LogLine[]; cursor: number}>(`/runs/${selectedId}/logs?cursor=${cursor}`)])
      polling = false
      if (disposed) return
      if (results[0].status === 'fulfilled') setSelectedRun(results[0].value)
      if (results[1].status === 'fulfilled') { const incoming = results[1].value; cursor = incoming.cursor || cursor; setLogs(current => [...current, ...(incoming.lines || [])].slice(-1000)); setLogError('') }
      else setLogError(results[1].reason instanceof Error ? results[1].reason.message : '日志暂时不可用')
    }
    void poll(); const timer = window.setInterval(() => void poll(), 2000)
    return () => { disposed = true; window.clearInterval(timer) }
  }, [selectedId])

  const navigate = (next: Tab) => { setTab(next); setMobileNav(false); setSearch('') }
  const selectRun = (run: Run) => { setSelectedRun(run); window.setTimeout(() => detailRef.current?.scrollIntoView({behavior: 'smooth', block: 'start'}), 80) }
  const manualRefresh = async () => { setModelsRefreshToken(value => value + 1); setRefreshing(true); await refresh(); setRefreshing(false) }
  const createFromBenchmark = (b: Benchmark) => { setSelectedBenchmark(b.id); navigate(b.backends.some(x => x.available) ? 'overview' : 'system'); if (b.backends.some(x => x.available)) window.setTimeout(() => document.getElementById('create-run')?.scrollIntoView({behavior: 'smooth', block: 'center'}), 80) }
  const onCreated = async (run: Run) => { setSelectedRun(run); if (isModelEvaluation(run)) navigate('runs'); await refresh(); showNotice(isModelEvaluation(run) ? '固定协议模型评测已提交，可查看真实画面与结果' : '运行已提交，可在下方查看实时日志'); window.setTimeout(() => detailRef.current?.scrollIntoView({behavior: 'smooth', block: 'start'}), 80) }
  const cancel = async (run: Run) => { try { await api(`/runs/${run.id}/cancel`, {method: 'POST'}); await refresh(); const updated = await api<Run>(`/runs/${run.id}`); setSelectedRun(updated); showNotice('已请求停止运行') } catch (error) { showNotice(error instanceof Error ? error.message : '停止失败', true) } }
  const available = benchmarks.filter(b => b.backends.some(x => x.available)).length
  const active = runs.filter(isActive).length
  const completed = runs.filter(r => r.status === 'succeeded').length
  const filteredBenchmarks = benchmarks.filter(b => `${b.name} ${b.description} ${b.tags?.join(' ')}`.toLowerCase().includes(search.toLowerCase()))
  const filteredRuns = runs.filter(r => (runFilter === 'all' || r.status === runFilter) && `${r.id} ${r.benchmark_id} ${r.task_id}`.toLowerCase().includes(search.toLowerCase()))

  return <div className="app-shell">
    {mobileNav && <button className="nav-scrim" aria-label="收起导航" onClick={() => setMobileNav(false)}/>}
    <aside className={`sidebar ${mobileNav ? 'is-open' : ''}`}>
      <a className="brand" href="#" onClick={e => {e.preventDefault(); navigate('overview')}}><span className="brand-mark"><Box size={23} strokeWidth={1.65}/></span><span>SIM<span className="brand-light">LAB</span><small>具身仿真工作台</small></span></a>
      <div className="workspace"><span className="workspace-icon">L</span><div>本地工作空间<small>Local workspace</small></div><span className="workspace-status" title="本地模式"/></div>
      <div className="nav-caption">WORKSPACE</div>
      <nav aria-label="主导航">{tabs.map(item => <button key={item.id} className={`nav-item ${tab === item.id ? 'active' : ''}`} onClick={() => navigate(item.id)} aria-current={tab === item.id ? 'page' : undefined}><item.icon size={19}/><span>{item.name}</span>{item.id === 'runs' && active > 0 ? <span className="nav-count">{active}</span> : tab === item.id && <span className="nav-active-dot"/>}</button>)}</nav>
      <div className="sidebar-lab"><FlaskConical size={21}/><strong>让每次实验可追溯</strong><p>固定任务、后端与随机种子，<br/>保留真实运行过程与结果。</p><span>LOCAL EXECUTION <ArrowUpRight size={12}/></span></div>
      <div className="sidebar-footer"><span className={`connection-dot ${connectionError ? 'offline' : ''}`}/><span>{connectionError ? '本地服务连接异常' : loading ? '正在连接本地服务' : '本地执行服务已连接'}</span><small>v0.10.0-dev</small></div>
    </aside>

    <div className="main-shell">
      <header className="topbar"><div className="breadcrumb"><button className="icon-button mobile-menu" aria-label="打开导航" onClick={() => setMobileNav(true)}><Menu size={21}/></button><span>工作空间</span><ChevronRight size={14}/><strong>{tabs.find(t => t.id === tab)?.name}</strong></div><div className="topbar-right"><span className="local-badge"><span/> 本机运行</span><span className="topbar-divider"/><span className="user-avatar">L</span></div></header>
      <main>
        <div className="page-heading"><div><div className="eyebrow">SIMULATION WORKSPACE</div><h1>{tab === 'overview' ? '仿真实验，从这里开始' : tab === 'benchmarks' ? 'Benchmark 目录' : tab === 'models' ? '模型与训练' : tab === 'runs' ? '运行记录' : '本机运行环境'}</h1><p>{tab === 'overview' ? '选择环境，发起验证，让每一次运行都有迹可循。' : tab === 'benchmarks' ? '发现可运行的任务，了解每个 Benchmark 的引擎与环境要求。' : tab === 'models' ? '安装公开 VLA 或训练控制基线，验证权重，并在固定用例上评估表现。' : tab === 'runs' ? '查看环境检查与模型评测的进度、录像和真实结果。' : '检查硬件能力，并配置独立的 Python 环境与 Benchmark 源码。'}</p></div><button className="button secondary refresh-button" disabled={refreshing} onClick={() => void manualRefresh()}><RefreshCw size={15} className={refreshing ? 'spin' : ''}/>刷新状态</button></div>

        {connectionError && <div className="alert error" role="alert"><XCircle size={18}/><div><strong>无法更新工作台数据</strong><p>{connectionError}。请确认本地 API 服务已启动。{overview ? '当前显示上次成功获取的数据。' : ''}</p></div><button className="text-button" onClick={() => void manualRefresh()}>重试</button></div>}
        <div className="notice-banner"><ShieldCheck size={17}/><span><strong>两类运行证据</strong><span className="banner-separator">·</span>环境检查验证引擎链路；模型评测使用固定检查点与案例协议。</span><span className="banner-tag">TRACEABLE RUNS</span></div>

        {loading ? <div className="loading-surface"><LoaderCircle size={26} className="spin"/><strong>正在读取本机环境</strong><span>加载 Benchmark 与运行记录…</span></div> : !overview ? <Empty icon={Workflow} title="等待本地服务连接" text="数据连接成功后，将显示真实 Benchmark、环境能力与运行记录。"/> : <>
          {(tab === 'overview' || tab === 'system') && <div className="metrics-grid">
            <Metric icon={Layers3} label="可运行 Benchmark" value={available} suffix={`/ ${benchmarks.length}`} note="已通过本机依赖检测" color="purple"/>
            <Metric icon={Activity} label="正在执行" value={active} suffix="个运行" note={active ? '运行日志持续更新中' : '执行队列空闲，等待新实验'} color="blue"/>
            <Metric icon={CheckCircle2} label="已完成运行" value={completed} suffix="次" note={`共记录 ${runs.length} 次检查与评测`} color="green"/>
            <Metric icon={Cpu} label="本机算力" value={system.cpu_count ?? '—'} suffix="CPU 线程" note={system.gpu_available ? `${system.gpus?.length || 0} 块 GPU 已检测` : '当前未检测到可用 GPU'} color="orange"/>
          </div>}

          {tab === 'overview' && <div className="workbench-grid"><div className="workbench-main"><section className="section-panel benchmark-panel"><div className="section-heading"><div><h2><Layers3 size={18}/>选择 Benchmark</h2><p>同一工作台，连接不同仿真环境</p></div><button className="text-button" onClick={() => navigate('benchmarks')}>查看全部 <ArrowRight size={14}/></button></div><div className="benchmark-grid">{benchmarks.slice(0, 4).map(b => <BenchmarkCard key={b.id} benchmark={b} selected={selectedBenchmark === b.id} onSelect={() => createFromBenchmark(b)}/>)}</div>{!benchmarks.length && <Empty title="暂无 Benchmark" text="服务尚未返回 Benchmark 目录，请检查后端配置。"/>}</section>
            <section className="section-panel recent-panel"><div className="section-heading"><div><h2><Clock3 size={18}/>最近运行</h2><p>真实进度与结果，自动同步</p></div><button className="text-button" onClick={() => navigate('runs')}>全部记录 <ArrowRight size={14}/></button></div><RunTable runs={runs.slice(0, 5)} benchmarks={benchmarks} selectedId={selectedId} onSelect={selectRun}/></section>
          </div><CreateRunPanel benchmarks={benchmarks} selected={selectedBenchmark} setSelected={setSelectedBenchmark} onCreated={onCreated} showNotice={showNotice} disabled={!!connectionError}/></div>}

          {tab === 'benchmarks' && <section className="section-panel directory-panel"><div className="section-heading"><div><h2>已注册 Benchmark <span className="count-badge">{benchmarks.length}</span></h2><p>仅已具备本地依赖的后端可提交运行</p></div><SearchInput value={search} onChange={setSearch} placeholder="搜索 Benchmark…"/></div><div className="benchmark-grid directory-grid">{filteredBenchmarks.map(b => <BenchmarkCard key={b.id} benchmark={b} onSelect={() => createFromBenchmark(b)}/>)}</div>{!filteredBenchmarks.length && <Empty icon={Search} title="没有匹配的 Benchmark" text="尝试其他名称，或检查后端目录配置。"/>}</section>}

          {tab === 'runs' && <section className="section-panel"><div className="section-heading runs-heading"><div><h2>全部运行 <span className="count-badge">{runs.length}</span></h2><p>选择一条记录，查看日志、轨迹和每回合结果</p></div><div className="table-filters"><label className="sr-only" htmlFor="run-status-filter">按运行状态筛选</label><select id="run-status-filter" value={runFilter} onChange={e => setRunFilter(e.target.value)}><option value="all">全部状态</option>{Object.entries(statusLabels).map(([value, name]) => <option key={value} value={value}>{name}</option>)}</select><SearchInput value={search} onChange={setSearch} placeholder="搜索运行 / 任务…"/></div></div><RunTable runs={filteredRuns} benchmarks={benchmarks} selectedId={selectedId} onSelect={selectRun}/></section>}

          {tab === 'models' && <ModelCenter onCreated={onCreated} showNotice={showNotice} refreshToken={modelsRefreshToken} benchmarks={benchmarks}/>}

          {tab === 'system' && <SystemPanel system={system} benchmarks={benchmarks} refresh={refresh} showNotice={showNotice}/>}

          {selectedRun && (tab === 'overview' || tab === 'runs') && <section ref={detailRef} className="section-panel run-detail"><RunDetail run={selectedRun} logs={logs} logError={logError} benchmarks={benchmarks} onCancel={() => void cancel(selectedRun)} onClose={() => setSelectedRun(null)}/></section>}
          <footer className="page-footer"><span><Box size={13}/> SIMLAB 本地仿真工作台</span><span>真实环境 · 可复现配置 · 可追溯结果</span></footer>
        </>}
      </main>
    </div>
    {notice && <div className={`toast ${notice.error ? 'toast-error' : ''}`} role={notice.error ? 'alert' : 'status'}>{notice.error ? <XCircle size={19}/> : <CheckCircle2 size={19}/>}<span>{notice.message}</span><button className="icon-button" aria-label="关闭提示" onClick={() => setNotice(null)}><X size={16}/></button></div>}
  </div>
}

function SearchInput({value, onChange, placeholder}: {value: string; onChange: (value: string) => void; placeholder: string}) { return <label className="search-input"><Search size={16}/><input aria-label={placeholder} placeholder={placeholder} value={value} onChange={e => onChange(e.target.value)}/></label> }

function BenchmarkCard({benchmark: b, selected, onSelect}: {benchmark: Benchmark; selected?: boolean; onSelect: () => void}) {
  const available = b.backends.some(x => x.available)
  const palette = /mujoco|gym|classic/i.test(b.id) ? 'blue' : /isaac/i.test(b.id) ? 'green' : /maniskill|sapien/i.test(b.id) ? 'orange' : 'purple'
  return <article className={`benchmark-card ${selected ? 'selected' : ''}`}><div className="benchmark-card-top"><span className={`benchmark-symbol ${palette}`}><Box size={23} strokeWidth={1.6}/></span><span className={`availability ${available ? 'available' : ''}`}><span/>{available ? '可运行' : '待配置'}</span></div><div className="benchmark-title"><h3>{b.name}</h3>{b.version && <span>{b.version}</span>}</div><p className="benchmark-description">{b.description || '连接本机环境，执行任务验证。'}</p><div className="benchmark-tags">{b.backends.map(backend => <span key={backend.id} title={backend.reason || backend.name}><span className={`engine-dot ${backend.available ? 'ready' : ''}`}/>{backend.name}</span>)}</div><div className="benchmark-card-bottom"><span>{b.tasks.length} 个任务 <span className="tiny-separator">/</span> {b.category || '环境验证'}</span><button onClick={onSelect} className={available ? 'card-action' : 'card-action muted'} aria-label={`${available ? '选择' : '配置'} ${b.name}`}>{available ? '创建运行' : '配置环境'}<ArrowUpRight size={14}/></button></div></article>
}

function CreateRunPanel({benchmarks, selected, setSelected, onCreated, showNotice, disabled}: {benchmarks: Benchmark[]; selected: string; setSelected: (id: string) => void; onCreated: (run: Run) => Promise<void>; showNotice: (message: string, error?: boolean) => void; disabled: boolean}) {
  const benchmark = benchmarks.find(b => b.id === selected)
  const [task, setTask] = useState('')
  const [backend, setBackend] = useState('')
  const [policy, setPolicy] = useState('')
  const [episodes, setEpisodes] = useState(1)
  const [steps, setSteps] = useState(200)
  const [seed, setSeed] = useState(42)
  const [initStateIndex, setInitStateIndex] = useState(0)
  const [captureMode, setCaptureMode] = useState<CaptureMode>('video')
  const [submitting, setSubmitting] = useState(false)
  const submissionRef = useRef<{body: string; key: string} | null>(null)
  useEffect(() => { setTask(benchmark?.tasks[0]?.id || ''); setBackend((benchmark?.backends.find(b => b.available) || benchmark?.backends[0])?.id || ''); setPolicy(benchmark?.policies[0]?.id || '') }, [selected, benchmark?.id])
  const selectedBackend = benchmark?.backends.find(b => b.id === backend)
  const ready = selectedBackend?.available && task && policy && !disabled
  const submit = async (e: React.FormEvent) => {
    e.preventDefault(); if (!ready || submitting) return
    const body: CreateRun = {benchmark_id: selected, task_id: task, backend_id: backend, policy_id: policy, episodes, max_steps: steps, seed, capture_mode: captureMode, ...(selected === 'libero' ? {init_state_index: initStateIndex} : {})}
    const serialized = JSON.stringify(body)
    if (submissionRef.current?.body !== serialized) submissionRef.current = {body: serialized, key: crypto.randomUUID()}
    setSubmitting(true)
    try { const run = await api<Run>('/runs', {method: 'POST', body: serialized, headers: {'Idempotency-Key': submissionRef.current.key}}); submissionRef.current = null; await onCreated(run) }
    catch (error) { showNotice(error instanceof Error ? error.message : '创建运行失败', true) }
    finally { setSubmitting(false) }
  }
  return <aside className="create-panel section-panel" id="create-run"><div className="create-heading"><span className="create-icon"><Plus size={20}/></span><div><h2>创建新运行</h2><p>配置一个可复现的环境实验</p></div></div><form onSubmit={e => void submit(e)}><div className="form-section-label"><span>01</span> 环境与任务</div><label className="field">Benchmark<select value={selected} onChange={e => setSelected(e.target.value)} required disabled={!benchmarks.length}>{!benchmarks.length && <option value="">暂无可用目录</option>}{benchmarks.map(b => <option key={b.id} value={b.id}>{b.name}</option>)}</select></label><label className="field">任务<select value={task} onChange={e => setTask(e.target.value)} required>{!benchmark?.tasks.length && <option value="">暂无任务</option>}{benchmark?.tasks.map(t => <option key={t.id} value={t.id}>{t.name}</option>)}</select></label><label className="field">物理后端<select value={backend} onChange={e => setBackend(e.target.value)} required>{!benchmark?.backends.length && <option value="">暂无后端</option>}{benchmark?.backends.map(b => <option key={b.id} value={b.id} disabled={!b.available}>{b.name}{b.available ? '' : ' · 待配置'}</option>)}</select></label>{selectedBackend && <div className={`backend-hint ${selectedBackend.available ? '' : 'warning'}`}><span className="status-dot"/>{selectedBackend.available ? '本机环境就绪，可执行真实任务' : selectedBackend.reason || '请先完成本机运行环境配置'}</div>}
      <div className="form-divider"/><div className="form-section-label"><span>02</span> 运行参数</div><label className="field">策略<select value={policy} onChange={e => setPolicy(e.target.value)} required>{!benchmark?.policies.length && <option value="">暂无策略</option>}{benchmark?.policies.map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select></label><div className="form-row"><label className="field">回合数<input type="number" min={1} max={50} value={episodes} onChange={e => setEpisodes(Number(e.target.value))} required/></label><label className="field">每回合步数<input type="number" min={1} max={2000} value={steps} onChange={e => setSteps(Number(e.target.value))} required/></label></div><label className="field">随机种子 <span className="field-extra">Seed</span><input type="number" min={0} max={2147483647} value={seed} onChange={e => setSeed(Number(e.target.value))} required/></label>{selected === 'libero' && <label className="field capture-field">官方初始状态索引<select value={initStateIndex} onChange={e => setInitStateIndex(Number(e.target.value))} required>{Array.from({length: 50}, (_, index) => <option key={index} value={index}>索引 {index}</option>)}</select><small>LIBERO 官方参考初始状态，范围 0–49；每个回合均使用所选索引。</small></label>}<label className="field capture-field">画面采集<select value={captureMode} onChange={e => setCaptureMode(e.target.value as CaptureMode)}><option value="video">视频录制＋实时预览</option><option value="preview">仅实时预览</option><option value="none">不采集画面</option></select><small>{captureMode === 'video' ? '原生渲染，按回合保存可回放的视频。' : captureMode === 'preview' ? '显示引擎最新画面，不录制视频。' : '仅执行环境与记录数值结果。'}</small></label><div className="form-info"><CircleHelp size={15}/><span>固定种子和配置便于复现实验；不同引擎的结果不能直接等同。</span></div><button className="button primary launch-button" type="submit" disabled={!ready || submitting}>{submitting ? <LoaderCircle size={16} className="spin"/> : <Play size={16} fill="currentColor"/>}{submitting ? '正在创建…' : '启动环境验证'}{!submitting && <span>↗</span>}</button><p className="launch-caption"><ShieldCheck size={12}/> 在本机独立进程中执行</p></form></aside>
}

function RunTable({runs, benchmarks, selectedId, onSelect}: {runs: Run[]; benchmarks: Benchmark[]; selectedId?: string; onSelect: (run: Run) => void}) {
  if (!runs.length) return <Empty icon={Workflow} title="还没有运行记录" text="选择一个已就绪的 Benchmark，创建环境检查，或到模型中心发起固定协议评测。"/>
  return <div className="table-scroll"><table className="run-table"><thead><tr><th>任务 / 运行</th><th>状态</th><th>回合</th><th>创建时间</th><th><span className="sr-only">操作</span></th></tr></thead><tbody>{runs.map(run => <tr key={run.id} className={selectedId === run.id ? 'selected-row' : ''}><td><button className="run-name" onClick={() => onSelect(run)}>{benchmarks.find(b => b.id === run.benchmark_id)?.name || run.benchmark_id}<small>{isModelEvaluation(run) ? '模型评测' : '环境检查'} · {run.task_id} <span>· {run.id.slice(-8)}</span></small></button></td><td><Status status={run.status}/></td><td className="mono">{run.completed_episodes ?? run.result?.episodes?.length ?? 0}<span className="muted"> / {run.episodes}</span></td><td className="table-time">{formatTime(run.created_at)}</td><td><button className="icon-button" aria-label={`查看运行 ${run.id}`} onClick={() => onSelect(run)}><ArrowUpRight size={17}/></button></td></tr>)}</tbody></table></div>
}

function RunDetail({run, logs, logError, benchmarks, onCancel, onClose}: {run: Run; logs: LogLine[]; logError: string; benchmarks: Benchmark[]; onCancel: () => void; onClose: () => void}) {
  const [view, setView] = useState<'media'|'logs'|'results'|'trajectory'>(run.capture_mode && run.capture_mode !== 'none' ? 'media' : 'logs')
  const [stopping, setStopping] = useState(false)
  useEffect(() => { setView(run.capture_mode && run.capture_mode !== 'none' ? 'media' : 'logs'); setStopping(false) }, [run.id])
  const completed = run.completed_episodes ?? run.result?.episodes?.length ?? 0
  const progress = Math.min(100, Math.max(0, run.episodes ? completed / run.episodes * 100 : 0))
  const download = () => { const blob = new Blob([JSON.stringify(run, null, 2)], {type: 'application/json'}); const url = URL.createObjectURL(blob); const anchor = document.createElement('a'); anchor.href = url; anchor.download = `${run.id}.json`; anchor.click(); window.setTimeout(() => URL.revokeObjectURL(url), 1000) }
  return <><div className="section-heading detail-heading"><div><div className="detail-kicker">{isModelEvaluation(run) ? 'MODEL EVALUATION' : 'ENVIRONMENT CHECK'} <span className="mono">{run.id}</span></div><h2>{benchmarks.find(b => b.id === run.benchmark_id)?.name || run.benchmark_id}<ChevronRight size={16}/><span>{run.task_id}</span><Status status={run.status}/></h2></div><div className="detail-actions">{isActive(run) && <button className="button danger-outline" disabled={stopping} onClick={() => {setStopping(true); onCancel(); window.setTimeout(() => setStopping(false), 2000)}}><Square size={13}/>{stopping ? '正在停止…' : '停止'}</button>}<button className="button secondary" onClick={download}><ArrowDownToLine size={14}/>导出记录</button><button className="icon-button" aria-label="关闭运行详情" onClick={onClose}><X size={18}/></button></div></div><div className="run-config-strip"><span>后端 <b>{run.backend_id}</b></span><span>{isModelEvaluation(run) ? '模型' : '策略'} <b>{run.model_id || run.policy_id}</b></span><span>Seed <b>{run.seed}</b></span>{run.benchmark_id === 'libero' && <span>官方初始状态 <b>{run.init_state_index ?? 0}</b></span>}<span>步数上限 <b>{run.max_steps}</b></span><span>开始 <b>{formatTime(run.started_at)}</b></span><span>结束 <b>{formatTime(run.finished_at)}</b></span></div><div className="run-progress"><span>回合进度</span><div className="progress-track"><div style={{width: `${progress}%`}}/></div><span className="mono">{completed} / {run.episodes}</span></div>{run.error && <div className="run-error" role="alert"><XCircle size={16}/><span>{run.error}</span></div>}
    <div className="detail-tabs" role="tablist" aria-label="运行详情视图">{[{id: 'media', name: '画面与回放', icon: Video}, {id: 'logs', name: '运行日志', icon: Terminal}, {id: 'results', name: '回合结果', icon: Database}, {id: 'trajectory', name: '观测轨迹', icon: Activity}].map(item => <button key={item.id} role="tab" aria-selected={view === item.id} onClick={() => setView(item.id as typeof view)} className={view === item.id ? 'active' : ''}><item.icon size={15}/>{item.name}{item.id === 'logs' && isActive(run) && <span className="live-dot"/>}</button>)}<span className="detail-disclaimer">{isModelEvaluation(run) ? run.benchmark_id === 'libero' ? '固定初态评测 · LIBERO-10 VLA' : '固定协议评测 · 连续控制基线' : '环境验证 · 非模型评分'}</span></div>
    <div className="detail-body" role="tabpanel">{view === 'logs' && <div className="log-terminal"><div className="terminal-top"><span><span/><span/><span/></span><small>worker / stdout & stderr</small><span className="terminal-live">{isActive(run) ? 'LIVE' : 'LOG'}</span></div>{logError ? <div className="terminal-empty">日志读取失败：{logError}</div> : !logs.length ? <div className="terminal-empty">{isActive(run) ? '正在等待 Worker 输出日志…' : '本次运行没有日志输出。'}</div> : <div className="log-lines" tabIndex={0} aria-label="运行日志内容">{logs.slice(-300).map((line, i) => <div className={`log-line level-${line.level?.toLowerCase()}`} key={`${i}-${line.time}`}><time>{line.time ? line.time.includes('T') ? new Date(line.time).toLocaleTimeString('zh-CN', {hour12: false}) : line.time : '—'}</time><span className="log-level">{line.level || 'INFO'}</span><span>{line.message}</span></div>)}</div>}</div>}
      {view === 'media' && <RunMedia key={run.id} run={run}/>} {view === 'results' && <Results run={run}/>} {view === 'trajectory' && <Trajectory result={run.result}/>}
    </div></>
}

function Results({run}: {run: Run}) {
  const result = run.result
  if (!result?.episodes?.length) return <Empty icon={Database} title="暂无回合结果" text="运行完成并生成结果后，将显示每个回合的真实奖励、步数与终止原因。"/>
  const episodes = result.episodes
  const totalSteps = episodes.reduce((sum, episode) => sum + episode.steps, 0)
  const meanReward = episodes.reduce((sum, episode) => sum + episode.reward, 0) / episodes.length
  const evaluation = isModelEvaluation(run)
  const vlaEvaluation = evaluation && run.benchmark_id === 'libero'
  const coverage = run.episodes ? episodes.length / run.episodes : 0
  const successes = episodes.filter(episode => episode.success === true).length
  const successDefined = episodes.every(episode => typeof episode.success === 'boolean')
  return <div className="results-view">
    {evaluation && <div className="evaluation-result-context"><ShieldCheck size={19}/><div><strong>{vlaEvaluation ? '固定初态模型评测 · LIBERO-10 VLA' : '固定协议模型评测 · 连续控制基线'}</strong><p>{vlaEvaluation ? `任务成功由原生 LIBERO 条件判定；最多 ${run.max_steps} 个策略动作步。结果仅覆盖所选任务与初态，不等同于完整 LIBERO-10 成绩。` : `成功定义为存活至 ${run.max_steps} 个控制步；采用平台协议，不等同于官方 success 指标。`}</p><code>模型 {run.model_id || String(result.model_identity?.model_id || '身份见来源记录')} · {run.task_id}</code></div><span className={`coverage-badge ${coverage >= 1 ? 'complete' : ''}`}>{coverage >= 1 ? '用例已覆盖' : '部分结果'}</span></div>}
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
  detectedRef.current = Object.fromEntries([...new Set(benchmarks.flatMap(b => b.backends.map(backend => backend.runtime_id).filter((id): id is string => !!id)))].map(id => { const detected = system.runtimes?.find(runtime => runtime.id === id); return [id, {python: detected?.available ? detected.python || '' : '', source_path: detected?.available ? detected.source_path || '' : ''}] }))
  const load = useCallback(async () => { try { const configured = await api<Settings>('/settings'); setSettings({runtimes: {...detectedRef.current, ...Object.fromEntries(Object.entries(configured.runtimes).filter(([id]) => id in detectedRef.current))}}); setError(''); setDirty(false) } catch (e) { setError(e instanceof Error ? e.message : '配置读取失败') } }, [])
  useEffect(() => { void load() }, [load])
  const update = (id: string, key: string, value: string) => { setSettings(current => current ? {...current, runtimes: {...current.runtimes, [id]: {...current.runtimes[id], [key]: value}}} : current); setDirty(true) }
  const save = async (e: React.FormEvent) => { e.preventDefault(); if (!settings || saving) return; setSaving(true); try { await api('/settings', {method: 'PUT', body: JSON.stringify(settings)}); await refresh(); await load(); showNotice('运行时配置已保存，环境能力已重新检测') } catch (e) { showNotice(e instanceof Error ? e.message : '保存配置失败', true) } finally { setSaving(false) } }
  const entries = Object.entries(settings?.runtimes || {})
  return <div className="system-grid"><section className="section-panel hardware-panel"><div className="section-heading"><div><h2><Gauge size={18}/>硬件与系统</h2><p>由本机服务实时检测</p></div><span className="badge status-succeeded"><span className="status-dot"/>已检测</span></div><div className="hardware-list"><div><span className="hardware-icon blue"><Cpu size={20}/></span><div><strong>CPU</strong><small>{system.platform || '系统信息不可用'}</small></div><b>{system.cpu_count ?? '—'} <small>线程</small></b></div><div><span className="hardware-icon purple"><HardDrive size={20}/></span><div><strong>系统内存</strong><small>可用 {number(system.memory_available_gb)} GB</small></div><b>{number(system.memory_total_gb)} <small>GB</small></b></div><div><span className="hardware-icon green"><Layers3 size={20}/></span><div><strong>GPU</strong><small>{system.gpus?.map(g => `${g.name}${g.memory_total_mb ? ` · ${number(g.memory_total_mb / 1024)} GB` : ''}`).join(' / ') || '未检测到可用 GPU'}</small></div><b>{system.gpu_available ? system.gpus?.length || 0 : 0} <small>块</small></b></div><div><span className="hardware-icon orange"><Terminal size={20}/></span><div><strong>控制面 Python</strong><small>各仿真器使用独立的运行时环境</small></div><b className="python-version">{system.python_version || '—'}</b></div></div>{system.gpu_error && <div className="hardware-note"><CircleHelp size={15}/><span>{system.gpu_error}</span></div>}<div className="system-info-card"><ShieldCheck size={18}/><p>环境就绪状态按已配置的解释器与依赖检测。真实运行结果以 Worker 日志为准。</p></div></section>
    <section className="section-panel runtime-panel"><div className="section-heading"><div><h2><Settings2 size={18}/>运行时配置</h2><p>独立解释器，隔离各引擎依赖</p></div>{dirty && <span className="unsaved-label">有未保存更改</span>}</div>{error ? <div className="runtime-error"><p>{error}</p><button className="button secondary" onClick={() => void load()}><RefreshCw size={14}/>重新读取</button></div> : !settings ? <div className="inline-loading"><LoaderCircle size={18} className="spin"/>读取运行时配置…</div> : <form onSubmit={e => void save(e)}><div className="runtime-configs">{entries.map(([id, config]) => { const matching = benchmarks.flatMap(b => b.backends.map(backend => ({benchmark: b, backend}))).filter(x => x.backend.runtime_id === id || x.benchmark.id === id); const available = matching.some(x => x.backend.available); return <fieldset className="runtime-config" key={id}><legend><span className="runtime-name"><Box size={16}/>{matching[0]?.benchmark.name || id}</span><span className={`availability ${available ? 'available' : ''}`}><span/>{available ? '可运行' : '待配置 / 检测'}</span></legend><label className="field">Python 解释器路径<input className="path-input" value={String(config.python || '')} onChange={e => update(id, 'python', e.target.value)} placeholder="/path/to/environment/bin/python" autoComplete="off" spellCheck={false}/></label><label className="field">源码目录<input className="path-input" value={String(config.source_path || '')} onChange={e => update(id, 'source_path', e.target.value)} placeholder="/path/to/benchmark（如需要）" autoComplete="off" spellCheck={false}/></label>{matching.find(x => !x.backend.available && x.backend.reason) && <p className="runtime-reason">{matching.find(x => !x.backend.available && x.backend.reason)?.backend.reason}</p>}</fieldset> })}{!entries.length && <Empty icon={Settings2} title="暂无运行时配置" text="服务未返回可配置的运行时，请检查后端配置。"/>}</div>{entries.length > 0 && <div className="settings-actions"><span>{dirty ? '保存后重新检测本机环境' : <><Check size={14}/>配置已同步</>}</span><button type="submit" className="button primary" disabled={saving || !dirty}>{saving ? <LoaderCircle size={15} className="spin"/> : <Save size={15}/>} {saving ? '保存并检测中…' : '保存配置'}</button></div>}</form>}</section>
  </div>
}
