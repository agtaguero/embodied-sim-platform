import { lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  ArrowRight,
  Box,
  BrainCircuit,
  CheckCircle2,
  Cpu,
  FlaskConical,
  LayoutDashboard,
  LoaderCircle,
  Menu,
  Plus,
  RefreshCw,
  Workflow,
  X,
  XCircle,
} from 'lucide-react'
import { api } from './shared/api'
import { usePolledResource } from './shared/usePolledResource'
import { dataReturnParams } from './features/data/data-workspace-state'
import type { GenerationDestination, GenerationNavigation } from './features/generation/generation-navigation'
import ExecutionCapacityPanel from './features/runs/ExecutionCapacityPanel'
import { WarmupNotice } from './features/evaluation/EvaluationWarmup'
import {
  LogoutButton,
  ProjectSelector,
  useResourceRegistrationAllowed,
  useTaskRetryAvailable,
} from './features/auth/AccessGate'
import {
  navigateWorkspace,
  useWorkspaceRoute,
  workspaceHref,
  workspaceSections,
  isSceneEditorRoute,
  resourceNavigation,
  resourceNavParent,
  runHistoryFilters,
} from './shared/workspace-navigation'
import type { WorkspaceSection } from './shared/workspace-navigation'
import type { LogLine, Overview, Run, RuntimeInspection } from './shared/api'
import { formatTime, isActive } from './features/runs/run-presentation'
import { Empty } from './shared/EmptyState'
import { RunHistory } from './features/runs/RunHistory'
import { DeleteRunDialog } from './features/runs/DeleteRunDialog'
import { BatchPanel } from './features/runs/BatchPanel'
import { RunTable } from './features/runs/RunTable'
import { RunDetail } from './features/runs/RunDetail'
import { shown } from './shared/display'

// Each workspace section is its own chunk, fetched on first visit.
const ModelCenter = lazy(() => import('./features/models/ModelCenter'))
const GenerationCenter = lazy(() => import('./features/generation/GenerationCenter'))
const ResourceCenter = lazy(() => import('./features/resources/ResourceCenter'))
const DataAssetCenter = lazy(() => import('./features/data/DataAssetCenter'))

const NO_BENCHMARKS: Overview['benchmarks'] = []
const moduleCards = [
  {
    section: 'resources' as const,
    view: 'assets',
    name: '资产与场景',
    icon: Box,
    shortcuts: resourceNavigation,
  },
  {
    section: 'evaluation' as const,
    view: 'models',
    name: '模型评测',
    icon: BrainCircuit,
    shortcuts: ['models', 'protocols', 'comparisons'],
  },
  {
    section: 'data' as const,
    view: 'create',
    name: '数据合成',
    icon: FlaskConical,
    shortcuts: ['create', 'tasks', 'datasets'],
  },
]

const auxiliaryNav = [
  { section: 'runs' as const, view: 'history', name: '运行记录', icon: Activity },
  { section: 'system' as const, view: 'capacity', name: '执行资源', icon: Cpu },
]

function readGenerationContext(value: string | null): GenerationDestination | null {
  if (!value || value.length > 20000) return null
  try {
    const target = JSON.parse(value)
    if (!target || !['benchmark_id', 'task_id', 'task_name'].every((key) => typeof target[key] === 'string'))
      return null
    const entry = target.entrypoint
    if (!entry || !['recipe', 'official_source', 'dataset_import'].includes(entry.kind)) return null
    if (
      (entry.kind === 'recipe' && typeof entry.recipe_id !== 'string') ||
      (entry.kind === 'official_source' && typeof entry.source_id !== 'string')
    )
      return null
    for (const key of ['task_ref', 'instance_ref']) {
      const ref = entry[key]
      if (
        ref != null &&
        (ref.kind !== (key === 'task_ref' ? 'task' : 'instance') ||
          !['resource_id', 'version_id', 'content_sha256'].every(
            (field) => typeof ref[field] === 'string' && ref[field],
          ))
      )
        return null
    }
    return target as GenerationDestination
  } catch {
    return null
  }
}

