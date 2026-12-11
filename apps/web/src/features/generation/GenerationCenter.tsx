import { lazy, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  FlaskConical,
  Gamepad2,
  LoaderCircle,
  Play,
  RefreshCw,
  Square,
  XCircle,
} from 'lucide-react'
import { api } from '../../shared/api'
import { catalogPath, catalogPending, useGenerationCatalog, type CatalogRefreshReceipt } from './generation-catalog'
import './generation.css'
import GenerationCapabilitiesPanel from './GenerationCapabilitiesPanel'
import GenerationBatchWorkbench from './GenerationBatchWorkbench'
import NativeValidationWorkbench from './NativeValidationWorkbench'
import type { GenerationDestination, GenerationNavigation } from './generation-navigation'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import { DataReturnLink, dataReturnParams, dataReturnTarget, useDataDraft } from '../data/data-workspace-state'
import '../data/data-workspace.css'
import { needsDataset, useSourceDatasets } from './source-datasets'
import InvalidDatasetNotice from '../data/InvalidDatasetNotice'
import GenerationTasksPanel from './GenerationTasksPanel'
import './generation-workspace.css'
import { shown } from '../../shared/display'
import { isGenerationPlanCheck, readCheckedPlan, type GenerationPlanCheck } from './plan-check'

const CaptureCenter = lazy(() => import('./CaptureCenter'))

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
  prepared_version?: string
  preparation_state?: 'preparing' | 'failed' | 'ready' | 'unpublished'
  recipe_target?: string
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
  declared_only?: boolean
  cached?: boolean
  stale?: boolean
  evidence_unavailable?: boolean
  explicit_refresh?: CatalogRefreshReceipt
}
type Catalog = { items: Recipe[]; coverage: Coverage[]; catalog_status: CatalogStatus }
type GenerationPurpose = 'DATASET' | 'NATIVE_VALIDATION'
type GenerationRequest = {
  recipe_id: string
  recipe_target?: string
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
type PendingGenerationPlan = {
  id: string
  benchmark: string
  task: string
  method: string
  request: GenerationRequest
}
function savedGenerationCheck(key: string): PendingGenerationPlan | null {
  try {
    const value = JSON.parse(sessionStorage.getItem(key) || 'null')
    return typeof value?.id === 'string' &&
      /^gcheck-[a-f0-9]{64}$/.test(value.id) &&
      typeof value.request?.recipe_id === 'string'
      ? value
      : null
  } catch {
    return null
  }
}
type NativeValidation = {
  status: string
  accepted_episodes: number
  target_episodes: number
  recorded_at: string
  dataset_id: string
  export_id?: string
}
type ValidationRegistration = {
  id: string
  status: 'QUEUED' | 'ACTIVE' | 'SUCCEEDED' | 'FAILED' | 'EXPIRED' | 'CANCELLED'
  error?: string
}
const registering = (receipt?: ValidationRegistration) => receipt?.status === 'QUEUED' || receipt?.status === 'ACTIVE'
type Job = {
  dispatch?: import('../../shared/api').DispatchReceipt
  native_validation?: NativeValidation
  validation_registration?: ValidationRegistration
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
const labels: Record<string, string> = {
  queued: '排队中',
  running: '生成中',
  succeeded: '已完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
}
const active = (status: string) => status === 'queued' || status === 'running'
const logWindow = 500
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const date = (value: string) =>
  new Date(value).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })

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
      ? { model: 'retired', batch: 'batches', validation: 'validation', teleop: 'teleop' }[
          route.params.get('method') || ''
        ] || 'recipes'
      : route.params.get('batch_id')
        ? 'batches'
        : route.params.has('plan_id')
          ? 'retired'
          : jobId
            ? 'jobs'
            : 'tasks'
  const [selected, setSelected] = useState<Job | null>(null),
    [selectionError, setSelectionError] = useState('')
  const [logs, setLogs] = useState<{ time: string; level: string; message: string }[] | null>(null),
    [logError, setLogError] = useState('')
  const [revision, setRevision] = useState(0),
    [jobTab, setJobTab] = useState('overview')
  const [busy, setBusy] = useState(false)
  const operations = useRef({ sequence: 0 })
  const refresh = () => setRevision((value) => value + 1)
  const returnTarget = dataReturnTarget(route.params)
  const jobListHref =
    returnTarget?.href ??
    workspaceHref('data', 'tasks', {
      kind: route.params.get('kind') || 'generation',
      list_page: route.params.get('list_page') || undefined,
      q: route.params.get('q') || undefined,
      status: route.params.get('status') || undefined,
    })
  const openDataset = (id: string) =>
    navigateWorkspace('data', 'datasets', { ...dataReturnParams(route), dataset_id: id })
  const catalog = useGenerationCatalog<Catalog>(refreshToken, page === 'recipes')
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
        if (
          !value.native_validation &&
          (registering(value.validation_registration) || value.validation_registration?.status === 'SUCCEEDED')
        )
          timer = window.setTimeout(() => void poll(), 1500)
        else if (active(value.status)) timer = window.setTimeout(() => void poll(), 4000)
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
    setLogs(null)
    setLogError('')
    if (!selected?.id || page !== 'jobs' || jobTab !== 'logs') return
    const controller = new AbortController()
    let timer = 0,
      cursor = 0
    const poll = async () => {
      try {
        const result = await api<{ lines: { time: string; level: string; message: string }[]; cursor: number }>(
          `/generations/${encodeURIComponent(selected.id)}/logs?cursor=${cursor}&tail=${logWindow}`,
          { signal: controller.signal },
        )
        if (controller.signal.aborted) return
        cursor = result.cursor
        setLogError('')
        setLogs((previous) => [...(previous ?? []), ...result.lines].slice(-logWindow))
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
  const finalizeValidation = async (job: Job, cancelId?: string) => {
    if (busy) return
    const sequence = operations.current.sequence
    setBusy(true)
    try {
      const path = `/generations/${encodeURIComponent(job.id)}/validation`
      await api(cancelId ? `${path}/${encodeURIComponent(cancelId)}/cancel` : path, {
        method: 'POST',
        headers: { Prefer: 'respond-async', 'Idempotency-Key': crypto.randomUUID() },
      })
      if (sequence !== operations.current.sequence) return
      refresh()
    } catch (error) {
      if (sequence === operations.current.sequence) {
        showNotice(failure(error), true)
        refresh()
      }
    } finally {
      if (sequence === operations.current.sequence) setBusy(false)
    }
  }
  return (
    <div className="generation-center data-workspace">
      {page !== 'jobs' && page !== 'batches' && <DataReturnLink />}
      {page === 'teleop' && (
        <>
          <a className="text-button generation-entry-links" href={workspaceHref('data', 'create')}>
            <ArrowLeft size={14} />
            返回新建生成
          </a>
          <CaptureCenter key={route.params.get('recipe')} initialRecipe={route.params.get('recipe') || undefined} />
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
          <nav className="generation-actions generation-entry-links" aria-label="其他创建方式">
            <a className="button secondary" href={workspaceHref('data', 'create', { method: 'teleop' })}>
              <Gamepad2 size={16} />
              遥操采集
            </a>
            <a className="text-button" href={workspaceHref('data', 'create', { method: 'batch' })}>
              组合生成批次
            </a>
            <a className="text-button" href={workspaceHref('data', 'create', { method: 'validation' })}>
              批量原生验收
            </a>
            <a className="text-button" href={workspaceHref('data', 'tasks', { kind: 'generation' })}>
              查看生成任务
            </a>
          </nav>
          <GenerationForm
            key={navigation?.entrypoint.kind === 'recipe' ? navigation.requestId : 'manual'}
            taskIndex={<GenerationCapabilitiesPanel refreshToken={refreshToken} onOpen={onOpenDestination} />}
            navigation={navigation?.entrypoint.kind === 'recipe' ? navigation : null}
            recipes={catalog.data?.items || []}
            refreshToken={refreshToken + revision}
            checking={checkingCatalog}
            catalogError={catalogError}
            partialEvidence={!catalog.error && catalog.data?.catalog_status.evidence_unavailable === true}
            historical={!!(catalog.data?.catalog_status.cached || catalog.data?.catalog_status.stale)}
            declaredOnly={catalog.data?.catalog_status.declared_only === true}
            checkedAt={catalog.data?.catalog_status.checked_at || null}
            refreshReceipt={catalog.data?.catalog_status.explicit_refresh}
            refreshing={catalog.refreshing || checkingCatalog}
            onRefresh={() => void catalog.refresh(catalogPath + '&refresh=true')}
            onCreated={(job) => navigateWorkspace('data', 'jobs', { job_id: job.id })}
            showNotice={showNotice}
          />
        </>
      )}
      {page === 'jobs' && (
        <>
          <div className="generation-actions">
            <a className="button secondary" href={jobListHref}>
              {`返回${returnTarget?.label ?? '生成任务'}`}
            </a>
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
                    {selected.purpose === 'NATIVE_VALIDATION' ? '原生验收' : '生成任务'} /{' '}
                    {labels[selected.status] || selected.status}
                  </h2>
                  <p>
                    {selected.recipe_id} / {selected.id}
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
                        <p>原生轨迹通过质检后，还需经官方 LeRobot v3 写入和读回才能登记。</p>
                        {selected.native_validation ? (
                          <p role="status">
                            已登记 {selected.native_validation.accepted_episodes} /{' '}
                            {selected.native_validation.target_episodes} 条成功轨迹证据，
                            {date(selected.native_validation.recorded_at)}。当前能力仍以配方重新检查为准。
                            {selected.native_validation.export_id && (
                              <a
                                className="text-button"
                                href={`/api/dataset-exports/${encodeURIComponent(selected.native_validation.export_id)}`}
                                download
                              >
                                下载已核验的 LeRobot v3
                              </a>
                            )}
                          </p>
                        ) : registering(selected.validation_registration) ? (
                          <p role="status">
                            {selected.validation_registration?.status === 'QUEUED'
                              ? '官方导出已排队'
                              : '正在导出并核对轨迹'}
                            ，完成后会在这里显示登记结果。
                            <button
                              className="text-button"
                              disabled={busy}
                              onClick={() => void finalizeValidation(selected, selected.validation_registration?.id)}
                            >
                              取消官方导出
                            </button>
                          </p>
                        ) : (
                          ['succeeded', 'partial'].includes(selected.status) &&
                          selected.dataset_id && (
                            <>
                              {selected.validation_registration?.error && (
                                <p role="alert">{selected.validation_registration.error}</p>
                              )}
                              <button
                                className="button secondary"
                                disabled={busy}
                                onClick={() => void finalizeValidation(selected)}
                              >
                                {busy && <LoaderCircle size={14} className="spin" />}官方导出、读回并登记验收
                              </button>
                            </>
                          )
                        )}
                      </div>
                    )}
                    <p>
                      合格轨迹 {selected.accepted_episodes || 0} / {selected.requested_episodes}，尝试{' '}
                      {selected.attempted_candidates || 0}，未接纳 {selected.rejected_candidates || 0}
                    </p>
                    <p>
                      任务失败 {selected.task_failed_candidates ?? '未分类'}，执行异常{' '}
                      {selected.execution_error_candidates ?? '未分类'}，未判定／预算停止{' '}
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
                    {selected.dispatch && (
                      <p>
                        队列状态 {selected.dispatch.state} · 排队截止{' '}
                        {new Date(selected.dispatch.queue_deadline_at).toLocaleString()}
                        {selected.dispatch.reason && <> · {selected.dispatch.reason}</>}
                        {selected.dispatch.task_ids.map((id) => (
                          <span key={id}>
                            {' '}
                            · <a href={`/api/v2/tasks/${encodeURIComponent(id)}/events`}>任务事件 {id}</a>
                          </span>
                        ))}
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
                    {logs?.length === logWindow && <p>仅显示最近 {logWindow} 条日志。</p>}
                    {logs?.length ? (
                      <pre className="generation-logs" aria-label="生成日志">
                        {logs.map((line) => `[${line.time}] ${line.message}`).join('\n')}
                      </pre>
                    ) : (
                      !logError && (
                        <p role="status">
                          {logs === null
                            ? '正在读取运行日志…'
                            : active(selected.status)
                              ? '等待作业写入日志…'
                              : '此作业没有可读取的日志记录。'}
                        </p>
                      )
                    )}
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
      <XCircle size={16} />
      <span>{text}</span>
      <button className="text-button" onClick={onRetry}>
        重试
      </button>
    </div>
  )
}

const benchmarkIds = ['maniskill', 'robotwin', 'robocasa', 'libero', 'simpler', 'robodojo']
const generationMethods = [
  { id: 'SCRIPT_PLANNER', name: '脚本／运动规划', text: '官方专家脚本或运动规划生成新轨迹' },
  { id: 'POLICY_ROLLOUT', name: '专家策略（含 PPO）', text: '固定专家策略在原生环境中执行' },
  { id: 'DEMO_AUGMENT', name: '示范扩增', text: 'benchmark 官方扩增方法生成新场景轨迹' },
  { id: 'SOURCE_REPLAY', name: '示范重放', text: '回放已有源示范，不计为新增独立示范' },
]
const wizardSteps = ['选择任务', '生成方式与参数', '预检与冻结', '提交生成']

function qualificationSummary(recipes: Recipe[]) {
  return `普通生成 ${recipes.filter((item) => item.available).length} 项 · 原生验收 ${recipes.filter((item) => item.dependencies_ready).length} 项`
}

function recipeStatus(recipe: Recipe, validation: boolean, declaredOnly?: boolean) {
  if (recipe.preparation_state === 'preparing') return '准备中'
  if (recipe.preparation_state === 'failed') return '准备失败'
  if (declaredOnly) return '资格待预检'
  if (validation) return recipe.dependencies_ready ? '可原生验收' : '验收依赖未就绪'
  if (recipe.available) return '可普通生成'
  return recipe.dependencies_ready ? '待原生验收' : '暂不可生成'
}

function GenerationForm({
  taskIndex,
  recipes,
  refreshToken,
  checking,
  catalogError,
  partialEvidence,
  historical,
  declaredOnly,
  checkedAt,
  refreshReceipt,
  refreshing,
  onRefresh,
  onCreated,
  showNotice,
  navigation,
}: {
  taskIndex: ReactNode
  navigation: GenerationNavigation | null
  recipes: Recipe[]
  refreshToken: number
  checking: boolean
  catalogError: string
  partialEvidence: boolean
  historical?: boolean
  declaredOnly?: boolean
  checkedAt: string | null
  refreshReceipt?: CatalogRefreshReceipt
  refreshing: boolean
  onRefresh: () => void
  onCreated: (job: Job) => void
  showNotice: (text: string, error?: boolean) => void
}) {
  const draftKey = `recipe:${navigation?.entrypoint.kind === 'recipe' ? navigation.entrypoint.recipe_id : 'manual'}:`
  const storageKey = 'sim-platform:generation-plan-check:' + draftKey
  const [saved, setSaved] = useState(() => savedGenerationCheck(storageKey))
  const restored = saved?.request
  const [benchmark, setBenchmark] = useDataDraft(
    draftKey + 'benchmark',
    saved?.benchmark || navigation?.benchmark_id || 'maniskill',
  )
  const [entryNotice, setEntryNotice] = useState(navigation ? '正在核对指定配方…' : '')
  const entryApplied = useRef(false)
  const [task, setTask] = useDataDraft(draftKey + 'task', saved?.task || '')
  const [method, setMethod] = useDataDraft(draftKey + 'method', saved?.method || '')
  const [step, setStep] = useState(saved ? 3 : 1)
  const [recipeId, setRecipeId] = useDataDraft(draftKey + 'recipeId', restored?.recipe_id || '')
  const [source, setSource] = useDataDraft(draftKey + 'source', restored?.source_dataset_id || '')
  const [purpose, setPurpose] = useDataDraft<GenerationPurpose>(draftKey + 'purpose', restored?.purpose ?? 'DATASET')
  const [target, setTarget] = useDataDraft(draftKey + 'target', restored?.target_episodes ?? 20)
  const [candidates, setCandidates] = useDataDraft(draftKey + 'candidates', restored?.max_candidates ?? 100)
  const [seconds, setSeconds] = useDataDraft(draftKey + 'seconds', restored?.max_wall_seconds ?? 1800)
  const [steps, setSteps] = useDataDraft(draftKey + 'steps', restored?.max_steps ?? 1000)
  const [seed, setSeed] = useDataDraft(draftKey + 'seed', restored?.seed ?? 42)
  const [capacity, setCapacity] = useDataDraft(draftKey + 'capacity', restored ? restored.max_bytes / 1024 ** 2 : 1024)
  const [split, setSplit] = useDataDraft<'TRAIN' | 'DEV'>(draftKey + 'split', restored?.split ?? 'TRAIN')
  const [plan, setPlan] = useState<Plan | null>(null)
  const [progress, setProgress] = useState<GenerationPlanCheck | null>(null)
  const [readError, setReadError] = useState('')
  const [readAgain, setReadAgain] = useState(0)
  const [busy, setBusy] = useState(false)
  const pending = useRef<AbortController | null>(null)
  const benchmarkRecipes = useMemo(
    () => recipes.filter((item) => item.benchmark_id === benchmark),
    [recipes, benchmark],
  )
  const recipesByTask = useMemo(() => {
    const groups = new Map<string, Recipe[]>()
    for (const item of benchmarkRecipes) {
      const group = groups.get(item.task_id)
      if (group) group.push(item)
      else groups.set(item.task_id, [item])
    }
    return groups
  }, [benchmarkRecipes])
  const tasks = useMemo(() => [...recipesByTask.keys()].sort(), [recipesByTask])
  const taskRecipes = useMemo(() => recipesByTask.get(task) ?? [], [recipesByTask, task])
  const choices = useMemo(() => taskRecipes.filter((item) => item.method === method), [taskRecipes, method])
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
  const officialMimicGen = method === 'DEMO_AUGMENT' && recipe?.source_kind === 'official'
  const requiresSource = needsDataset(recipe)
  // While the catalog is loading, the accepted request identifies its own source.
  const pendingSource = restored?.recipe_id === recipeId ? restored.source_dataset_id || '' : source
  const planSource = recipe ? (requiresSource ? source : '') : pendingSource
  const recipeTarget = recipe ? recipe.recipe_target : restored?.recipe_target
  const form = useMemo<GenerationRequest>(
    () => ({
      recipe_id: recipeId,
      ...(recipeTarget ? { recipe_target: recipeTarget } : {}),
      purpose,
      target_episodes: target,
      max_candidates: candidates,
      max_wall_seconds: seconds,
      max_steps: steps,
      seed,
      max_bytes: Math.round(capacity * 1024 ** 2),
      split,
      ...(planSource ? { source_dataset_id: planSource } : {}),
    }),
    [recipeId, recipeTarget, purpose, target, candidates, seconds, steps, seed, capacity, split, planSource],
  )
  useEffect(() => {
    if (!saved) return
    if (
      saved.benchmark !== benchmark ||
      saved.task !== task ||
      saved.method !== method ||
      JSON.stringify(saved.request) !== JSON.stringify(form)
    ) {
      setSaved(null)
      setProgress(null)
      setReadError('')
      try {
        sessionStorage.removeItem(storageKey)
      } catch {
        /* The server retains its receipt. */
      }
      return
    }
    const controller = new AbortController()
    setReadError('')
    void readCheckedPlan<Plan>(saved.id, controller.signal, setProgress)
      .then((value) => {
        if (controller.signal.aborted) return
        if (
          Object.entries(form).some(([key, wanted]) => value.request[key as keyof GenerationRequest] !== wanted) ||
          (value.request.source_dataset_id || '') !== (form.source_dataset_id || '')
        )
          throw new Error('已冻结的配方、输入或预算与原表单不同')
        setPlan(value)
      })
      .catch((error) => {
        if (!controller.signal.aborted) setReadError(failure(error))
      })
    return () => controller.abort()
  }, [saved, form, benchmark, task, method, storageKey, readAgain])
  const datasetResource = useSourceDatasets(recipe && requiresSource ? [recipe.task_id] : [], refreshToken)
  const sources = datasetResource.items
  const selectedSource = sources.find((item) => item.id === source)
  const sourceCount =
    recipe?.source_kind === 'dataset' ? selectedSource?.accepted_episodes : recipe?.source_episode_count
  const candidateLimit = method === 'SOURCE_REPLAY' && sourceCount !== undefined ? Math.min(sourceCount, 10000) : 10000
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
    setTask(targetRecipe?.task_id || '')
    setMethod(targetRecipe?.method || '')
    setStep(targetRecipe ? 2 : 1)
    setEntryNotice(
      targetRecipe
        ? `已定位 ${navigation.task_name} 的配方 ${id}。请核对预算与源示范；尚未预检或创建作业。`
        : `无法定位指定配方 ${id}，或其任务归属已变化。已清空选择，请刷新目录或手动选择；未替换为其他配方。`,
    )
  }, [navigation, recipes, checking, setRecipeId, setBenchmark, setTask, setMethod])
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
  }, [benchmark, task, method, recipeId, source, target, candidates, seconds, steps, seed, capacity, split, purpose])
  useEffect(() => {
    if (requiresSource && selectedSource && ['TRAIN', 'DEV'].includes(selectedSource.split))
      setSplit(selectedSource.split)
  }, [requiresSource, selectedSource, setSplit])
  useEffect(() => {
    const count = sourceCount
    if (method === 'SOURCE_REPLAY' && count) {
      setCandidates((value) => Math.min(value, count))
      setTarget((value) => Math.min(value, count))
    }
  }, [method, recipeId, sourceCount, setCandidates, setTarget])
  const budgetFields = [
    {
      key: 'target',
      label: '目标合格轨迹',
      value: target,
      set: setTarget,
      min: 1,
      max: Math.min(1000, candidateLimit),
    },
    {
      key: 'candidates',
      label: '最多尝试候选',
      value: candidates,
      set: setCandidates,
      min: Number.isInteger(target) ? Math.max(1, target) : 1,
      max: candidateLimit,
    },
    { key: 'seconds', label: '时间预算（秒）', value: seconds, set: setSeconds, min: 10, max: 86400 },
    { key: 'steps', label: '每条轨迹最多控制步', value: steps, set: setSteps, min: 1, max: 200000, advanced: true },
    { key: 'seed', label: '随机种子', value: seed, set: setSeed, min: 0, max: 2147483647, advanced: true },
    {
      key: 'capacity',
      label: '数据容量预算（MiB）',
      value: capacity,
      set: setCapacity,
      min: 1,
      max: 8192,
      advanced: true,
      fractional: true,
    },
  ].map((field) => {
    let error = ''
    if (!Number.isFinite(field.value) || (!field.fractional && !Number.isInteger(field.value)))
      error = '请输入有效' + (field.fractional ? '数值。' : '整数。')
    else if (field.value < field.min) error = `${field.label}至少为 ${field.min}。`
    else if (field.value > field.max) error = `${field.label}最多为 ${field.max}。`
    return { ...field, error }
  })
  const valid =
    recipe &&
    (eligible || declaredOnly) &&
    budgetFields.every((field) => !field.error) &&
    (!requiresSource || !!selectedSource)
  const budgetInput = (field: (typeof budgetFields)[number]) => {
    const fieldId = 'generation-budget-' + field.key
    const errorId = fieldId + '-error'
    return (
      <label key={field.key}>
        <span id={fieldId + '-label'}>{field.label}</span>
        <input
          type="number"
          min={field.min}
          max={field.max}
          step={field.fractional ? 'any' : 1}
          value={Number.isFinite(field.value) ? field.value : ''}
          disabled={busy}
          aria-labelledby={fieldId + '-label'}
          aria-invalid={!!field.error}
          aria-describedby={field.error ? errorId : undefined}
          onChange={(event) => field.set(event.target.value === '' ? NaN : Number(event.target.value))}
        />
        {field.error && (
          <small id={errorId} className="generation-field-error">
            {field.error}
          </small>
        )}
      </label>
    )
  }
  const check = async () => {
    if (!valid || pending.current) return
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    setPlan(null)
    try {
      const value = await api<Plan | GenerationPlanCheck>('/generation-plans', {
        method: 'POST',
        headers: { Prefer: 'respond-async' },
        persistSubmission: true,
        body: JSON.stringify(form),
        signal: controller.signal,
      })
      if (!controller.signal.aborted && isGenerationPlanCheck(value)) {
        const checkpoint = { id: value.id, benchmark, task, method, request: form }
        try {
          sessionStorage.setItem(storageKey, JSON.stringify(checkpoint))
        } catch {
          /* Keep this tab's receipt. */
        }
        setSaved(checkpoint)
        setProgress(value)
      } else if (!controller.signal.aborted && !isGenerationPlanCheck(value)) {
        setPlan(value)
      }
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
      setSaved(null)
      setProgress(null)
      try {
        sessionStorage.removeItem(storageKey)
      } catch {
        /* The job is already durable. */
      }
      setPlan(null)
      showNotice(validation ? '原生验收作业已提交' : '生成作业已提交')
    } catch (err) {
      if (!controller.signal.aborted) {
        const status = (err as { status?: number } | null)?.status
        const reason =
          status === 409
            ? '计划或幂等请求冲突'
            : status === 429
              ? '排队额度已满'
              : status === 503
                ? '服务暂不可用'
                : null
        showNotice(
          reason
            ? `${reason}（HTTP ${status}）。${failure(err)}`
            : `提交结果待核对：${failure(err)}。可用同一冻结计划重试，或前往任务列表查看。`,
          true,
        )
      }
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (pending.current === controller) pending.current = null
    }
  }
  const taskReady = tasks.includes(task)
  const reachable = !taskReady ? 1 : !valid ? 2 : plan?.status === 'READY' ? 4 : 3
  const current = Math.min(step, reachable)
  const methodName = generationMethods.find((item) => item.id === method)?.name || method
  const recipeNote = recipe && (
    <div className={`generation-recipe-note ${eligible ? (quantityShortfall ? 'partial' : '') : 'unavailable'}`}>
      <strong>
        {declaredOnly
          ? '配方已登记，当前资格待实时预检'
          : validation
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
        {declaredOnly
          ? recipe.description
          : validation
            ? eligible
              ? recipe.description
              : recipe.dependency_reason || '请刷新配方完成依赖检查'
            : recipe.available
              ? recipe.description
              : recipe.reason}
      </p>
      <small>
        {Array.isArray(recipe.robot_id) ? recipe.robot_id.join(' + ') : recipe.robot_id} / {recipe.control_mode} /{' '}
        {recipe.sampling_preset}
      </small>
    </div>
  )
  const summary = recipe && (
    <dl className="generation-summary">
      <div>
        <dt>任务</dt>
        <dd>
          {benchmark} / {task}
        </dd>
      </div>
      <div>
        <dt>执行用途</dt>
        <dd>{validation ? '原生验收' : '数据生成'}</dd>
      </div>
      <div>
        <dt>生成方式</dt>
        <dd>
          {methodName} / {shown(recipe.name)} / {recipe.backend_id}
        </dd>
      </div>
      {requiresSource && (
        <div>
          <dt>源示范</dt>
          <dd className="mono">{source}</dd>
        </div>
      )}
      <div>
        <dt>产量与预算</dt>
        <dd>
          目标 {target} 条，最多 {candidates} 个候选，{seconds} 秒
        </dd>
      </div>
      <div>
        <dt>数据划分</dt>
        <dd>{split}</dd>
      </div>
      <div>
        <dt>高级设置</dt>
        <dd>
          每条 {steps} 步，{capacity} MiB / seed {seed}
        </dd>
      </div>
    </dl>
  )
  return (
    <>
      <section id="generation-recipe-entry" className="section-panel generation-entry-target generation-wizard">
        <div className="section-heading">
          <h2>
            <FlaskConical size={16} />
            配方生成
          </h2>
          <button className="text-button" disabled={refreshing} onClick={refreshRecipes}>
            <RefreshCw size={14} className={refreshing ? 'spin' : ''} />
            刷新配方
          </button>
        </div>
        <ol className="wizard-steps" aria-label="创建步骤">
          {wizardSteps.map((label, index) => {
            const number = index + 1
            const state = number < current ? 'done' : number === current ? 'current' : ''
            return (
              <li key={label} className={state}>
                <button
                  type="button"
                  disabled={busy || number > reachable}
                  aria-current={number === current ? 'step' : undefined}
                  onClick={() => setStep(number)}
                >
                  <span className="wizard-step-index">{state === 'done' ? <Check size={14} /> : number}</span>
                  <span className="wizard-step-label">{label}</span>
                </button>
              </li>
            )
          })}
        </ol>
        <div className="generation-body">
          {entryNotice && (
            <p className="generation-entry-notice" role="status">
              {entryNotice}
            </p>
          )}
          <p className="generation-catalog-status" role="status">
            {checking
              ? checkedAt
                ? '正在后台更新配方，当前展示上次检查结果。'
                : '正在检查本机配方，作业和数据集可先查看。'
              : checkedAt
                ? `${historical ? '历史展示快照，上次检查' : '配方检查时间'}：${date(checkedAt)}。`
                : partialEvidence
                  ? '部分配方验收证据暂不可读。'
                  : '配方尚未完成检查。'}
            {checkedAt && checking && ` 上次检查：${date(checkedAt)}。`}
            {!checking && refreshReceipt?.completed_at && ` 最近一次刷新于 ${date(refreshReceipt.completed_at)} 结束。`}
            {(checking || historical) && !recipe?.prepared_version && ' 冻结计划和执行前会再次核验。'}
          </p>
          {catalogError && (
            <ResourceError
              text={partialEvidence ? catalogError : `配方检查失败：${catalogError}`}
              onRetry={refreshRecipes}
            />
          )}
          {current === 1 && (
            <>
              <div className="generation-form-grid generation-task-picker">
                <label>
                  任务目录
                  <select
                    value={benchmark}
                    disabled={busy}
                    onChange={(event) => {
                      setBenchmark(event.target.value)
                      setTask('')
                      setRecipeId('')
                      setEntryNotice('')
                    }}
                  >
                    {navigation && <option value="">选择任务目录</option>}
                    {navigation && !benchmarkIds.includes(navigation.benchmark_id) && (
                      <option value={navigation.benchmark_id}>{navigation.benchmark_id}</option>
                    )}
                    {benchmarkIds.map((name) => (
                      <option key={name} value={name}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  目标任务
                  <select
                    value={task}
                    disabled={busy || !tasks.length}
                    onChange={(event) => {
                      setTask(event.target.value)
                      setRecipeId('')
                      setEntryNotice('')
                    }}
                  >
                    <option value="">
                      {tasks.length
                        ? '选择此目录的任务'
                        : checking
                          ? '正在检查配方…'
                          : catalogError
                            ? '配方检查暂不可用'
                            : '该目录尚无可生成任务'}
                    </option>
                    {tasks.map((id) => (
                      <option key={id} value={id}>
                        {id}
                        {!declaredOnly && `（${qualificationSummary(recipesByTask.get(id)!)}）`}
                      </option>
                    ))}
                  </select>
                </label>
              </div>
              {benchmarkRecipes.length > 0 && (
                <p className="generation-task-methods" role="status">
                  {taskReady ? task : benchmark} ·{' '}
                  {declaredOnly
                    ? '资格待实时预检'
                    : `${historical ? '上次检查' : '已确认'}：${qualificationSummary(taskReady ? taskRecipes : benchmarkRecipes)}`}
                </p>
              )}
              {taskReady && (
                <p className="generation-task-methods">
                  已接入：
                  {generationMethods
                    .map((item) => ({ ...item, count: taskRecipes.filter((row) => row.method === item.id).length }))
                    .filter((item) => item.count)
                    .map((item) => `${shown(item.name)} ${item.count} 项`)
                    .join(' / ')}
                </p>
              )}
              {taskReady &&
                !declaredOnly &&
                !taskRecipes.some((item) => item.available) &&
                taskRecipes.some((item) => item.dependencies_ready) && (
                  <button
                    type="button"
                    className="text-button generation-validation-entry"
                    disabled={busy}
                    onClick={() => {
                      setPurpose('NATIVE_VALIDATION')
                      setStep(2)
                    }}
                  >
                    配置原生验收 <ArrowRight size={14} />
                  </button>
                )}
              {!tasks.length && !checking && !catalogError && (
                <p className="generation-empty">该任务目录暂无自动生成配方。</p>
              )}
            </>
          )}
          {current === 2 && (
            <>
              <p className="generation-wizard-context">
                <strong>{task}</strong>
                <span>{benchmark}</span>
                <button type="button" className="text-button" disabled={busy} onClick={() => setStep(1)}>
                  更换任务
                </button>
              </p>
              <div className="generation-form-grid">
                <label>
                  执行用途
                  <select
                    value={purpose}
                    disabled={busy}
                    onChange={(event) => setPurpose(event.target.value as GenerationPurpose)}
                  >
                    <option value="DATASET">数据生成（使用已验收能力）</option>
                    <option value="NATIVE_VALIDATION">原生验收（验证当前运行身份）</option>
                  </select>
                </label>
              </div>
              {validation && (
                <p role="status">
                  验收使用真实原生执行与同样的轨迹质检。依赖就绪只允许提交验收，不代表能力已验证；作业完成后，在任务详情执行官方
                  LeRobot v3 写入、读回与验收登记。目标数量和实际成功数量分别保留。
                </p>
              )}
              <div className="generation-method-cards" role="group" aria-label="生成方式">
                {generationMethods.map((item) => {
                  const count = taskRecipes.filter((row) => row.method === item.id).length
                  return (
                    <button
                      type="button"
                      key={item.id}
                      aria-pressed={method === item.id}
                      disabled={busy || !count}
                      onClick={() => {
                        setMethod(item.id)
                        setRecipeId('')
                        setEntryNotice('')
                      }}
                    >
                      <strong>{shown(item.name)}</strong>
                      <span>{item.text}</span>
                      <small>{count ? `${count} 项配方` : '该任务未接入'}</small>
                    </button>
                  )
                })}
              </div>
              <div className="generation-form-grid">
                <label className="generation-wide">
                  后端配方
                  <select
                    value={recipeId}
                    disabled={busy || !choices.length}
                    onChange={(event) => {
                      setRecipeId(event.target.value)
                      setEntryNotice('')
                    }}
                  >
                    {choices.length > 0 && <option value="">明确选择此任务的配方</option>}
                    {!choices.length && (
                      <option value="">{method ? '该任务尚无此方法的配方' : '先选择生成方式'}</option>
                    )}
                    {choices.map((item) => (
                      <option key={item.id} value={item.id}>
                        {shown(item.name)} / {item.backend_id}
                        {item.prepared_version ? ` / ${item.prepared_version}` : ''}（
                        {recipeStatus(item, validation, declaredOnly)}）
                      </option>
                    ))}
                  </select>
                </label>
                {requiresSource && datasetResource.error && (
                  <ResourceError
                    text={`源数据集读取失败：${datasetResource.error}`}
                    onRetry={datasetResource.refresh}
                  />
                )}
                {requiresSource && <InvalidDatasetNotice ids={datasetResource.invalidIds} />}
                {requiresSource && (
                  <label className="generation-wide">
                    源示范数据集
                    <select value={source} disabled={busy} onChange={(event) => setSource(event.target.value)}>
                      <option value="">选择同任务的合格源示范…</option>
                      {sources.map((dataset) => (
                        <option key={dataset.id} value={dataset.id}>
                          {dataset.id} / {dataset.accepted_episodes} 条，{dataset.split}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {officialMimicGen && (
                  <p className="generation-wide">
                    使用配方固定的
                    {sourceCount === undefined ? '官方源示范（数量在预检时核对）' : ` ${sourceCount} 条官方源示范`}
                    ，通过官方 MimicGen 生成新场景轨迹。整个源池及其原示范始终保持同一 TRAIN/DEV 划分。
                  </p>
                )}
                {method === 'SOURCE_REPLAY' && (
                  <p className="generation-wide">
                    {requiresSource && !selectedSource
                      ? '请先选择源示范数据集，候选数量不能超过所选数据集的示范数。'
                      : sourceCount === undefined
                        ? '官方源示范数量在预检时核对。'
                        : `${requiresSource ? '所选数据集' : '官方源'}包含 ${sourceCount} 条示范。`}
                    种子决定源轨迹的选择起点；候选不重复，场景不扩增。同一源轨迹始终保持同一数据划分。
                  </p>
                )}
              </div>
              {recipeNote}
              <h3>产量与预算</h3>
              <div className="generation-form-grid">
                {budgetFields.filter((field) => !field.advanced).map(budgetInput)}
                <label>
                  数据划分
                  <select
                    value={split}
                    disabled={busy || requiresSource}
                    onChange={(event) => setSplit(event.target.value as 'TRAIN' | 'DEV')}
                  >
                    <option value="TRAIN">训练（TRAIN）</option>
                    <option value="DEV">开发验证（DEV）</option>
                  </select>
                  <small>{requiresSource ? '派生数据继承源示范的划分。' : '同源派生数据保持同一划分。'}</small>
                </label>
              </div>
              <details className="generation-advanced">
                <summary>
                  高级预算与随机种子，每条 {Number.isFinite(steps) ? steps : '—'} 步 /{' '}
                  {Number.isFinite(capacity) ? capacity : '—'} MiB / seed {Number.isFinite(seed) ? seed : '—'}
                  {budgetFields.some((field) => field.advanced && field.error) && '（请修正高级预算）'}
                </summary>
                <div className="generation-form-grid">
                  {budgetFields.filter((field) => field.advanced).map(budgetInput)}
                </div>
              </details>
            </>
          )}
          {current === 3 && (
            <>
              <p>核对下方配置后预检并冻结计划；冻结后执行版本固定，修改任何参数都需要重新预检。</p>
              {summary}
              {recipeNote}
              <div className="generation-actions">
                <button
                  className="button secondary"
                  disabled={
                    !valid || busy || (!!saved && !plan && !['failed', 'expired'].includes(progress?.status || ''))
                  }
                  onClick={() => void check()}
                >
                  {busy ? <LoaderCircle size={16} className="spin" /> : <CheckCircle2 size={16} />}检查并冻结计划
                </button>
                {plan && (
                  <span className={`generation-plan-status ${plan.status === 'READY' ? 'ready' : 'blocked'}`}>
                    {plan.status === 'READY' ? '计划就绪，执行版本已固定' : plan.reasons.join('；')}
                  </span>
                )}
              </div>
            </>
          )}
          {saved && (
            <div role="status">
              校验编号 <code>{saved.id}</code> ·{' '}
              {progress?.status === 'succeeded'
                ? '已完成'
                : progress?.status === 'running'
                  ? '正在核验目标镜像和输入'
                  : progress?.status === 'failed' || progress?.status === 'expired'
                    ? '校验已结束'
                    : '已排队'}
              {readError && (
                <p>
                  {readError}{' '}
                  <button type="button" className="text-button" onClick={() => setReadAgain((n) => n + 1)}>
                    重读原校验
                  </button>
                </p>
              )}
            </div>
          )}
          {current === 4 && plan && (
            <>
              <p>
                计划 <code>{plan.id}</code> 已冻结。
                {recipe?.prepared_version
                  ? `提交时将核对已准备的版本 ${recipe.prepared_version}。`
                  : '启动时会再次核验依赖。'}
                提交后可在生成任务中查看进度。
              </p>
              {summary}
            </>
          )}
          <div className="wizard-footer">
            {current > 1 && (
              <button className="button secondary" disabled={busy} onClick={() => setStep(current - 1)}>
                <ArrowLeft size={16} />
                上一步
              </button>
            )}
            {current < 4 ? (
              <button
                className="button primary"
                disabled={busy || current >= reachable}
                onClick={() => setStep(current + 1)}
              >
                下一步
                <ArrowRight size={16} />
              </button>
            ) : (
              plan && (
                <button
                  className="button primary"
                  disabled={plan.status !== 'READY' || busy}
                  onClick={() => void start()}
                >
                  {busy ? <LoaderCircle size={14} className="spin" /> : <Play size={14} />}
                  {validation ? '开始原生验收' : '开始生成'}
                </button>
              )
            )}
          </div>
        </div>
      </section>
      <div className="generation-task-index" hidden={current !== 1}>
        {taskIndex}
      </div>
    </>
  )
}
