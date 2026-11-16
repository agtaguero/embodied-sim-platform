import { useEffect, useMemo, useRef, useState } from 'react'
import {
  CheckCircle2,
  Download,
  FlaskConical,
  LoaderCircle,
  Pause,
  Play,
  RefreshCw,
  Square,
  XCircle,
} from 'lucide-react'
import { api } from '../../shared/api'
import { usePolledResource } from '../../shared/usePolledResource'
import { DatasetOperations } from '../data/DatasetOperations'
import './generation.css'
import GenerationCapabilitiesPanel from './GenerationCapabilitiesPanel'
import GenerationBatchWorkbench from './GenerationBatchWorkbench'
import NativeValidationWorkbench from './NativeValidationWorkbench'
import type { GenerationDestination, GenerationNavigation } from './generation-navigation'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import { DataReturnLink, dataReturnParams, useDataDraft } from '../data/data-workspace-state'
import '../data/data-workspace.css'
import GenerationTasksPanel from './GenerationTasksPanel'
import './generation-workspace.css'

type Recipe = {
  id: string
  name: string
  benchmark_id: string
  task_id: string
  backend_id: string
  method: string
  robot_id: string | string[]
  control_mode: string
  description: string
  available: boolean
  reason: string
  dependencies_ready?: boolean
  dependency_reason?: string
  validation_status: string
  sampling_preset: string
  source_episode_count?: number
  source_kind?: 'dataset' | 'official'
  validation_accepted_episodes?: number
  validation_target_episodes?: number
  validation_quantity_shortfall?: boolean
  validation_note?: string
}
type Coverage = {
  benchmark_id: string
  total_tasks: number
  implemented_script_tasks: number
  validated_script_tasks: number
  implemented_policy_tasks: number
  validated_policy_tasks: number
  validated_augmentation_tasks: number
  implemented_source_replay_tasks: number
  validated_source_replay_tasks: number
  remaining_reason: string
}
type CatalogStatus = {
  state: 'loading' | 'ready' | 'error'
  checked_at: string | null
  error: string | null
  refreshing: boolean
  cached?: boolean
  stale?: boolean
}
type Catalog = { items: Recipe[]; coverage: Coverage[]; catalog_status: CatalogStatus }
const catalogPending = (value: Catalog) => value.catalog_status.state === 'loading' || value.catalog_status.refreshing
type GenerationPurpose = 'DATASET' | 'NATIVE_VALIDATION'
type GenerationRequest = {
  recipe_id: string
  purpose: GenerationPurpose
  target_episodes: number
  max_candidates: number
  max_wall_seconds: number
  max_steps: number
  seed: number
  max_bytes: number
  split: 'TRAIN' | 'DEV'
  source_dataset_id?: string
}
type Plan = {
  id: string
  status: 'READY' | 'BLOCKED'
  reasons: string[]
  request: GenerationRequest
  recipe: Recipe
  sha256: string
}
type NativeValidation = {
  status: string
  accepted_episodes: number
  target_episodes: number
  recorded_at: string
  dataset_id: string
}
type Job = {
  native_validation?: NativeValidation
  id: string
  purpose?: GenerationPurpose
  plan_id: string
  recipe_id: string
  status: string
  created_at: string
  requested_episodes: number
  accepted_episodes: number
  rejected_candidates: number
  attempted_candidates: number
  dataset_id?: string
  error?: string
  stopped_reason?: string
  data_asset_registration_error?: string | null
  task_failed_candidates?: number
  execution_error_candidates?: number
  unevaluated_candidates?: number
}
type Episode = {
  id?: string
  episode_id?: string
  candidate_id?: string
  T?: number
  steps?: number
  metadata?: Record<string, unknown>
}
type Dataset = {
  native_success_verified?: boolean
  format_verified?: boolean
  id: string
  status: string
  task_id: string
  recipe_id?: string
  accepted_episodes: number
  target_episodes: number
  created_at: string
  size_bytes: number
  split: string
  episodes: Episode[]
  source_dataset_ids?: string[]
  provenance?: Record<string, unknown>
  execution?: Record<string, unknown>
  data_asset_registration_error?: string | null
}
type EpisodeDetail = {
  frames: number
  image_keys: string[]
  fields: Record<string, { shape: number[]; dtype: string }>
  metadata?: Record<string, unknown>
}
const labels: Record<string, string> = {
  queued: '排队中',
  running: '生成中',
  succeeded: '已完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
  READY: '可用',
  PARTIAL: '部分完成',
  REJECTED: '未通过',
}
const active = (status: string) => status === 'queued' || status === 'running'
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const date = (value: string) =>
  new Date(value).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
const bytes = (value: number) => `${((value || 0) / 1024 ** 2).toFixed(1)} MiB`