export default function App() {
  const route = useWorkspaceRoute()
  const canRegisterResources = useResourceRegistrationAllowed()
  const canRetryImport = useTaskRetryAvailable()
  const { section, view } = route
  const visitedEvaluation = useRef(section === 'evaluation')
  if (section === 'evaluation') visitedEvaluation.current = true
  const contextValue = route.params.get('context')
  const navigationSequence = useRef(0)
  const generationNavigation = useMemo<GenerationNavigation | null>(() => {
    const target = readGenerationContext(contextValue)
    return target ? { ...target, requestId: ++navigationSequence.current } : null
  }, [contextValue])
  const invalidGenerationContext = contextValue !== null && !generationNavigation
  const rememberedRoutes = useRef(new Map<string, Record<string, string>>())
  const overviewEnabled = !['resources', 'data'].includes(section)
  useEffect(() => {
    if (section === 'data' && view === 'create' && route.params.get('method') === 'teleop')
      rememberedRoutes.current.delete('data/create')
    else rememberedRoutes.current.set(`${section}/${view}`, Object.fromEntries(route.params))
    setMobileNav(false)
  }, [route, section, view])
  // Filters and comparisons below the recipe wizard update the URL in place.
  const scrollDestination =
    section === 'data' &&
    view === 'create' &&
    !contextValue &&
    ['', 'recipe', 'choose'].includes(route.params.get('method') || '')
      ? 'recipe-index'
      : route
  useEffect(() => {
    window.scrollTo({ top: 0 })
  }, [scrollDestination])
  const {
    data: overview,
    setData: setOverview,
    loading,
    error: connectionError,
    refresh,
  } = usePolledResource<Overview>('/overview', { enabled: overviewEnabled, intervalMs: 5000 })
  const [notice, setNotice] = useState<{ message: string; error?: boolean } | null>(null)
  const [selectedRun, setSelectedRun] = useState<Run | null>(null)
  const [logs, setLogs] = useState<LogLine[]>([])
  const [logError, setLogError] = useState('')
  const [mobileNav, setMobileNav] = useState(false)
  const [runsRefreshToken, setRunsRefreshToken] = useState(0)
  const [deleteCandidate, setDeleteCandidate] = useState<Run | null>(null)
  const deletedRunIds = useRef(new Set<string>())
  const [refreshing, setRefreshing] = useState(false)
  const [checkingEnvironment, setCheckingEnvironment] = useState(false)
  const [modelsRefreshToken, setModelsRefreshToken] = useState(0)
  const [runError, setRunError] = useState('')
  const benchmarks = overview?.benchmarks || NO_BENCHMARKS
  const runs = overview?.runs || []
  const system = overview?.system || {}
  const showNotice = useCallback((message: string, error = false) => setNotice({ message, error }), [])
  useEffect(() => {
    if (!notice) return
    const timer = window.setTimeout(() => setNotice(null), 6500)
    return () => window.clearTimeout(timer)
  }, [notice])
  const selectedId = section === 'runs' ? route.params.get('run') || undefined : undefined
  useEffect(() => {
    if (!selectedId) {
      setSelectedRun(null)
      setRunError('')
      return
    }
    setSelectedRun((current) => (current?.id === selectedId ? current : null))
    setRunError('')
    let disposed = false,
      timer = 0,
      cursor = 0,
      drainedPolls = 0
    const controller = new AbortController()
    setLogs([])
    setLogError('')
    const poll = async () => {
      const options = { signal: controller.signal }
      const results = await Promise.allSettled([
        api<Run>(`/runs/${encodeURIComponent(selectedId)}`, options),
        api<{ lines: LogLine[]; cursor: number }>(
          `/runs/${encodeURIComponent(selectedId)}/logs?cursor=${cursor}`,
          options,
        ),
      ])
      if (disposed || deletedRunIds.current.has(selectedId)) return
      if (results[0].status === 'fulfilled') {
        setSelectedRun(results[0].value)
        setRunError('')
      } else setRunError(results[0].reason instanceof Error ? results[0].reason.message : '运行记录不可用')
      if (results[1].status === 'fulfilled') {
        const incoming = results[1].value
        cursor = incoming.cursor || cursor
        setLogs((current) => [...current, ...(incoming.lines || [])].slice(-1000))
        setLogError('')
      } else setLogError(results[1].reason instanceof Error ? results[1].reason.message : '日志暂时不可用')
      const run = results[0].status === 'fulfilled' ? results[0].value : null
      const logsDrained = results[1].status === 'fulfilled' && !results[1].value.lines?.length
      if (run && !isActive(run) && logsDrained && !run.cleanup_pending) {
        drainedPolls += 1
        // The logs request can finish before the concurrent status read. Split
        // controllers may also observe a terminal run before its cleanup events.
        const confirmations = run.native_attempt_path && run.phase !== 'finished' ? 3 : 1
        if (drainedPolls >= confirmations) return
      } else drainedPolls = 0
      timer = window.setTimeout(() => void poll(), 2000)
    }
    void poll()
    return () => {
      disposed = true
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [selectedId])

  const navigate = (next: WorkspaceSection, nextView: string, params?: Record<string, string | undefined>) => {
    navigateWorkspace(next, nextView, params ?? rememberedRoutes.current.get(`${next}/${nextView}`))
  }
  const openGenerationDestination = (target: GenerationDestination) => {
    const kind = target.entrypoint.kind
    const next: WorkspaceSection = 'data'
    const nextView = kind === 'official_source' ? 'sources' : kind === 'dataset_import' ? 'import' : 'recipes'
    navigate(next, nextView, { ...dataReturnParams(route), context: JSON.stringify(target) })
  }
  const historyFilters = section === 'runs' ? runHistoryFilters(route.params) : {}
  const batchId = section === 'runs' ? route.params.get('batch') || undefined : undefined
  const parentBatch =
    batchId ||
    (route.params.get('return_view') === 'batches' && selectedRun?.id === selectedId
      ? selectedRun?.batch_id
      : undefined)
  const selectRun = (run: Run) => {
    setSelectedRun(run)
    const batch = run.check_batch_id || (run.submission_origin === 'batch' ? run.batch_id : undefined)
    navigate('runs', 'history', { ...historyFilters, run: run.id, batch, tab: batch ? 'logs' : undefined })
  }
  const closeRun = () => navigate('runs', 'history', { ...historyFilters, batch: parentBatch })
  const manualRefresh = async () => {
    setRunsRefreshToken((value) => value + 1)
    setModelsRefreshToken((value) => value + 1)
    setRefreshing(true)
    if (overviewEnabled) await refresh()
    setRefreshing(false)
  }
  const checkEnvironment = async (saved = false, cluster = false) => {
    const prefix = saved ? '配置已保存。' : ''
    setCheckingEnvironment(true)
    try {
      const response = await api<{ items?: Overview['benchmarks']; runtime_inspection?: RuntimeInspection }>(
        cluster ? '/benchmarks?refresh=true' : '/system?refresh=true',
      )
      const check = response.runtime_inspection ?? response.items?.[0]?.runtime_inspection
      showNotice(
        prefix +
          (check?.refreshing
            ? '已提交运行时探测，可稍后查看'
            : check?.error || (check?.state === 'checked' ? '运行时探测已完成' : '尚未取得运行时探测结果')),
        !!check?.error,
      )
      await refresh()
    } catch (error) {
      await refresh()
      showNotice(prefix + (error instanceof Error ? error.message : '运行时探测失败'), true)
    } finally {
      setCheckingEnvironment(false)
    }
  }
  const cancel = async (run: Run) => {
    const path = `/runs/${encodeURIComponent(run.id)}`
    try {
      await api(`${path}/cancel`, { method: 'POST' })
      setRunsRefreshToken((value) => value + 1)
      await refresh()
      const updated = await api<Run>(path)
      // Another run may have been opened while this one was being cancelled.
      setSelectedRun((current) => (current?.id === updated.id ? updated : current))
      showNotice('已请求停止运行')
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '停止失败', true)
    }
  }
  const available = benchmarks.filter(
    (b) => b.backends.some((x) => x.available) && b.tasks.some((task) => task.available !== false),
  ).length
  const active = overview?.summary?.active_runs ?? runs.filter(isActive).length
  const completed = overview?.summary?.completed_runs ?? runs.filter((r) => r.status === 'succeeded').length
  const totalRuns = overview?.summary?.total_runs ?? runs.length
  const gpuCount = system.gpus?.length ?? 0
  const clusterHardware = system.hardware_scope === 'controller'
  const inspectionPending = !system.runtime_inspection?.checked_at
  const blockedCount = inspectionPending ? 0 : benchmarks.length - available
  const deleteRun = async (run: Run) => {
    await api(`/runs/${encodeURIComponent(run.id)}`, { method: 'DELETE' })
    deletedRunIds.current.add(run.id)
    setSelectedRun((current) => (current?.id === run.id ? null : current))
    setDeleteCandidate(null)
    if (selectedId === run.id) closeRun()
    setRunsRefreshToken((value) => value + 1)
    setModelsRefreshToken((value) => value + 1)
    setOverview((current) =>
      current ? { ...current, runs: current.runs.filter((item) => item.id !== run.id) } : current,
    )
    await refresh()
    showNotice('已删除运行记录及本地日志、录像和结果数据')
  }

  const viewNames = workspaceSections[section].views as Record<string, string>
  const title = selectedId ? '运行详情' : batchId ? '整套检查详情' : viewNames[view]
  const sceneEditor = isSceneEditorRoute(route)
  const secondaryNav = (target: WorkspaceSection) => (
    <nav className="workspace-subnav" aria-label={`${workspaceSections[target].name}二级导航`}>
      {(target === 'resources'
        ? resourceNavigation.map((key) => [key, workspaceSections.resources.views[key]])
        : Object.entries(workspaceSections[target].views)
      ).map(([key, label]) => (
        <a
          key={key}
          href={workspaceHref(
            target,
            key,
            target === 'resources' ? {} : rememberedRoutes.current.get(`${target}/${key}`),
          )}
          aria-current={
            (target === 'resources' ? resourceNavParent(view) : view) === key && section === target ? 'page' : undefined
          }
          onClick={(event) => {
            event.preventDefault()
            navigate(target, key, target === 'resources' ? {} : undefined)
          }}
        >
          {label}
        </a>
      ))}
    </nav>
  )
  return (
    <div className={sceneEditor ? 'app-shell workspace-app scene-focus' : 'app-shell workspace-app'}>
      {mobileNav && <button className="nav-scrim" aria-label="收起导航" onClick={() => setMobileNav(false)} />}
      <aside className={`sidebar ${mobileNav ? 'is-open' : ''}`}>
        <a className="brand" href={workspaceHref('overview', 'home')}>
          <span className="brand-mark">
            <Box size={14} strokeWidth={2} />
          </span>
          <span className="brand-name">
            <strong>SimLab</strong>
          </span>
        </a>
        <div className="workspace-navigation-scroll">
          <a
            className={`nav-item ${section === 'overview' ? 'active selected' : ''}`}
            href={workspaceHref('overview', 'home')}
            aria-current={section === 'overview' ? 'page' : undefined}
          >
            <LayoutDashboard size={16} />
            <span>工作台</span>
          </a>
          <div className="nav-caption">核心业务</div>
          <nav aria-label="主导航">
            {moduleCards.map((item) => (
              <div key={item.section}>
                <a
                  className={`nav-item ${section === item.section ? 'active' : ''}`}
                  href={workspaceHref(item.section, item.view)}
                  aria-current={section === item.section ? 'page' : undefined}
                  onClick={(event) => {
                    event.preventDefault()
                    navigate(item.section, item.view, item.section === 'resources' ? {} : undefined)
                  }}
                >
                  <item.icon size={16} />
                  <span>{shown(item.name)}</span>
                </a>
                {section === item.section && secondaryNav(item.section)}
              </div>
            ))}
          </nav>
          <div className="nav-caption">运行与管理</div>
          <nav aria-label="辅助导航">
            {auxiliaryNav.map((item) => (
              <div key={item.section}>
                <a
                  className={`nav-item ${section === item.section ? 'active' : ''} ${
                    section === item.section && Object.keys(workspaceSections[item.section].views).length === 1
                      ? 'selected'
                      : ''
                  }`}
                  href={workspaceHref(item.section, item.view)}
                  aria-current={section === item.section ? 'page' : undefined}
                  onClick={(event) => {
                    event.preventDefault()
                    navigate(item.section, item.view, {})
                  }}
                >
                  <item.icon size={16} />
                  <span>{shown(item.name)}</span>
                  {item.section === 'runs' && active > 0 && <span className="nav-count">{active}</span>}
                </a>
                {section === item.section &&
                  Object.keys(workspaceSections[item.section].views).length > 1 &&
                  secondaryNav(item.section)}
              </div>
            ))}
          </nav>
        </div>
        <div className="sidebar-footer">
          <span className="sidebar-identity">
            <span>
              {overviewEnabled && <span className={`connection-dot ${connectionError ? 'offline' : ''}`} />}
              {overviewEnabled && connectionError
                ? '连接异常'
                : overviewEnabled && overview
                  ? '服务已连接'
                  : '仿真工作台'}
            </span>
            <small>v{__APP_VERSION__}</small>
          </span>
          <ProjectSelector />
          <LogoutButton onError={(message) => showNotice(message, true)} />
        </div>
      </aside>
      <div className="main-shell">
        <header className="topbar">
          <button className="icon-button mobile-menu" aria-label="打开导航" onClick={() => setMobileNav(true)}>
            <Menu size={16} />
          </button>
          <span className="topbar-title">{section === 'overview' ? '工作台' : workspaceSections[section].name}</span>
        </header>
        <main>
          <WarmupNotice />
          {!sceneEditor && (
            <div className="page-heading">
              <h1>{section === 'overview' ? '工作台' : title}</h1>
              <div className="page-actions">
                {section === 'resources' && (
                  <details className="resource-tools" key={view}>
                    <summary className="button secondary">更多工具</summary>
                    <div>
                      <a href={workspaceHref('resources', 'import')}>导入资源包</a>
                      <a href={workspaceHref('resources', 'maintenance')}>资源维护</a>
                    </div>
                  </details>
                )}
                <button
                  className="button secondary refresh-button"
                  disabled={refreshing}
                  aria-label="刷新状态"
                  title="刷新状态"
                  onClick={() => void manualRefresh()}
                >
                  <RefreshCw size={16} className={refreshing ? 'spin' : ''} />
                </button>
                {section === 'overview' && (
                  <>
                    <a className="button secondary" href={workspaceHref('data', 'create')}>
                      <FlaskConical size={16} />
                      新建生成
                    </a>
                    <a className="button primary" href={workspaceHref('evaluation', 'protocols')}>
                      <Plus size={16} />
                      新建评测
                    </a>
                  </>
                )}
              </div>
            </div>
          )}
          {invalidGenerationContext && (
            <div className="alert error" role="alert">
              生成入口的上下文无效，请重新选择任务与路线。
              <a className="text-button" href={workspaceHref('data', 'routes')}>
                返回生成路线
              </a>
            </div>
          )}
          {overviewEnabled && connectionError && (
            <div className="alert error" role="alert">
              <XCircle size={16} />
              <div>
                <strong>无法更新工作台数据</strong>
                <p>
                  {connectionError}。请确认本地 API 服务已启动。{overview ? '当前显示上次成功获取的数据。' : ''}
                </p>
              </div>
              <button className="text-button" onClick={() => void manualRefresh()}>
                重试
              </button>
            </div>
          )}
          <Suspense
            fallback={
              <div className="loading-surface">
                <LoaderCircle size={20} className="spin" />
                <strong>正在加载页面</strong>
              </div>
            }
          >
            {invalidGenerationContext ? null : section === 'resources' ? (
              <ResourceCenter
                showNotice={showNotice}
                refreshToken={modelsRefreshToken}
                canRegisterResources={canRegisterResources}
              />
            ) : section === 'data' ? (
              ['sources', 'datasets'].includes(view) ? (
                <DataAssetCenter
                  mode={view === 'datasets' ? 'datasets' : 'sources'}
                  canRetryImport={canRetryImport}
                  navigation={generationNavigation}
                  showNotice={showNotice}
                  refreshToken={modelsRefreshToken}
                />
              ) : (
                <GenerationCenter
                  view="generations"
                  refreshToken={modelsRefreshToken}
                  showNotice={showNotice}
                  navigation={generationNavigation}
                  onOpenDestination={openGenerationDestination}
                />
              )
            ) : section === 'system' ? (
              <ExecutionCapacityPanel
                refreshToken={runsRefreshToken}
                system={system}
                benchmarks={benchmarks}
                refreshOverview={refresh}
                onProbe={checkEnvironment}
                probing={checkingEnvironment}
                showNotice={showNotice}
              />
            ) : loading && !overview ? (
              <div className="loading-surface">
                <LoaderCircle size={20} className="spin" />
                <strong>正在读取工作台</strong>
              </div>
            ) : !overview ? (
              <Empty icon={Workflow} title="等待本地服务连接" />
            ) : (
              <>
                {section === 'overview' && (
                  <>
                    <section className="stat-grid" aria-label="运行概况">
                      <div className="stat-tile">
                        <span className="stat-label">进行中</span>
                        <strong className="stat-value">{active}</strong>
                        <span className="stat-note">排队与执行中</span>
                      </div>
                      <div className="stat-tile">
                        <span className="stat-label">已完成</span>
                        <strong className="stat-value">{completed}</strong>
                        <span className="stat-note">共 {totalRuns} 次运行</span>
                      </div>
                      <a
                        className="stat-tile capacity-home-link"
                        href={workspaceHref('system', 'capacity', { panel: 'maintenance' })}
                      >
                        <span className="stat-label">
                          环境就绪 <ArrowRight size={14} />
                        </span>
                        <strong className="stat-value">
                          {inspectionPending && !(clusterHardware && available) ? '—' : available}
                          <small> / {benchmarks.length} 个基准</small>
                        </strong>
                        <span className={'stat-note ' + (blockedCount ? 'warning' : '')}>
                          {system.runtime_inspection?.error
                            ? '上次探测未完成'
                            : system.runtime_inspection?.refreshing
                              ? '正在探测'
                              : inspectionPending
                                ? '运行时尚未探测'
                                : blockedCount
                                  ? blockedCount + ' 个需处理'
                                  : '全部就绪'}
                          {system.runtime_inspection?.checked_at &&
                            ' · ' + formatTime(system.runtime_inspection.checked_at)}
                        </span>
                      </a>
                      {clusterHardware ? (
                        <a className="stat-tile capacity-home-link" href={workspaceHref('system', 'capacity')}>
                          <span className="stat-label">
                            GPU <ArrowRight size={14} />
                          </span>
                          <strong className="stat-value">集群分配</strong>
                          <span className="stat-note">查看资源池</span>
                        </a>
                      ) : (
                        <div className="stat-tile">
                          <span className="stat-label">GPU</span>
                          <strong className="stat-value">{inspectionPending || !system.gpus ? '—' : gpuCount}</strong>
                          <span className="stat-note">
                            {inspectionPending || !system.gpus
                              ? '尚未检查'
                              : system.gpus.length
                                ? `${shown(system.gpus[0].name)}${system.gpus.length > 1 ? ` 等 ${system.gpus.length} 张` : ''}`
                                : '未检测到 GPU'}
                          </span>
                        </div>
                      )}
                    </section>
                    <section className="module-grid" aria-label="业务入口">
                      {moduleCards.map((item) => {
                        const views = workspaceSections[item.section].views as Record<string, string>
                        return (
                          <div key={item.section} className="module-card">
                            <a className="module-card-title" href={workspaceHref(item.section, item.view)}>
                              <span className="module-icon">
                                <item.icon size={16} />
                              </span>
                              {shown(item.name)}
                              <ArrowRight size={14} />
                            </a>
                            <nav className="module-card-links" aria-label={`${item.name}入口`}>
                              {item.shortcuts.map((key) => (
                                <a key={key} href={workspaceHref(item.section, key)}>
                                  {views[key]}
                                </a>
                              ))}
                            </nav>
                          </div>
                        )
                      })}
                    </section>
                    <div className="home-columns">
                      <section className="section-panel recent-panel">
                        <div className="section-heading">
                          <h2>最近运行</h2>
                          <a className="text-button" href={workspaceHref('runs', 'history')}>
                            全部记录 <ArrowRight size={14} />
                          </a>
                        </div>
                        <RunTable
                          runs={runs.slice(0, 5)}
                          benchmarks={benchmarks}
                          selectedId={selectedId}
                          onSelect={selectRun}
                        />
                      </section>
                    </div>
                  </>
                )}
                {section === 'runs' &&
                  (selectedId ? (
                    <>
                      <button className="button secondary workspace-back" onClick={closeRun}>
                        返回{parentBatch ? '整套检查' : '运行记录'}
                      </button>
                      {runError && (
                        <div className="alert error" role="alert">
                          无法读取该运行：{runError}
                        </div>
                      )}
                      {selectedRun?.id === selectedId ? (
                        <section className="section-panel run-detail">
                          <RunDetail
                            key={selectedRun.id}
                            run={selectedRun}
                            entryTab={route.params.get('tab')}
                            logs={logs}
                            logError={logError}
                            benchmarks={benchmarks}
                            onCancel={() => void cancel(selectedRun)}
                            onDelete={() => setDeleteCandidate(selectedRun)}
                            onClose={closeRun}
                          />
                        </section>
                      ) : (
                        !runError && <p role="status">正在读取运行详情…</p>
                      )}
                    </>
                  ) : batchId ? (
                    <>
                      <a
                        className="button secondary workspace-back"
                        href={workspaceHref('runs', 'history', historyFilters)}
                      >
                        返回运行记录
                      </a>
                      <BatchPanel
                        key={batchId}
                        batchId={batchId}
                        filters={historyFilters}
                        benchmarks={benchmarks}
                        refreshToken={runsRefreshToken}
                        showNotice={showNotice}
                      />
                    </>
                  ) : (
                    <RunHistory
                      benchmarks={benchmarks}
                      selectedId={selectedId}
                      onSelect={selectRun}
                      onDelete={setDeleteCandidate}
                      refreshToken={runsRefreshToken}
                    />
                  ))}
              </>
            )}
            {visitedEvaluation.current && (
              <div hidden={invalidGenerationContext || section !== 'evaluation'}>
                <ModelCenter showNotice={showNotice} refreshToken={modelsRefreshToken} benchmarks={benchmarks} />
              </div>
            )}
          </Suspense>
        </main>
      </div>
      {deleteCandidate && (
        <DeleteRunDialog
          key={deleteCandidate.id}
          run={deleteCandidate}
          onClose={() => setDeleteCandidate(null)}
          onConfirm={() => deleteRun(deleteCandidate)}
        />
      )}
      {notice && (
        <div className={`toast ${notice.error ? 'toast-error' : ''}`} role={notice.error ? 'alert' : 'status'}>
          {notice.error ? <XCircle size={16} /> : <CheckCircle2 size={16} />}
          <span>{notice.message}</span>
          <button className="icon-button" aria-label="关闭提示" onClick={() => setNotice(null)}>
            <X size={16} />
          </button>
        </div>
      )}
    </div>
  )
}
