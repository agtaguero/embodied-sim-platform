import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, BrainCircuit, FileCheck2, LoaderCircle, Play, RefreshCw, ShieldCheck, Square, XCircle } from 'lucide-react'
import { api } from './api'
import Pagination from './Pagination'
import ExternalModelRegistry from './ExternalModelRegistry'
import ModelVersionCatalog from './ModelVersionCatalog'
import PretrainedInstallPanel from './PretrainedInstallPanel'
import {currentReadyModels, isSupportedAlgorithm, isSingleArmModel, MODEL_ALGORITHMS, modelOptionLabel, registryRequest} from './external-models'
import type {ModelAlgorithm} from './external-models'
import ProtocolPlansPanel from './ProtocolPlansPanel'
import ComposedEvaluationsPanel from './ComposedEvaluationsPanel'
import RobotwinEvaluationsPanel from './RobotwinEvaluationsPanel'
import RobocasaEvaluationsPanel from './RobocasaEvaluationsPanel'
import ProtocolComparisonPanel from './ProtocolComparisonPanel'
import LiberoTasksWorkspace from './LiberoTasksWorkspace'
import {liberoTaskPage} from './libero-task-state'
import {useWorkspaceRoute, workspaceHref, navigateWorkspace} from './workspace-navigation'
import './evaluation-workspace.css'
import type { Benchmark, CaptureMode, CompatibilityLevel, CreateEvaluationPlan, EvaluationBatch, EvaluationPlan, EvaluationReadiness, Model, ModelCompatibility, PretrainedModel, Run } from './api'

type ModelTab = 'versions' | 'install' | 'external'
const readModelTab = (params: URLSearchParams): ModelTab => ['install', 'external'].includes(params.get('tab') || '') ? params.get('tab') as ModelTab : 'versions'
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请稍后重试'