export default function GenerationCenter({
  refreshToken,
  showNotice,
  navigation,
  onOpenDestination,
}: {
  view: 'generations' | 'datasets'
  refreshToken: number
  showNotice: (text: string, error?: boolean) => void
  navigation: GenerationNavigation | null
  onOpenDestination: (target: GenerationDestination) => void
}) {
  const route = useWorkspaceRoute()
  const jobId = route.params.get('job_id') || ''
  const page =
    route.view === 'create'
      ? { recipe: 'recipes', model: 'retired', batch: 'batches', validation: 'validation' }[
          route.params.get('method') || ''
        ] || 'routes'
      : route.params.has('batch_id')
        ? 'batches'
        : route.params.has('plan_id')
          ? 'retired'
          : jobId
            ? 'jobs'
            : 'tasks'
  const [selected, setSelected] = useState<Job | null>(null),
    [selectionError, setSelectionError] = useState('')
  const [logs, setLogs] = useState<{ time: string; level: string; message: string }[]>([]),
    [logError, setLogError] = useState('')
  const [revision, setRevision] = useState(0),
    [jobTab, setJobTab] = useState('overview')
  const [busy, setBusy] = useState(false)
  const operations = useRef({ sequence: 0 })
  const refresh = () => setRevision((value) => value + 1)
  const closeJob = () =>
    navigateWorkspace('data', 'tasks', {
      kind: 'generation',
      list_page: route.params.get('list_page') || undefined,
      q: route.params.get('q') || undefined,
    })
  const openDataset = (id: string) =>
    navigateWorkspace('data', 'datasets', { ...dataReturnParams(route), dataset_id: id })
  const catalog = usePolledResource<Catalog>('/generation-recipes?background=true', {
    enabled: page === 'recipes',
    intervalMs: 2000,
    refreshToken,
    pollWhile: catalogPending,
  })
  const datasetResource = usePolledResource<{ items: Dataset[] }>('/datasets', {
    enabled: page === 'recipes',
    intervalMs: 4000,
    refreshToken: refreshToken + revision,
  })
  const checkingCatalog = catalog.loading || (!catalog.error && !!(catalog.data && catalogPending(catalog.data)))
  const catalogError = catalog.error || catalog.data?.catalog_status.error || ''
  useEffect(() => {
    setJobTab('overview')
    const counter = operations.current
    counter.sequence++
    setBusy(false)
    return () => {
      counter.sequence++
    }
  }, [jobId])
  useEffect(() => {
    setSelected(null)
    setSelectionError('')
    if (page !== 'jobs' || !jobId) return
    const controller = new AbortController()
    let timer = 0
    const poll = async () => {
      try {
        const value = await api<Job>(`/generations/${encodeURIComponent(jobId)}`, { signal: controller.signal })
        if (controller.signal.aborted) return
        setSelected(value)
        setSelectionError('')
        if (active(value.status)) timer = window.setTimeout(() => void poll(), 4000)
      } catch (error) {
        if (!controller.signal.aborted) {
          setSelectionError(failure(error))
          timer = window.setTimeout(() => void poll(), 4000)
        }
      }
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [jobId, page, revision, refreshToken])
  useEffect(() => {
    setLogs([])
    setLogError('')
    if (!selected?.id || page !== 'jobs' || jobTab !== 'logs') return
    const controller = new AbortController()
    let timer = 0,
      cursor = 0
    const poll = async () => {
      try {
        const result = await api<{ lines: { time: string; level: string; message: string }[]; cursor: number }>(
          `/generations/${encodeURIComponent(selected.id)}/logs?cursor=${cursor}`,
          { signal: controller.signal },
        )
        if (controller.signal.aborted) return
        cursor = result.cursor
        setLogError('')
        setLogs((previous) => [...previous, ...result.lines].slice(-500))
      } catch (err) {
        if (!controller.signal.aborted) setLogError(failure(err))
      }
      if (!controller.signal.aborted && active(selected.status)) timer = window.setTimeout(() => void poll(), 2000)
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [selected?.id, selected?.status, page, jobTab, refreshToken, revision])
  const operate = async (job: Job, operation: 'cancel' | 'retry') => {
    if (busy) return
    const sequence = operations.current.sequence
    setBusy(true)
    try {
      const result = await api<Job>(`/generations/${encodeURIComponent(job.id)}/${operation}`, { method: 'POST' })
      if (sequence !== operations.current.sequence) return
      showNotice(operation === 'cancel' ? '已请求停止生成，完整数据会保留' : '已提交候选重试')
      if (result.id !== job.id)
        navigateWorkspace('data', 'jobs', { ...Object.fromEntries(route.params), job_id: result.id })
      else {
        setSelected(result)
        refresh()
      }
    } catch (err) {
      if (sequence === operations.current.sequence) showNotice(failure(err), true)
    } finally {
      if (sequence === operations.current.sequence) setBusy(false)
    }
  }
  const finalizeValidation = async (job: Job) => {
    if (busy) return
    const sequence = operations.current.sequence
    setBusy(true)
    try {
      await api(`/generations/${encodeURIComponent(job.id)}/validation`, { method: 'POST' })
      if (sequence !== operations.current.sequence) return
      showNotice('官方 LeRobot 写入读回通过，已登记本次原生验收证据')
      refresh()
    } catch (error) {
      if (sequence === operations.current.sequence)
        showNotice(`验收结果待核对：${failure(error)}。请刷新当前任务后重试。`, true)
    } finally {
      if (sequence === operations.current.sequence) setBusy(false)
    }
  }
  return (
    <div className="generation-center data-workspace">
      <DataReturnLink />
      {page === 'routes' && (
        <>
          <section className="section-panel generation-section">
            <div className="section-heading">
              <div>
                <h2>选择任务与生成方式</h2>
                <p>从下方目录核对任务支持的方式；已有明确配置时可直接进入表单。</p>
              </div>
            </div>
            <div className="generation-body generation-methods">
              {[
                { id: 'expert', name: '原生专家', text: 'benchmark 官方专家脚本或专家策略' },
                { id: 'replay', name: '示范回放', text: '回放已有源示范，不计为新增独立示范' },
                { id: 'augmentation', name: '原生示范扩增', text: '使用 benchmark 官方扩增方法' },
              ].map((item) => (
                <a key={item.id} href={workspaceHref('data', 'create', { method: 'recipe', native_method: item.id })}>
                  <strong>{item.name}</strong>
                  <span>{item.text}</span>
                </a>
              ))}
              <a href={workspaceHref('data', 'create', { method: 'batch' })}>
                <strong>组合生成批次</strong>
                <span>组合已冻结计划，核对整体预算</span>
              </a>
              <a href={workspaceHref('data', 'create', { method: 'validation' })}>
                <strong>批量原生验收</strong>
                <span>选择配方，预检冻结并保存验收批次</span>
              </a>
            </div>
          </section>
          <GenerationCapabilitiesPanel refreshToken={refreshToken} onOpen={onOpenDestination} />
        </>
      )}
      {page === 'validation' && <NativeValidationWorkbench refreshToken={refreshToken} />}
      {page === 'tasks' && <GenerationTasksPanel refreshToken={refreshToken} />}
      {page === 'batches' && (
        <GenerationBatchWorkbench refreshToken={refreshToken} showNotice={showNotice} onOpenDataset={openDataset} />
      )}
      {page === 'retired' && (
        <p role="alert" className="generation-error">
          模型采集已退役。已有 rollout 可在数据集中继续校验、预览和下载。
        </p>
      )}
      {page === 'recipes' && (
        <>
          <div className="generation-actions">
            <a className="text-button" href={workspaceHref('data', 'create')}>
              重新选择生成方式
            </a>
            <a className="text-button" href={workspaceHref('data', 'tasks', { kind: 'generation' })}>
              查看生成任务
            </a>
          </div>
          <p className="data-draft-note">配置草稿在本次页面会话内保留。</p>
          {datasetResource.error && (
            <ResourceError
              text={`源数据集读取失败：${datasetResource.error}`}
              onRetry={() => void datasetResource.refresh()}
            />
          )}
          <GenerationForm
            initialMethod={route.params.get('native_method') || ''}
            key={
              navigation?.entrypoint.kind === 'recipe'
                ? navigation.requestId
                : `recipe:${route.params.get('native_method') || ''}`
            }
            navigation={navigation?.entrypoint.kind === 'recipe' ? navigation : null}
            recipes={catalog.data?.items || []}
            datasets={datasetResource.data?.items || []}
            checking={checkingCatalog}
            catalogError={catalogError}
            historical={!!(catalog.data?.catalog_status.cached || catalog.data?.catalog_status.stale)}
            checkedAt={catalog.data?.catalog_status.checked_at || null}
            refreshing={catalog.refreshing || checkingCatalog}
            onRefresh={() => void catalog.refresh('/generation-recipes?background=true&refresh=true')}
            onCreated={(job) => navigateWorkspace('data', 'jobs', { job_id: job.id })}
            showNotice={showNotice}
          />
        </>
      )}
      {page === 'jobs' && (
        <>
          <div className="generation-actions">
            <button className="button secondary" onClick={closeJob}>
              返回生成任务
            </button>
            <button className="text-button" onClick={refresh}>
              刷新当前任务
            </button>
          </div>
          {!selected && !selectionError && <p role="status">正在读取指定作业…</p>}
          {selectionError && <ResourceError text={`指定作业读取失败：${selectionError}`} onRetry={refresh} />}
          {selected?.id === jobId && (
            <section className="section-panel generation-section">
              <div className="section-heading">
                <div>
                  <h2>
                    {selected.purpose === 'NATIVE_VALIDATION' ? '原生验收' : '生成任务'} ·{' '}
                    {labels[selected.status] || selected.status}
                  </h2>
                  <p>
                    {selected.recipe_id} · {selected.id}
                  </p>
                </div>
              </div>
              <div className="generation-body">
                <div className="generation-actions">
                  <button
                    className="text-button"
                    aria-pressed={jobTab === 'overview'}
                    onClick={() => setJobTab('overview')}
                  >
                    任务概况与产物
                  </button>
                  <button className="text-button" aria-pressed={jobTab === 'logs'} onClick={() => setJobTab('logs')}>
                    运行日志
                  </button>
                </div>
                {jobTab === 'overview' ? (
                  <>
                    {selected.purpose === 'NATIVE_VALIDATION' && (
                      <div>
                        <p>以下为原生执行与轨迹质检结果；能力准入还需官方 LeRobot v3 写入和读回核验。</p>
                        {selected.native_validation ? (
                          <p role="status">
                            已登记 {selected.native_validation.accepted_episodes} /{' '}
                            {selected.native_validation.target_episodes} 条成功轨迹证据 ·{' '}
                            {date(selected.native_validation.recorded_at)}。当前能力仍以配方重新检查为准。
                          </p>
                        ) : (
                          ['succeeded', 'partial'].includes(selected.status) &&
                          selected.dataset_id && (
                            <button
                              className="button secondary"
                              disabled={busy}
                              onClick={() => void finalizeValidation(selected)}
                            >
                              {busy && <LoaderCircle size={14} className="spin" />}官方导出、读回并登记验收
                            </button>
                          )
                        )}
                      </div>
                    )}
                    <p>
                      合格轨迹 {selected.accepted_episodes || 0} / {selected.requested_episodes} · 尝试{' '}
                      {selected.attempted_candidates || 0} · 未接纳 {selected.rejected_candidates || 0}
                    </p>
                    <p>
                      任务失败 {selected.task_failed_candidates ?? '未分类'} · 执行异常{' '}
                      {selected.execution_error_candidates ?? '未分类'} · 未判定／预算停止{' '}
                      {selected.unevaluated_candidates ?? '未分类'}
                    </p>
                    <progress
                      max={selected.requested_episodes}
                      value={selected.accepted_episodes || 0}
                      aria-label="合格轨迹产出进度"
                    />
                    {selected.error && (
                      <p className="generation-error" role="alert">
                        {selected.error}
                      </p>
                    )}
                    {selected.stopped_reason && <p>停止原因：{selected.stopped_reason}</p>}
                    {selected.data_asset_registration_error && (
                      <p className="generation-error" role="alert">
                        数据已发布，资产关联失败：{selected.data_asset_registration_error}
                        。请打开数据集详情重试关联，无需重新生成。
                      </p>
                    )}
                    <div className="generation-actions">
                      {active(selected.status) ? (
                        <button
                          className="button secondary"
                          disabled={busy}
                          onClick={() => void operate(selected, 'cancel')}
                        >
                          <Square size={13} />
                          停止生成
                        </button>
                      ) : (
                        ['partial', 'failed', 'interrupted', 'cancelled'].includes(selected.status) && (
                          <button
                            className="button secondary"
                            disabled={busy}
                            onClick={() => void operate(selected, 'retry')}
                          >
                            重试剩余目标
                          </button>
                        )
                      )}
                      {selected.dataset_id ? (
                        <button className="button secondary" onClick={() => openDataset(selected.dataset_id!)}>
                          查看发布数据
                        </button>
                      ) : (
                        <p>尚无已发布数据集。</p>
                      )}
                    </div>
                  </>
                ) : (
                  <>
                    {logError && <ResourceError text={`日志读取失败：${logError}`} onRetry={refresh} />}
                    <pre className="generation-logs" aria-label="生成日志">
                      {logs.length ? logs.map((line) => `[${line.time}] ${line.message}`).join('\n') : '暂无作业日志。'}
                    </pre>
                  </>
                )}
              </div>
            </section>
          )}
        </>
      )}
    </div>
  )
}

function ResourceError({ text, onRetry }: { text: string; onRetry: () => void }) {
  return (
    <div className="alert error" role="alert">
      <XCircle size={18} />
      <span>{text}</span>
      <button className="text-button" onClick={onRetry}>
        重试
      </button>
    </div>
  )
}

function GenerationForm({
  initialMethod,
  recipes,
  datasets,
  checking,
  catalogError,
  historical,
  checkedAt,
  refreshing,
  onRefresh,
  onCreated,
  showNotice,
  navigation,
}: {
  initialMethod: string
  navigation: GenerationNavigation | null
  recipes: Recipe[]
  datasets: Dataset[]
  checking: boolean
  catalogError: string
  historical?: boolean
  checkedAt: string | null
  refreshing: boolean
  onRefresh: () => void
  onCreated: (job: Job) => void
  showNotice: (text: string, error?: boolean) => void
}) {
  const draftKey = `recipe:${navigation?.entrypoint.kind === 'recipe' ? navigation.entrypoint.recipe_id : `manual:${initialMethod}`}:`
  const [benchmark, setBenchmark] = useDataDraft(draftKey + 'benchmark', navigation?.benchmark_id || 'maniskill')
  const [entryNotice, setEntryNotice] = useState(navigation ? '正在核对指定配方…' : '')
  const entryApplied = useRef(false)
  const [method, setMethod] = useDataDraft(
    draftKey + 'method',
    initialMethod === 'replay' ? 'SOURCE_REPLAY' : initialMethod === 'augmentation' ? 'DEMO_AUGMENT' : 'SCRIPT_PLANNER',
  )
  const [recipeId, setRecipeId] = useDataDraft(draftKey + 'recipeId', '')
  const [source, setSource] = useDataDraft(draftKey + 'source', '')
  const [purpose, setPurpose] = useDataDraft<GenerationPurpose>(draftKey + 'purpose', 'DATASET')
  const [target, setTarget] = useDataDraft(draftKey + 'target', 20)
  const [candidates, setCandidates] = useDataDraft(draftKey + 'candidates', 100)
  const [seconds, setSeconds] = useDataDraft(draftKey + 'seconds', 1800)
  const [steps, setSteps] = useDataDraft(draftKey + 'steps', 1000)
  const [seed, setSeed] = useDataDraft(draftKey + 'seed', 42)
  const [capacity, setCapacity] = useDataDraft(draftKey + 'capacity', 1024)
  const [split, setSplit] = useDataDraft<'TRAIN' | 'DEV'>(draftKey + 'split', 'TRAIN')
  const [plan, setPlan] = useState<Plan | null>(null)
  const [busy, setBusy] = useState(false)
  const pending = useRef<AbortController | null>(null)
  const choices = useMemo(
    () => recipes.filter((recipe) => recipe.benchmark_id === benchmark && recipe.method === method),
    [recipes, benchmark, method],
  )
  const recipe = choices.find((item) => item.id === recipeId)
  const validation = purpose === 'NATIVE_VALIDATION'
  const eligible = validation ? recipe?.dependencies_ready === true : recipe?.available
  const quantityShortfall =
    recipe?.validation_status === 'validated_partial' || recipe?.validation_quantity_shortfall === true
  const quantityNote =
    recipe?.validation_note ||
    (recipe?.validation_accepted_episodes !== undefined && recipe?.validation_target_episodes !== undefined
      ? `已验证 ${recipe.validation_accepted_episodes} / ${recipe.validation_target_episodes} 条成功轨迹，数量目标未达成。`
      : '已有合格成功轨迹，数量目标尚未达成。')
  const officialMimicGen =
    method === 'DEMO_AUGMENT' &&
    [
      'PickPlaceCounterToSink',
      'OpenDrawer',
      'CloseDrawer',
      'CloseFridgeDrawer',
      'OpenFridgeDrawer',
      'SlideDishwasherRack',
      'SlideOvenRack',
      'SlideToasterOvenRack',
      'OpenOven',
      'CloseOven',
      'OpenToasterOvenDoor',
      'CloseToasterOvenDoor',
      'OpenDishwasher',
      'CloseDishwasher',
      'OpenMicrowave',
      'CloseMicrowave',
      'OpenStandMixerHead',
      'CloseStandMixerHead',
      'OpenElectricKettleLid',
      'CloseElectricKettleLid',
      'TurnOnElectricKettle',
      'TurnOnSinkFaucet',
      'TurnOffSinkFaucet',
      'AdjustWaterTemperature',
      'TurnSinkSpout',
      'TurnOnToaster',
      'AdjustToasterOvenTemperature',
      'TurnOnToasterOven',
      'TurnOnMicrowave',
      'TurnOffMicrowave',
      'TurnOnStove',
      'TurnOffStove',
      'PreheatOven',
      'OpenBlenderLid',
      'CloseBlenderLid',
      'TurnOnBlender',
      'CoffeeServeMug',
      'CoffeeSetupMug',
      'StartCoffeeMachine',
      'CloseCabinet',
      'CloseFridge',
      'OpenCabinet',
      'OpenFridge',
    ].some((task) => recipe?.id === `robocasa.${task}.mimicgen.v1`) &&
    recipe?.source_kind === 'official'
  const requiresSource =
    (method === 'DEMO_AUGMENT' && !officialMimicGen) ||
    (method === 'SOURCE_REPLAY' && recipe?.source_kind === 'dataset')
  const sourceCount =
    recipe?.source_kind === 'dataset'
      ? datasets.find((item) => item.id === source)?.accepted_episodes || 0
      : recipe?.source_episode_count || 0
  useEffect(() => {
    if (navigation?.entrypoint.kind !== 'recipe' || entryApplied.current) return
    const id = navigation.entrypoint.recipe_id
    const targetRecipe = recipes.find(
      (item) => item.id === id && item.task_id === navigation.task_id && item.benchmark_id === navigation.benchmark_id,
    )
    if (!targetRecipe && checking) return
    entryApplied.current = true
    setPlan(null)
    setRecipeId(targetRecipe?.id || '')
    setBenchmark(targetRecipe?.benchmark_id || navigation.benchmark_id)
    setMethod(targetRecipe?.method || '')
    setEntryNotice(
      targetRecipe
        ? `已定位 ${navigation.task_name} 的配方 ${id}。请核对预算与源示范；尚未预检或创建作业。`
        : `无法定位指定配方 ${id}，或其任务归属已变化。已清空选择，请刷新目录或手动选择；未替换为其他配方。`,
    )
  }, [navigation, recipes, checking, setRecipeId, setBenchmark, setMethod])
  useEffect(() => {
    if (!navigation) return
    const timer = window.setTimeout(
      () => document.getElementById('generation-recipe-entry')?.scrollIntoView({ behavior: 'smooth', block: 'start' }),
      50,
    )
    return () => window.clearTimeout(timer)
  }, [navigation])
  useEffect(() => {
    setPlan(null)
    setBusy(false)
    return () => {
      pending.current?.abort()
      pending.current = null
    }
  }, [benchmark, method, recipeId, source, target, candidates, seconds, steps, seed, capacity, split, purpose])
  useEffect(() => {
    const parent = datasets.find((item) => item.id === source)
    if (requiresSource && parent && ['TRAIN', 'DEV'].includes(parent.split)) setSplit(parent.split as 'TRAIN' | 'DEV')
  }, [source, requiresSource, datasets, setSplit])
  useEffect(() => {
    const count = sourceCount
    if (method === 'SOURCE_REPLAY' && count) {
      setCandidates((value) => Math.min(value, count))
      setTarget((value) => Math.min(value, count))
    }
  }, [method, recipeId, sourceCount, setCandidates, setTarget])
  const sources = datasets.filter(
    (dataset) => dataset.status === 'READY' && dataset.task_id === recipe?.task_id && dataset.split !== 'TEST',
  )
  const valid =
    eligible &&
    [target, candidates, seconds, steps, seed].every(Number.isInteger) &&
    target >= 1 &&
    target <= 1000 &&
    candidates >= target &&
    candidates <= (method === 'SOURCE_REPLAY' ? sourceCount : 10000) &&
    seconds >= 10 &&
    seconds <= 86400 &&
    steps >= 1 &&
    steps <= 200000 &&
    capacity >= 1 &&
    capacity <= 8192 &&
    seed >= 0 &&
    seed <= 2147483647 &&
    (!requiresSource || sources.some((dataset) => dataset.id === source))
  const check = async () => {
    if (!valid || pending.current) return
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    setPlan(null)
    const request: GenerationRequest = {
      recipe_id: recipeId,
      purpose,
      target_episodes: target,
      max_candidates: candidates,
      max_wall_seconds: seconds,
      max_steps: steps,
      seed,
      max_bytes: Math.round(capacity * 1024 ** 2),
      split,
      ...(requiresSource ? { source_dataset_id: source } : {}),
    }
    try {
      const value = await api<Plan>('/generation-plans', {
        method: 'POST',
        body: JSON.stringify(request),
        signal: controller.signal,
      })
      if (!controller.signal.aborted) setPlan(value)
    } catch (err) {
      if (!controller.signal.aborted) showNotice(failure(err), true)
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (pending.current === controller) pending.current = null
    }
  }
  const refreshRecipes = () => {
    if (navigation && entryNotice) entryApplied.current = false
    onRefresh()
  }
  const start = async () => {
    if (!plan || plan.status !== 'READY' || pending.current) return
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    try {
      const job = await api<Job>('/generations', {
        method: 'POST',
        headers: { 'Idempotency-Key': plan.id },
        body: JSON.stringify({ plan_id: plan.id }),
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      onCreated(job)
      setPlan(null)
      showNotice(validation ? '原生验收作业已提交' : '生成作业已提交')
    } catch (err) {
      if (!controller.signal.aborted)
        showNotice(`提交结果待核对：${failure(err)}。可用同一冻结计划重试，或前往任务列表查看。`, true)
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (pending.current === controller) pending.current = null
    }
  }
  return (
    <section id="generation-recipe-entry" className="section-panel generation-entry-target">
      <div className="section-heading">
        <div>
          <h2>
            <FlaskConical size={18} />
            创建数据合成
          </h2>
          <p>选择原生方法、执行用途与预算；冻结计划和启动时重新核验依赖。</p>
        </div>
        <button className="text-button" disabled={refreshing} onClick={refreshRecipes}>
          <RefreshCw size={14} className={refreshing ? 'spin' : ''} />
          刷新配方
        </button>
      </div>
      <div className="generation-body">
        {entryNotice && (
          <p className="generation-entry-notice" role="status">
            {entryNotice}
          </p>
        )}
        <p role="status">
          {checking
            ? checkedAt
              ? '正在后台更新配方，当前展示上次检查结果。'
              : '正在检查本机配方，作业和数据集可先查看。'
            : checkedAt
              ? `${historical ? '历史展示快照，上次检查' : '配方检查时间'}：${date(checkedAt)}。`
              : '配方尚未完成检查。'}
          {checkedAt && checking && ` 上次检查：${date(checkedAt)}。`} 冻结计划和执行前会再次核验。
        </p>
        {catalogError && <ResourceError text={`配方检查失败：${catalogError}`} onRetry={refreshRecipes} />}
        <div className="generation-form-grid">
          <label>
            执行用途
            <select
              value={purpose}
              disabled={busy}
              onChange={(event) => setPurpose(event.target.value as GenerationPurpose)}
            >
              <option value="DATASET">数据生成 · 使用已验收能力</option>
              <option value="NATIVE_VALIDATION">原生验收 · 验证当前运行身份</option>
            </select>
          </label>
        </div>
        {validation && (
          <p role="status">
            验收使用真实原生执行与同样的轨迹质检。依赖就绪只允许提交验收，不代表能力已验证；作业完成后，在任务详情执行官方
            LeRobot v3 写入、读回与验收登记。目标数量和实际成功数量分别保留。
          </p>
        )}
        <h3>1. 选择任务、方法与来源</h3>
        <div className="generation-form-grid">
          <label>
            任务目录
            <select
              value={benchmark}
              disabled={busy}
              onChange={(event) => {
                setBenchmark(event.target.value)
                setRecipeId('')
                setEntryNotice('')
              }}
            >
              {navigation && <option value="">选择任务目录</option>}
              {navigation &&
                !['maniskill', 'robotwin', 'robocasa', 'libero', 'simpler', 'robodojo'].includes(
                  navigation.benchmark_id,
                ) && <option value={navigation.benchmark_id}>{navigation.benchmark_id}</option>}
              {['maniskill', 'robotwin', 'robocasa', 'libero', 'simpler', 'robodojo'].map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
          </label>
          <label>
            生成方法
            <select
              value={method}
              disabled={busy}
              onChange={(event) => {
                setMethod(event.target.value)
                setRecipeId('')
                setEntryNotice('')
              }}
            >
              {navigation && <option value="">选择生成方法</option>}
              <option value="SCRIPT_PLANNER">脚本／运动规划</option>
              <option value="POLICY_ROLLOUT">专家策略（含 PPO）</option>
              <option value="DEMO_AUGMENT">示范扩增</option>
              <option value="SOURCE_REPLAY">示范重放</option>
            </select>
          </label>
          <label className="generation-wide">
            任务与后端配方
            <select
              value={recipeId}
              disabled={busy || !choices.length}
              onChange={(event) => {
                setRecipeId(event.target.value)
                setEntryNotice('')
              }}
            >
              {choices.length > 0 && <option value="">明确选择此目录的配方</option>}
              {!choices.length && (
                <option value="">
                  {checking ? '正在检查配方…' : catalogError ? '配方检查暂不可用' : '该目录尚无此方法的生成配方'}
                </option>
              )}
              {choices.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.name} · {item.backend_id}
                  {!item.available ? '（待就绪）' : ''}
                </option>
              ))}
            </select>
          </label>
          {requiresSource && (
            <label className="generation-wide">
              源示范数据集
              <select value={source} disabled={busy} onChange={(event) => setSource(event.target.value)}>
                <option value="">选择同任务的合格源示范…</option>
                {sources.map((dataset) => (
                  <option key={dataset.id} value={dataset.id}>
                    {dataset.id} · {dataset.accepted_episodes} 条 · {dataset.split}
                  </option>
                ))}
              </select>
            </label>
          )}
          {officialMimicGen && (
            <p className="generation-wide">
              使用配方固定的 {sourceCount} 条官方源示范，通过官方 MimicGen
              生成新场景轨迹。整个源池及其原示范始终保持同一 TRAIN/DEV 划分。
            </p>
          )}
          {method === 'SOURCE_REPLAY' && (
            <p className="generation-wide">
              {recipe?.source_kind === 'dataset' ? '所选数据集' : '官方源'}包含 {sourceCount}{' '}
              条示范。种子决定源轨迹的选择起点；候选不重复，场景不扩增。同一源轨迹始终保持同一数据划分。
            </p>
          )}
        </div>
        <h3>2. 设置产量与预算</h3>
        <div className="generation-form-grid">
          <label>
            目标合格轨迹
            <input
              type="number"
              min={1}
              max={1000}
              value={target}
              disabled={busy}
              onChange={(event) => setTarget(Number(event.target.value))}
            />
          </label>
          <label>
            最多尝试候选
            <input
              type="number"
              min={target}
              max={method === 'SOURCE_REPLAY' ? sourceCount : 10000}
              value={candidates}
              disabled={busy}
              onChange={(event) => setCandidates(Number(event.target.value))}
            />
          </label>
          <label>
            时间预算（秒）
            <input
              type="number"
              min={10}
              max={86400}
              value={seconds}
              disabled={busy}
              onChange={(event) => setSeconds(Number(event.target.value))}
            />
          </label>
          <label>
            数据划分
            <select
              value={split}
              disabled={busy || requiresSource}
              onChange={(event) => setSplit(event.target.value as 'TRAIN' | 'DEV')}
            >
              <option value="TRAIN">TRAIN · 训练</option>
              <option value="DEV">DEV · 开发验证</option>
            </select>
            <small>{requiresSource ? '派生数据继承源示范的划分。' : '同源派生数据保持同一划分。'}</small>
          </label>
        </div>
        <details className="generation-advanced">
          <summary>
            高级预算与随机种子 · 每条 {steps} 步 / {capacity} MiB / seed {seed}
          </summary>
          <div className="generation-form-grid">
            <label>
              每条轨迹最多控制步
              <input
                type="number"
                min={1}
                max={200000}
                value={steps}
                disabled={busy}
                onChange={(event) => setSteps(Number(event.target.value))}
              />
            </label>
            <label>
              随机种子
              <input
                type="number"
                min={0}
                max={2147483647}
                value={seed}
                disabled={busy}
                onChange={(event) => setSeed(Number(event.target.value))}
              />
            </label>
            <label>
              数据容量预算（MiB）
              <input
                type="number"
                min={1}
                max={8192}
                value={capacity}
                disabled={busy}
                onChange={(event) => setCapacity(Number(event.target.value))}
              />
            </label>
          </div>
        </details>
        {recipe && (
          <div className={`generation-recipe-note ${eligible ? (quantityShortfall ? 'partial' : '') : 'unavailable'}`}>
            <strong>
              {validation
                ? eligible
                  ? historical
                    ? '上次检查依赖就绪，提交前将重新核验'
                    : '依赖已检查，可提交原生验收'
                  : '原生验收依赖尚未就绪'
                : !recipe.available
                  ? '此组合暂不可提交'
                  : quantityShortfall
                    ? historical
                      ? '上次检查此组合按部分成功准入（数量未达标）'
                      : '此组合按部分成功准入（数量未达标）'
                    : historical
                      ? '上次检查此组合已通过生成验收'
                      : '此组合已通过生成验收'}
            </strong>
            {!validation && recipe.available && quantityShortfall && <p>{quantityNote}</p>}
            <p>
              {validation
                ? eligible
                  ? recipe.description
                  : recipe.dependency_reason || '请刷新配方完成依赖检查'
                : recipe.available
                  ? recipe.description
                  : recipe.reason}
            </p>
            <small>
              {Array.isArray(recipe.robot_id) ? recipe.robot_id.join(' + ') : recipe.robot_id} · {recipe.control_mode} ·{' '}
              {recipe.sampling_preset}
            </small>
          </div>
        )}
        {!choices.length && !checking && !catalogError && (
          <p className="generation-empty">该任务目录的生成方法尚未接入。已有任务评测能力与数据合成能力分别验收。</p>
        )}
        <h3>3. 核验并提交</h3>
        <div className="generation-actions">
          <button className="button secondary" disabled={!valid || busy} onClick={() => void check()}>
            {busy ? <LoaderCircle size={15} className="spin" /> : <CheckCircle2 size={15} />}检查并冻结计划
          </button>
          {plan && (
            <>
              <span className="generation-plan-status">
                {plan.status === 'READY' ? '计划就绪，执行版本已固定' : plan.reasons.join('；')}
              </span>
              <button
                className="button primary"
                disabled={plan.status !== 'READY' || busy}
                onClick={() => void start()}
              >
                <Play size={14} />
                {validation ? '开始原生验收' : '开始生成'}
              </button>
            </>
          )}
        </div>
      </div>
    </section>
  )
}

export function DatasetDetail({
  id,
  onClose,
  onDeleted,
  refreshToken = 0,
}: {
  id: string
  onClose: () => void
  onDeleted: () => void
  refreshToken?: number
}) {
  const [dataset, setDataset] = useState<Dataset | null>(null)
  const [episodeId, setEpisodeId] = useState('')
  const [detail, setDetail] = useState<EpisodeDetail | null>(null)
  const [frame, setFrame] = useState(0)
  const [field, setField] = useState('')
  const [playing, setPlaying] = useState(false)
  const [error, setError] = useState('')
  const [bindingRevision, setBindingRevision] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setError('')
    setDataset(null)
    setEpisodeId('')
    setDetail(null)
    setPlaying(false)
    void api<Dataset>(`/datasets/${encodeURIComponent(id)}`, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return
        setDataset(value)
        const first = value.episodes?.[0]
        setEpisodeId(first?.id || first?.episode_id || first?.candidate_id || '')
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err))
      })
    return () => controller.abort()
  }, [id, refreshToken, bindingRevision])
  useEffect(() => {
    setPlaying(false)
    setFrame(0)
    setDetail(null)
    setError('')
    if (!episodeId) return
    const controller = new AbortController()
    void api<EpisodeDetail>(`/datasets/${encodeURIComponent(id)}/episodes/${encodeURIComponent(episodeId)}`, {
      signal: controller.signal,
    })
      .then((value) => {
        if (controller.signal.aborted) return
        setDetail(value)
        setField(value.image_keys?.[0] || '')
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err))
      })
    return () => controller.abort()
  }, [id, episodeId])
  useEffect(() => {
    if (!playing || !detail) return
    const timer = window.setInterval(
      () =>
        setFrame((previous) => {
          if (previous + 1 >= detail.frames) {
            setPlaying(false)
            return previous
          }
          return previous + 1
        }),
      100,
    )
    return () => window.clearInterval(timer)
  }, [playing, detail])
  const imageUrl =
    detail && field
      ? `/api/datasets/${encodeURIComponent(id)}/episodes/${encodeURIComponent(episodeId)}/frame?index=${frame}&field=${encodeURIComponent(field)}`
      : ''
  return (
    <section className="section-panel generation-section">
      <div className="section-heading">
        <div>
          <h2>数据集详情与回放</h2>
          <p>{id}</p>
        </div>
        <div className="generation-actions">
          <a className="button secondary" href={`/api/datasets/${encodeURIComponent(id)}/download`}>
            <Download size={14} />
            下载 ZIP
          </a>
          <button className="text-button" onClick={onClose}>
            收起
          </button>
        </div>
      </div>
      <div className="generation-body">
        {error && (
          <p className="generation-error" role="alert">
            {error}
          </p>
        )}
        {dataset && (
          <>
            <div className="generation-dataset-summary">
              <span>{dataset.task_id}</span>
              <span>{labels[dataset.status] || dataset.status}</span>
              <span>{dataset.accepted_episodes} 条轨迹</span>
              <span>{dataset.split}</span>
              <span>{bytes(dataset.size_bytes)}</span>
              <span>
                {dataset.native_success_verified
                  ? '原生成功已验证'
                  : dataset.format_verified
                    ? '格式已核验 · 原生成功未验证'
                    : '原生成功未验证'}
              </span>
            </div>
            {dataset.data_asset_registration_error && (
              <p className="generation-error" role="alert">
                数据文件已保留，资产关联失败：{dataset.data_asset_registration_error}。
                <button className="text-button" onClick={() => setBindingRevision((value) => value + 1)}>
                  重试资产关联
                </button>
              </p>
            )}
            <div className="generation-form-grid">
              <label>
                轨迹
                <select value={episodeId} onChange={(event) => setEpisodeId(event.target.value)}>
                  {dataset.episodes.map((episode, index) => {
                    const key = episode.id || episode.episode_id || episode.candidate_id || String(index)
                    return (
                      <option key={key} value={key}>
                        轨迹 {index + 1} · {key}
                      </option>
                    )
                  })}
                </select>
              </label>
              {detail && (
                <label>
                  相机
                  <select
                    value={field}
                    onChange={(event) => {
                      setField(event.target.value)
                      setError('')
                    }}
                  >
                    {detail.image_keys.map((key) => (
                      <option key={key}>{key}</option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {imageUrl && (
              <div className="generation-player">
                <img
                  src={imageUrl}
                  alt={`真实轨迹 ${episodeId} 的第 ${frame} 帧`}
                  onError={() => {
                    setPlaying(false)
                    setError('图像读取失败，请检查数据完整性')
                  }}
                />
                <div className="generation-actions">
                  <button
                    className="button secondary"
                    onClick={() => {
                      if (frame === (detail?.frames || 1) - 1) setFrame(0)
                      setPlaying((value) => !value)
                    }}
                  >
                    {playing ? <Pause size={14} /> : <Play size={14} />} {playing ? '暂停' : '播放'}
                  </button>
                  <input
                    aria-label="轨迹帧"
                    type="range"
                    min={0}
                    max={(detail?.frames || 1) - 1}
                    value={frame}
                    onChange={(event) => {
                      setPlaying(false)
                      setFrame(Number(event.target.value))
                    }}
                  />
                  <span>
                    {frame + 1} / {detail?.frames}
                  </span>
                </div>
                <small>逐帧查看采集的真实观测；播放速度为 10 帧／秒。</small>
              </div>
            )}
            {detail && (
              <details className="generation-metadata">
                <summary>查看数据字段、单位与执行来源</summary>
                <pre>{JSON.stringify({ fields: detail.fields, metadata: detail.metadata }, null, 2)}</pre>
              </details>
            )}
            <DatasetOperations id={id} onDeleted={onDeleted} />
          </>
        )}
      </div>
    </section>
  )
}