export default function ModelCenter({onCreated, onSelectRun, showNotice, refreshToken, benchmarks}: {onCreated: (run: Run) => Promise<void>; onSelectRun?: (run: Run) => void; showNotice: (text: string, error?: boolean) => void; refreshToken: number; benchmarks: Benchmark[]}) {
  const route = useWorkspaceRoute()
  const view = route.section === 'evaluation' ? route.view : ''
  const visited = useRef(new Set<string>())
  if (view) visited.current.add(view)
  const locations = useRef(new Map<string, URLSearchParams>())
  if (view) locations.current.set(view, new URLSearchParams(route.params))
  const navigation = (page: string) => locations.current.get(page) || new URLSearchParams()
  const routeRef = useRef(route); routeRef.current = route
  const updateLocation = (page: string, patch: Record<string, string | undefined>, replace = true) => {
    const params = new URLSearchParams(locations.current.get(page))
    for (const [key, value] of Object.entries(patch)) {if (value) params.set(key, value); else params.delete(key)}
    locations.current.set(page, params)
    if (routeRef.current.section === 'evaluation' && routeRef.current.view === page) navigateWorkspace('evaluation', page, Object.fromEntries(params), replace)
  }
  const quickActive = view === 'libero' && liberoTaskPage(navigation('libero')) === 'quick'
  const modelPageActive = view === 'models' || quickActive
  const [modelTab, setModelTab] = useState<ModelTab>(() => readModelTab(route.params))
  const externalVisited = useRef(new Set<ModelAlgorithm>())
  const [models, setModels] = useState<Model[]>([])
  const [algorithmId, setAlgorithmId] = useState<ModelAlgorithm>(isSupportedAlgorithm(route.params.get('algorithm') || undefined) ? route.params.get('algorithm') as ModelAlgorithm : 'pi05-libero')
  const [pretrained, setPretrained] = useState<PretrainedModel[]>([])
  const [validationBusy, setValidationBusy] = useState('')
  const validationRequest = useRef<AbortController | null>(null)
  const validationContext = `${view}:${algorithmId}:${modelTab}`
  const currentValidationContext = useRef(validationContext); currentValidationContext.current = validationContext
  useEffect(() => {
    setValidationBusy('')
    return () => {validationRequest.current?.abort(); validationRequest.current = null}
  }, [validationContext])
  const [modelId, setModelId] = useState(route.params.get('model') || '')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refreshIndex, setRefreshIndex] = useState(0)
  const externalSelection = useRef<AbortController | null>(null)
  useEffect(() => () => externalSelection.current?.abort(), [])
  const refresh = () => setRefreshIndex(value => value + 1)
  const currentNavigation = navigation(view)
  const locationKey = currentNavigation.toString()
  useEffect(() => {
    externalSelection.current?.abort()
    if (view !== 'models' && view !== 'libero') return
    const algorithm = currentNavigation.get('algorithm')
    setAlgorithmId(isSupportedAlgorithm(algorithm || undefined) ? algorithm as ModelAlgorithm : 'pi05-libero')
    setModelId(currentNavigation.get('model') || '')
    if (view === 'models') setModelTab(readModelTab(currentNavigation))
  }, [view, locationKey])


  useEffect(() => {
    if (!modelPageActive) return
    let disposed = false, timer = 0
    const controller = new AbortController()
    const poll = async () => {
      const responses = await Promise.allSettled([
        api<{items: Model[]}>('/models', {signal: controller.signal}),
        api<{items: PretrainedModel[]}>('/models/pretrained', {signal: controller.signal}),
      ])
      if (disposed) return
      const errors: string[] = []
      if (responses[0].status === 'fulfilled') {
        setModels(currentReadyModels(responses[0].value.items))
      } else errors.push(`模型目录：${message(responses[0].reason)}`)
      if (responses[1].status === 'fulfilled') setPretrained(responses[1].value.items.filter(item => isSupportedAlgorithm(item.key)))
      else errors.push(`公开模型：${message(responses[1].reason)}`)
      setError(errors.join('；')); setLoading(false)
      timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [modelPageActive, refreshIndex, refreshToken])

  const algorithmModels = models.filter(item => item.algorithm === algorithmId)
  const availableModels = algorithmModels.filter(isSingleArmModel)
  if (view === 'models' && modelTab === 'external') externalVisited.current.add(algorithmId)
  const chooseLocation = (patch: Record<string, string | undefined>) => {
    const page = view || 'models'
    const params = new URLSearchParams(navigation(page))
    if (page === 'libero' && liberoTaskPage(params) === 'quick') params.set('page', 'quick')
    for (const [key, value] of Object.entries(patch)) {if (value) params.set(key, value); else params.delete(key)}
    navigateWorkspace('evaluation', page, Object.fromEntries(params))
  }
  const selectTab = (tab: ModelTab) => {setModelTab(tab); chooseLocation({algorithm: algorithmId, tab})}
  const model = modelId ? availableModels.find(item => item.id === modelId) : availableModels[0]
  const selectAlgorithm = (id: ModelAlgorithm) => {externalSelection.current?.abort(); setAlgorithmId(id); setModelId(''); chooseLocation({algorithm: id, model: undefined, benchmark: undefined})}
  const selectModel = (id: string) => {externalSelection.current?.abort(); setModelId(id); setModelTab('versions'); chooseLocation({algorithm: algorithmId, model: id, tab: view === 'models' ? 'versions' : undefined, benchmark: undefined})}
  const selectExternalModel = async (id: string) => {
    externalSelection.current?.abort()
    const controller = new AbortController(); externalSelection.current = controller
    try {
      const selected = await registryRequest<Model>(`/model-registry/versions/${encodeURIComponent(id)}`, {signal: controller.signal})
      if (controller.signal.aborted) return
      if (!isSupportedAlgorithm(selected.algorithm) || selected.algorithm !== algorithmId) {showNotice('此版本不属于当前所选算法', true); return}
      if (selected.status !== 'READY') {refresh(); showNotice('此版本的当前部署尚未获得 I/O 准入，请刷新并检查', true); return}
      setModels(previous => [selected, ...previous.filter(item => item.id !== id)])
      selectModel(id)
    } catch (error) {if (!controller.signal.aborted) showNotice(message(error), true)}
  }
  const modelAction = async (key: string, path: string, cancelled = false) => {
    if (validationRequest.current || error || view !== 'models' || modelTab !== 'install') return
    const controller = new AbortController(), context = validationContext
    validationRequest.current = controller; setValidationBusy(key)
    try {
      const registered = await registryRequest<Model>(path, {method: 'POST', signal: controller.signal})
      if (controller.signal.aborted || currentValidationContext.current !== context) return
      if (registered.algorithm !== algorithmId || !isSingleArmModel(registered)) throw new Error('返回的验证记录不属于当前公开检查点，请刷新核对。')
      setPretrained(previous => previous.map(item => item.key !== algorithmId ? item : {...item, status: registered.status === 'UNVERIFIED' ? 'REJECTED' : registered.status, model_id: registered.id, validation_stage: registered.validation_stage, validation_created_at: registered.created_at, error: registered.error}))
      refresh(); showNotice(cancelled ? '已请求停止当前验证，历史固定版本保持不变' : '已提交前向验证，请在此查看进度；通过后再选择固定版本')
    } catch (error) {if (!controller.signal.aborted && currentValidationContext.current === context) showNotice(message(error), true)}
    finally {if (validationRequest.current === controller) {validationRequest.current = null; setValidationBusy('')}}
  }
  const validatePretrained = async (item: PretrainedModel) => {
    if (item.key !== algorithmId || item.installation_status !== 'INSTALLED' || !['INSTALLED', 'REJECTED', 'READY'].includes(item.status)) return
    await modelAction(item.key, `/models/pretrained/${encodeURIComponent(item.key)}/validate`)
  }
  const cancelValidation = async (id: string) => {
    if (!pretrained.some(item => item.key === algorithmId && item.model_id === id && item.status === 'VALIDATING')) return
    await modelAction(id, `/models/${encodeURIComponent(id)}/cancel-validation`, true)
  }

  return <div className="model-center evaluation-workspace">
    <div hidden={view !== 'models'}>
    {error && <div className="alert error" role="alert"><XCircle size={17}/><div><strong>部分模型数据暂时不可用</strong><p>{error}</p></div><button className="text-button" onClick={refresh}>重新读取</button></div>}
    <nav className="model-algorithm-picker" aria-label="三个待评测算法">{MODEL_ALGORITHMS.map(item => <button key={item.id} aria-pressed={item.id === algorithmId} onClick={() => selectAlgorithm(item.id)}><BrainCircuit size={20}/><strong>{item.name}</strong><span>{loading ? '读取中…' : `${models.filter(value => value.algorithm === item.id).length} 个固定版本`}</span></button>)}</nav>
    <nav className="evaluation-local-tabs model-workspace-tabs" aria-label="模型管理区域">{([['versions', '选择版本'], ['install', '安装与验证'], ['external', '外部模型接入']] as const).map(([id, label]) => <button type="button" key={id} aria-pressed={modelTab === id} onClick={() => selectTab(id)}>{label}</button>)}<button className="model-refresh" onClick={refresh} aria-label="刷新模型目录"><RefreshCw size={15}/></button></nav>
    <div hidden={modelTab !== 'versions'}><ModelVersionCatalog models={algorithmModels} selectedId={modelId} loading={loading} benchmarks={benchmarks} benchmarkId={navigation('models').get('benchmark') || ''} onBenchmark={benchmark => chooseLocation({algorithm: algorithmId, model: modelId || algorithmModels[0]?.id, benchmark})} onSelect={selectModel} onInstall={() => selectTab('install')}/></div>
    <div hidden={modelTab !== 'install'}><PretrainedInstallPanel algorithm={algorithmId} item={pretrained.find(item => item.key === algorithmId)} models={algorithmModels} loading={loading} unavailable={!!error} busy={validationBusy} onValidate={validatePretrained} onCancel={cancelValidation} onSelect={selectModel} onRefresh={refresh}/></div>
    {MODEL_ALGORITHMS.filter(item => externalVisited.current.has(item.id)).map(item => <div key={item.id} hidden={modelTab !== 'external' || item.id !== algorithmId}><ExternalModelRegistry active={view === 'models' && modelTab === 'external' && item.id === algorithmId} algorithm={item} refreshToken={refreshToken} onChanged={refresh} onSelect={id => void selectExternalModel(id)}/></div>)}
    </div>
    {visited.current.has('libero') && <div hidden={view !== 'libero'}>
      {liberoTaskPage(navigation('libero')) !== 'quick' ? <LiberoTasksWorkspace active={view === 'libero'} navigation={navigation('libero')} onSelectRun={onSelectRun}/> : <section className="section-panel evaluation-single-workspace" aria-label="快速试跑"><div className="section-heading"><div><h2>{navigation('libero').get('benchmark') && navigation('libero').get('benchmark') !== 'libero' ? '跨基准实验适配' : 'Libero 快速试跑'}</h2><p>临时选择任务和参数试跑；正式固定方案任务请从任务列表新建。</p></div><a className="text-button" href={workspaceHref('evaluation', 'libero')}>返回任务列表</a></div><div className="evaluation-model-choice"><label>算法<select aria-label="执行算法" value={algorithmId} onChange={event => selectAlgorithm(event.target.value as ModelAlgorithm)}>{MODEL_ALGORITHMS.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label>已准入模型<select aria-label="执行模型版本" value={model?.id || modelId} onChange={event => selectModel(event.target.value)}><option value="">选择模型版本</option>{modelId && !availableModels.some(item => item.id === modelId) && <option value={modelId} disabled>指定版本不可用 · {modelId}</option>}{availableModels.map(item => <option key={item.id} value={item.id}>{modelOptionLabel(item)}</option>)}</select></label></div>{error && <p role="alert" className="model-error">{error}</p>}{model ? <EvaluationWorkbench key={`${model.id}:${navigation('libero').get('benchmark') || 'libero'}`} initialBenchmark={navigation('libero').get('benchmark') || 'libero'} active={quickActive} model={model} benchmarks={benchmarks} refreshToken={refreshToken + refreshIndex} showNotice={showNotice} onSelectRun={onSelectRun || (run => {void onCreated(run)})}/> : <p role="status">{loading ? '正在读取模型版本…' : modelId ? `指定模型 ${modelId} 当前不可用于此算法，请检查资格或明确选择其他版本。` : '请先选择一个已准入的单臂模型版本。'}</p>}</section>}
    </div>}
    {visited.current.has('protocols') && <div hidden={view !== 'protocols'}><ProtocolPlansPanel active={view === 'protocols'} navigation={navigation('protocols')} refreshToken={refreshToken} onNavigate={patch => updateLocation('protocols', patch)}/></div>}
    {visited.current.has('robotwin') && <div hidden={view !== 'robotwin'}><RobotwinEvaluationsPanel active={view === 'robotwin'} navigation={navigation('robotwin')} onNavigate={patch => updateLocation('robotwin', patch)}/></div>}
    {visited.current.has('robocasa') && <div hidden={view !== 'robocasa'}><RobocasaEvaluationsPanel active={view === 'robocasa'} navigation={navigation('robocasa')} onNavigate={patch => updateLocation('robocasa', patch)}/></div>}
    {visited.current.has('composed') && <div hidden={view !== 'composed'}><ComposedEvaluationsPanel active={view === 'composed'} navigation={navigation('composed')} onNavigate={patch => updateLocation('composed', patch)} onSelectRun={onSelectRun || (run => {void onCreated(run)})}/></div>}
    {visited.current.has('comparisons') && <div hidden={view !== 'comparisons'}><ProtocolComparisonPanel active={view === 'comparisons'} planId={navigation('comparisons').get('plan') || ''} navigation={navigation('comparisons')} onNavigate={(patch, replace = false) => updateLocation('comparisons', patch, replace)}/></div>}
  </div>
}

const compatibilityNames: Record<CompatibilityLevel, string> = {DIRECT: '直接接入', ADAPTED: '自动适配', EXPERIMENTAL: '实验适配', INCOMPATIBLE: '不兼容'}
const readinessNames: Record<EvaluationReadiness, string> = {READY: '资源就绪', NEEDS_PROBE: '运行时检查', MISSING_ASSETS: '缺少资产', MISSING_RUNTIME: '缺少运行环境', ADAPTER_PENDING: '适配器待接入'}
const runNames: Record<Run['status'], string> = {queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行失败', cancelled: '已取消'}
const runnable = (item: ModelCompatibility) => item.level !== 'INCOMPATIBLE' && (item.runnable ?? ['READY', 'NEEDS_PROBE'].includes(item.readiness))
const savedBatch = (modelId: string) => { try { return sessionStorage.getItem(`simlab:evaluation-batch:${modelId}`) || '' } catch { return '' } }

function CompatibilityBadge({item}: {item: ModelCompatibility}) {
  return <span className="compatibility-badges"><span className={`compatibility-badge compatibility-${item.level.toLowerCase()}`}>{compatibilityNames[item.level] || item.level}</span>{item.level !== 'INCOMPATIBLE' && <span className={`compatibility-readiness ${runnable(item) ? '' : 'not-ready'}`}>{readinessNames[item.readiness] || item.readiness}</span>}</span>
}

function EvaluationWorkbench({model, benchmarks, refreshToken, showNotice, onSelectRun, active = true, initialBenchmark = 'libero'}: {active?: boolean; initialBenchmark?: string; model: Model; benchmarks: Benchmark[]; refreshToken: number; showNotice: (text: string, error?: boolean) => void; onSelectRun: (run: Run) => void}) {
  const [benchmarkId, setBenchmarkId] = useState(initialBenchmark)
  const [suite, setSuite] = useState(initialBenchmark === 'libero' ? 'libero_10' : '')
  const [scope, setScope] = useState<'single'|'suite'>('single')
  const [taskId, setTaskId] = useState('')
  const [episodes, setEpisodes] = useState(1)
  const [seed, setSeed] = useState(42)
  const [initStateIndex, setInitStateIndex] = useState(0)
  const [maxSteps, setMaxSteps] = useState('')
  const [captureMode, setCaptureMode] = useState<CaptureMode>('video')
  const [robotwinConfig, setRobotwinConfig] = useState<'clean'|'randomized'>('clean')
  const [datasetSplit, setDatasetSplit] = useState<'pretrain'|'target'>('target')
  const [simulationBackend, setSimulationBackend] = useState<''|'physx_cpu'|'physx_cuda'>('')
  const [controlledArm, setControlledArm] = useState<'left'|'right'>('right')
  const [compatibility, setCompatibility] = useState<ModelCompatibility[]>([])
  const [compatibilityLoading, setCompatibilityLoading] = useState(true)
  const [compatibilityError, setCompatibilityError] = useState('')
  const [compatibilityRefresh, setCompatibilityRefresh] = useState(0)
  const compatibilityRefreshKey = `${refreshToken}:${compatibilityRefresh}`
  const previousCompatibilityRefresh = useRef(compatibilityRefreshKey)
  const [planState, setPlanState] = useState<{value: EvaluationPlan; body: string; refreshKey: string} | null>(null)
  const [busy, setBusy] = useState<'planning'|'starting'|null>(null)
  const [batchId, setBatchId] = useState(() => savedBatch(model.id))
  const [batch, setBatch] = useState<EvaluationBatch | null>(null)
  const [batchPagination, setBatchPagination] = useState({id: '', page: 1})
  const [batchError, setBatchError] = useState('')
  const [cancelling, setCancelling] = useState(false)
  const busyRef = useRef(false)
  const taskAction = useRef<AbortController | null>(null)
  const submissionRef = useRef<{planId: string; key: string} | null>(null)
  const benchmark = benchmarks.find(item => item.id === benchmarkId) || benchmarks[0]
  const selectedBenchmarkId = benchmark?.id || ''
  const suites = [...new Set(benchmark?.tasks.map(item => item.suite).filter((item): item is string => !!item))]
  const selectedSuite = suites.includes(suite) ? suite : ''
  const tasks = benchmark?.tasks.filter(item => !selectedSuite || item.suite === selectedSuite) || []
  const selectedTask = tasks.find(item => item.id === taskId) || tasks[0]
  const compatibleTasks = tasks.map(task => compatibility.find(item => item.task_id === task.id)).filter((item): item is ModelCompatibility => !!item)
  const selectedCompatibility = compatibility.find(item => item.task_id === selectedTask?.id)
  const readyCount = compatibleTasks.filter(runnable).length
  const incompatibleCount = compatibleTasks.filter(item => item.level === 'INCOMPATIBLE').length
  const pendingCount = compatibleTasks.filter(item => item.level !== 'INCOMPATIBLE' && !runnable(item)).length
  const initialStates = selectedBenchmarkId === 'libero'
  const validInputs = Number.isInteger(episodes) && episodes >= 1 && episodes <= 50 && Number.isInteger(seed) && seed >= 0 && seed + episodes - 1 <= 2147483647 && (!initialStates || Number.isInteger(initStateIndex) && initStateIndex >= 0 && initStateIndex + episodes <= 50) && (!maxSteps || Number.isInteger(Number(maxSteps)) && Number(maxSteps) >= 1 && Number(maxSteps) <= 20000)
  const request: CreateEvaluationPlan = {model_id: model.id, benchmark_id: selectedBenchmarkId, ...(selectedSuite ? {suite: selectedSuite} : {}), ...(scope === 'single' && selectedTask ? {task_ids: [selectedTask.id]} : {}), episodes, seed, init_state_index: initialStates ? initStateIndex : 0, capture_mode: captureMode, ...(maxSteps ? {max_steps: Number(maxSteps)} : {}), ...(selectedBenchmarkId === 'robotwin' ? {robotwin_task_config: robotwinConfig, controlled_arm: controlledArm} : {}), ...(selectedBenchmarkId === 'robocasa' ? {dataset_split: datasetSplit} : {}), ...(selectedBenchmarkId === 'maniskill' && simulationBackend ? {simulation_backend: simulationBackend} : {})}
  const body = JSON.stringify(request)
  const plan = planState?.body === body && planState.refreshKey === compatibilityRefreshKey ? planState.value : null
  const canPlan = !!benchmark && tasks.length > 0 && validInputs && !busy && !compatibilityLoading && !compatibilityError
  const canStartSingle = canPlan && !!selectedCompatibility && runnable(selectedCompatibility)
  const batchRunCount = batch?.runs.length || 0
  const batchPage = batchPagination.id === batch?.id ? Math.min(batchPagination.page, Math.max(1, Math.ceil(batchRunCount / 10))) : 1
  const batchRuns = batch?.runs.slice((batchPage - 1) * 10, batchPage * 10) || []
  const batchFinishedTasks = batch ? batch.completed_tasks + batch.failed_tasks + batch.cancelled_tasks + (batch.deleted_tasks || 0) : 0
  const batchCleaned = !!batch?.deleted_tasks && !['queued', 'running'].includes(batch.status)

  useEffect(() => {
    setBatchPagination(previous => {
      const id = batch?.id || ''
      const page = previous.id === id ? Math.min(previous.page, Math.max(1, Math.ceil(batchRunCount / 10))) : 1
      return previous.id === id && previous.page === page ? previous : {id, page}
    })
  }, [batch?.id, batchRunCount])

  useEffect(() => {
    if (!active) return
    let disposed = false
    const controller = new AbortController()
    const forceRefresh = previousCompatibilityRefresh.current !== compatibilityRefreshKey
    previousCompatibilityRefresh.current = compatibilityRefreshKey
    setCompatibility([]); setCompatibilityLoading(true); setCompatibilityError('')
    if (!selectedBenchmarkId) { setCompatibilityLoading(false); return () => controller.abort() }
    const params = new URLSearchParams({benchmark_id: selectedBenchmarkId})
    if (forceRefresh) params.set('refresh', 'true')
    if (selectedBenchmarkId === 'robotwin') { params.set('robotwin_task_config', robotwinConfig); params.set('controlled_arm', controlledArm) }
    if (selectedBenchmarkId === 'robocasa') params.set('dataset_split', datasetSplit)
    if (selectedBenchmarkId === 'maniskill' && simulationBackend) params.set('simulation_backend', simulationBackend)
    void api<{items: ModelCompatibility[]}>(`/models/${encodeURIComponent(model.id)}/compatibility?${params}`, {signal: controller.signal}).then(value => { if (!disposed) setCompatibility(value.items) }).catch(error => { if (!disposed) setCompatibilityError(message(error)) }).finally(() => { if (!disposed) setCompatibilityLoading(false) })
    return () => { disposed = true; controller.abort() }
  }, [active, model.id, selectedBenchmarkId, robotwinConfig, datasetSplit, simulationBackend, controlledArm, compatibilityRefreshKey, benchmark?.runtime_inspection?.checked_at, benchmark?.runtime_inspection?.state])

  // A blocked plan describes the resources at the time it was created. Editing
  // and then restoring a setting must not bring that outdated summary back.
  useEffect(() => { setPlanState(null) }, [body, compatibilityRefreshKey])

  useEffect(() => {
    if (!active) return
    if (!batchId) return
    let disposed = false, timer = 0
    const controller = new AbortController()
    const poll = async () => {
      let active = true
      try {
        const value = await api<EvaluationBatch>(`/evaluation-batches/${encodeURIComponent(batchId)}`, {signal: controller.signal})
        if (disposed) return
        setBatch(value); setBatchError('')
        active = ['queued', 'running'].includes(value.status)
      } catch (error) { if (!disposed) setBatchError(message(error)) }
      if (!disposed && active) timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [active, batchId, refreshToken])

  useEffect(() => () => {taskAction.current?.abort(); taskAction.current = null; busyRef.current = false; setBusy(null)}, [active, model.id, body])
  const launchPlan = async (value: EvaluationPlan, signal: AbortSignal) => {
    if (!value.runnable_tasks || signal.aborted) return
    setBusy('starting')
    if (submissionRef.current?.planId !== value.id) submissionRef.current = {planId: value.id, key: crypto.randomUUID()}
    const created = await api<EvaluationBatch>(`/evaluation-plans/${encodeURIComponent(value.id)}/runs`, {method: 'POST', headers: {'Idempotency-Key': submissionRef.current.key}, signal})
    if (signal.aborted) return
    setBatch(created); setBatchId(created.id); setBatchError('')
    try { sessionStorage.setItem(`simlab:evaluation-batch:${model.id}`, created.id) } catch { /* Progress still remains available in this view. */ }
    showNotice(`已提交模型评测：${created.planned_tasks} 个任务，自动适配已启用`)
  }
  const prepare = async () => {
    if (!active || busyRef.current || !canPlan || scope === 'single' && !canStartSingle) return
    const controller = new AbortController(); taskAction.current = controller
    busyRef.current = true; setBusy('planning')
    try {
      const value = scope === 'single' && plan ? plan : await api<EvaluationPlan>('/evaluation-plans', {method: 'POST', body, signal: controller.signal})
      if (controller.signal.aborted) return
      setPlanState({value, body, refreshKey: compatibilityRefreshKey})
      if (scope === 'single' && value.runnable_tasks > 0) { await launchPlan(value, controller.signal); if (!controller.signal.aborted) setPlanState(null) }
    } catch (error) { if (!controller.signal.aborted) showNotice(message(error), true) }
    finally { if (taskAction.current === controller) {taskAction.current = null; busyRef.current = false; setBusy(null)} }
  }
  const startPrepared = async () => {
    if (!active || busyRef.current || !plan || !plan.runnable_tasks) return
    const controller = new AbortController(); taskAction.current = controller; busyRef.current = true
    try { await launchPlan(plan, controller.signal) }
    catch (error) { if (!controller.signal.aborted) showNotice(message(error), true) }
    finally { if (taskAction.current === controller) {taskAction.current = null; busyRef.current = false; setBusy(null)} }
  }
  const cancelBatch = async () => {
    if (!batch || cancelling) return
    setCancelling(true)
    try {
      await api(`/evaluation-batches/${encodeURIComponent(batch.id)}/cancel`, {method: 'POST'})
      const updated = await api<EvaluationBatch>(`/evaluation-batches/${encodeURIComponent(batch.id)}`)
      setBatch(updated); showNotice('已请求停止本批次未完成的评测')
    } catch (error) { showNotice(message(error), true) }
    finally { setCancelling(false) }
  }

  return <div className="evaluation-launch multi-benchmark-evaluation">
    <div className="evaluation-protocol"><span className="protocol-icon"><ShieldCheck size={19}/></span><div><strong>{selectedBenchmarkId === 'libero' ? 'Libero 快速试跑' : '跨基准实验适配'}</strong><p>{selectedBenchmarkId === 'libero' ? '临时指定任务和运行参数，不计作固定方案任务。' : '使用单臂模型进行实验适配，运行条件与原生双臂或移动操作任务分别记录。'}</p><small>使用本地权重和原生任务判据，逐项记录实际采用的适配方式。</small></div></div>
    <fieldset className="evaluation-fields" disabled={!!busy}>
      <div className="form-row"><label className="field">Benchmark<select aria-label="Benchmark" value={selectedBenchmarkId} onChange={e => { setBenchmarkId(e.target.value); setSuite(''); setTaskId(''); setMaxSteps('') }}>{benchmarks.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label className="field">评测范围<select aria-label="评测范围" value={scope} onChange={e => setScope(e.target.value as 'single'|'suite')}><option value="single">单任务</option><option value="suite">整套任务</option></select></label></div>
      <div className="form-row"><label className="field">任务套件<select aria-label="任务套件" value={selectedSuite} onChange={e => { setSuite(e.target.value); setTaskId('') }}><option value="">全部套件</option>{suites.map(item => <option key={item} value={item}>{item}</option>)}</select></label>{scope === 'single' ? <label className="field">任务<select aria-label="任务" value={selectedTask?.id || ''} onChange={e => setTaskId(e.target.value)} disabled={!tasks.length}>{!tasks.length && <option value="">暂无任务</option>}{tasks.map(task => { const item = compatibility.find(row => row.task_id === task.id); return <option key={task.id} value={task.id}>{task.name}{item ? ` · ${item.level === 'INCOMPATIBLE' ? '不兼容' : runnable(item) ? compatibilityNames[item.level] : readinessNames[item.readiness]}` : ''}</option> })}</select></label> : <div className="evaluation-scope-count"><span>所选范围</span><strong>{tasks.length} 个{selectedBenchmarkId === 'simpler' ? '任务入口' : '任务'}</strong><small>生成计划时列出可运行与暂不可运行项</small></div>}</div>
      {selectedBenchmarkId === 'robotwin' && <div className="form-row"><label className="field">场景配置<select aria-label="场景配置" value={robotwinConfig} onChange={e => setRobotwinConfig(e.target.value as 'clean'|'randomized')}><option value="clean">Clean</option><option value="randomized">Randomized</option></select></label><label className="field">单臂策略控制侧<select aria-label="单臂策略控制侧" value={controlledArm} onChange={e => setControlledArm(e.target.value as 'left'|'right')}><option value="right">右臂</option><option value="left">左臂</option></select><small>另一侧由适配器保持；具体执行方式见适配说明。</small></label></div>}
      {selectedBenchmarkId === 'robocasa' && <label className="field">场景划分<select aria-label="场景划分" value={datasetSplit} onChange={e => setDatasetSplit(e.target.value as 'pretrain'|'target')}><option value="target">Target</option><option value="pretrain">Pretrain</option></select></label>}
      {selectedBenchmarkId === 'maniskill' && <label className="field">仿真设备<select aria-label="仿真设备" value={simulationBackend} onChange={e => setSimulationBackend(e.target.value as ''|'physx_cpu'|'physx_cuda')}><option value="">使用任务默认</option><option value="physx_cpu">PhysX CPU</option><option value="physx_cuda">PhysX CUDA</option></select></label>}
      <div className="form-row"><label className="field">每任务回合数<input type="number" min={1} max={50} step={1} value={episodes} onChange={e => setEpisodes(Number(e.target.value))}/></label><label className="field">起始随机种子<input type="number" min={0} max={2147483647} step={1} value={seed} onChange={e => setSeed(Number(e.target.value))}/></label>{initialStates && <label className="field">起始初态编号<input type="number" min={0} max={49} step={1} value={initStateIndex} onChange={e => setInitStateIndex(Number(e.target.value))}/></label>}</div>
      <div className="form-row"><label className="field">每回合最大步数<input type="number" min={1} max={20000} step={1} value={maxSteps} placeholder="留空使用各任务默认时长" onChange={e => setMaxSteps(e.target.value)}/></label><label className="field">评测画面<select aria-label="评测画面" value={captureMode} onChange={e => setCaptureMode(e.target.value as CaptureMode)}><option value="video">视频录制＋预览</option><option value="preview">仅实时预览</option><option value="none">不采集画面</option></select></label></div>
    </fieldset>
    {compatibilityLoading ? <div className="compatibility-loading" role="status"><LoaderCircle size={15} className="spin"/>正在匹配模型与任务接口…</div> : compatibilityError ? <div className="model-error" role="alert"><XCircle size={16}/><span>{compatibilityError}</span><button className="text-button" onClick={() => setCompatibilityRefresh(value => value + 1)}>重新读取</button></div> : scope === 'single' && selectedCompatibility ? <div className="compatibility-summary"><CompatibilityBadge item={selectedCompatibility}/>{[...(selectedCompatibility.notes || []), ...(selectedCompatibility.reasons || [])].map((note, index) => <p key={index}>{note}</p>)}{selectedCompatibility.binding && <details className="model-evidence"><summary>查看实际适配配置</summary><pre>{JSON.stringify(selectedCompatibility.binding, null, 2)}</pre></details>}</div> : <div className="compatibility-counts"><span>可运行 <strong>{readyCount}</strong></span><span>资源或适配待齐 <strong>{pendingCount}</strong></span><span>不兼容 <strong>{incompatibleCount}</strong></span></div>}
    {!validInputs && <p className="evaluation-blocked" role="alert">每任务需 1–50 回合，种子为有效非负整数，步数为 1–20000。{initialStates && 'LIBERO 初态编号与回合数之和不能超过 50。'}</p>}
    <div className="evaluation-submit"><button className="button primary" disabled={scope === 'single' ? !canStartSingle : !canPlan} onClick={() => void prepare()}>{busy ? <LoaderCircle size={15} className="spin"/> : scope === 'single' ? <Play size={15}/> : <FileCheck2 size={15}/>} {busy === 'planning' ? '正在生成计划…' : busy === 'starting' ? '正在提交…' : scope === 'single' ? '启动模型评测' : '生成整套评测计划'}<ArrowUpRight size={14}/></button>{scope === 'suite' && <span>自动纳入可运行的实验适配任务</span>}</div>
    {plan && <div className="evaluation-plan"><div className="evaluation-plan-heading"><div><strong>评测计划</strong><p>请求 {plan.requested_tasks} 项 · 可运行 {plan.runnable_tasks} 项 · 暂不运行 {plan.excluded.length} 项</p></div>{scope === 'suite' && <button className="button primary" disabled={!!busy || !plan.runnable_tasks || batch?.plan_id === plan.id} onClick={() => void startPrepared()}>{busy === 'starting' ? <LoaderCircle size={14} className="spin"/> : <Play size={14}/>}{batch?.plan_id === plan.id ? '已提交此计划' : `启动 ${plan.runnable_tasks} 项评测`}</button>}</div>{!plan.runnable_tasks && <p className="evaluation-blocked">所选任务当前均无法运行，可查看下方具体原因。</p>}<details className="evaluation-plan-items" open={plan.runnable_tasks === 0}><summary>查看全部任务与适配方式</summary><div>{plan.items.map(item => <div className="evaluation-plan-row" key={item.task_id}><div><strong>{benchmark?.tasks.find(task => task.id === item.task_id)?.name || item.task_id}</strong><CompatibilityBadge item={item}/></div>{[...(item.notes || []), ...(item.reasons || [])].map((note, index) => <p key={index}>{note}</p>)}</div>)}</div></details></div>}
    {(batch || batchId) && <div className="evaluation-batch">
      <div className="evaluation-plan-heading"><div><strong>最近模型评测批次</strong><p>{batch?.benchmark_id || batch?.runs[0]?.benchmark_id || ''} · {batchId}</p></div>{batch && <span className={`badge status-${batchCleaned ? 'cleaned' : batch.status}`}>{batchCleaned ? '数据已清理' : runNames[batch.status]}</span>}{batch && ['queued', 'running'].includes(batch.status) && <button className="text-button" disabled={cancelling} onClick={() => void cancelBatch()}><Square size={12}/>{cancelling ? '正在停止…' : '停止批次'}</button>}</div>
      {batchError && <p className="model-error" role="alert">{batchError}</p>}
      {batch ? <>
        <div className="compatibility-counts"><span>已完成 <strong>{batch.completed_tasks} / {batch.planned_tasks}</strong></span><span>执行失败 <strong>{batch.failed_tasks}</strong></span><span>已取消 <strong>{batch.cancelled_tasks}</strong></span>{!!batch.deleted_tasks && <span>已删除 <strong>{batch.deleted_tasks}</strong></span>}<span>请求任务 <strong>{batch.requested_tasks}</strong></span></div>
        <div className="progress-track" role="progressbar" aria-label="模型评测批次进度" aria-valuenow={Math.min(batchFinishedTasks, batch.planned_tasks)} aria-valuemin={0} aria-valuemax={batch.planned_tasks}><div style={{width: `${batch.planned_tasks ? Math.min(100, batchFinishedTasks / batch.planned_tasks * 100) : 0}%`}}/></div>
        <p className="batch-note">任务是否成功由各回合原生判据决定，可进入运行详情查看。{batch.requested_tasks > batch.planned_tasks && ` 本计划另有 ${batch.requested_tasks - batch.planned_tasks} 项未纳入执行。`}{!!batch.deleted_tasks && ` 已删除 ${batch.deleted_tasks} 项运行数据，批次结果不完整，不生成汇总成功率。`}</p>
        {batchRuns.length ? <><div className="batch-run-list">{batchRuns.map(run => <button key={run.id} onClick={() => onSelectRun(run)}><span>{benchmarks.find(item => item.id === run.benchmark_id)?.tasks.find(task => task.id === run.task_id)?.name || run.task_id}{run.error && <small>{run.error}</small>}</span><span>{run.completed_episodes ?? 0} / {run.episodes} 回合</span><span className={`badge status-${run.status}`}>{runNames[run.status]}</span><ArrowUpRight size={14}/></button>)}</div><Pagination page={batchPage} total={batchRunCount} pageSize={10} onPageChange={page => setBatchPagination({id: batch.id, page})}/></> : <p className="batch-note">本批次运行数据已全部删除。</p>}
      </> : <div className="compatibility-loading"><LoaderCircle size={15} className="spin"/>正在恢复批次进度…</div>}
    </div>}
  </div>
}
