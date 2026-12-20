import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { CheckCircle2, Database, Download, GitBranch, LoaderCircle, Plus, RefreshCw, X } from 'lucide-react'
import { api } from '../../shared/api'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import { DataReturnLink, dataReturnParams, useDataDraft } from './data-workspace-state'
import './data-workspace.css'
import PublishedDatasetLinker, { ManagedDatasetStatus } from './PublishedDatasetLinker'
import type { ManagedVersion } from './PublishedDatasetLinker'
import '../../shared/registry.css'
import { DatasetDetail } from './DatasetDetail'
import { DatasetRetention } from './DatasetOperations'
import DataImportPanel from './DataImportPanel'
import { assetRow, benchmarkName, datasetRows, sourceRows } from './data-asset-browser'
import type { DatasetRow, PublishedDataset } from './data-asset-browser'
import OfficialAcquisitionPanel from './OfficialAcquisitionPanel'
import InvalidDatasetNotice from './InvalidDatasetNotice'
import { RolloutStatus } from './RolloutStatus'
import type { RolloutVersion } from './RolloutStatus'
import type { GenerationNavigation } from '../generation/generation-navigation'
import { shown } from '../../shared/display'

type Purpose = 'PRETRAIN' | 'FINETUNE' | 'VALIDATION' | 'EVALUATION' | 'OTHER'
type Split = 'TRAIN' | 'DEV' | 'TEST' | ''
type DataFile = { path: string; sha256: string | null; size_bytes: number | null; format: string }
type OfficialSource = {
  id: string
  name: string
  benchmark_id: string
  task_ids: string[]
  robot_ids: string[]
  control_modes: string[]
  release_revision: string | null
  publisher: string
  source_url: string
  files: DataFile[]
}
type Descriptor = {
  schema_version: string
  scope: { kind: string; benchmark_id: string | null; task_ids: string[]; robot_ids: string[]; control_modes: string[] }
  publication: {
    kind: string
    publisher: string
    source_url: string | null
    release_revision: string | null
    official_source_id: string | null
    claimed_official: boolean
    evidence: unknown
  }
  process: { kind: string; method_id: string; parameters: Record<string, unknown>; parent_version_ids: string[] }
  usage: {
    declared_purposes: Purpose[]
    platform_purposes: Purpose[]
    declared_split: Split | null
    platform_split: Split | null
  }
  files: DataFile[]
  lineage: { family_ids: string[]; assurance: string; episode_sha256?: string[] }
}
type Version = ManagedVersion & {
  resolved_scope?: Descriptor['scope'] & { status: string; reason?: string | null; evidence?: unknown[] }
  resolved_parent_versions?: {
    relation: string
    dataset_id: string | null
    version_id: string | null
    asset_id: string | null
    status: string
    reason: string | null
  }[]
  last_official_check?: { integrity: string; readability: string; task_result: string; episodes?: number | null }
  rollout_binding?: RolloutVersion['rollout_binding']
  official_binding?: { file_name: string }
  id: string
  asset_id: string
  version: number
  created_at: string
  descriptor_sha256: string
  archived: boolean
  availability: string
  integrity: string
  readability: string
  task_result: string
  descriptor: Descriptor
  managed_dataset?: { dataset_id: string; manifest_sha256: string }
}
type DataAsset = {
  id: string
  name: string
  description: string
  created_at: string
  latest_version: Version
  versions?: Version[]
}
type Page = {
  items: DataAsset[]
  total: number
  page: number
  pages: number
  datasets: PublishedDataset[]
  benchmarks: string[]
  invalid_dataset_ids: string[]
}
type Props = {
  mode?: 'sources' | 'datasets'
  navigation?: GenerationNavigation | null
  showNotice: (message: string, error?: boolean) => void
  refreshToken?: number
  singleImportTrial?: boolean
  canRetryImport?: boolean
}
const purposeNames: Record<Purpose, string> = {
  PRETRAIN: '预训练',
  FINETUNE: '微调',
  VALIDATION: '验证',
  EVALUATION: '评测',
  OTHER: '其他',
}
const publicationNames: Record<string, string> = {
  OFFICIAL_RELEASE: '官方发布来源',
  CUSTOM_SOURCE: '自定义来源',
  PLATFORM_DERIVED: '平台派生数据',
}
const processNames: Record<string, string> = {
  ORIGINAL: '原始来源',
  REGISTRATION: '来源登记',
  DIRECT_IMPORT: '直接导入登记',
  GENERATION: '原生数据生成',
  CONVERSION: '格式转换',
  REPLAY: '动作重放',
  AUGMENTATION: '数据扩增',
  COMPOSITION: '组合数据',
}
const splitNames: Record<string, string> = { TRAIN: '训练集', DEV: '开发集', TEST: '测试集' }
const statusNames: Record<string, string> = {
  REGISTERED: '仅已登记',
  NOT_CHECKED: '未检查',
  AVAILABLE: '文件可用',
  MISSING: '文件缺失',
  CORRUPT: '文件损坏',
  UNKNOWN: '待核验',
  PASSED: '已通过',
  FAILED: '未通过',
  NATIVE_SUCCESS_VERIFIED: '原生成功已验证',
  MISSING_OR_CHANGED: '原文件缺失或变化',
  NOT_SUPPORTED: '尚未适配',
}
const message = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const values = (value: string) => [
  ...new Set(
    value
      .split(/[,，\n]/)
      .map((item) => item.trim())
      .filter(Boolean),
  ),
]
const purposesLabel = (items: Purpose[]) => items.map((item) => purposeNames[item] || item).join('、') || '未指定'
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
type CompositionSelection = { version_id: string; episode_ids?: string[] }
type SelectedBatch = {
  key: number
  name: string
  version: number
  datasetId: string
  count: number
  selection: CompositionSelection
}
type CompositionEpisode = { id?: string; episode_id?: string; candidate_id?: string; T?: number; steps?: number }
type CompositionDataset = {
  id: string
  task_id: string
  split: string
  profile?: unknown
  native_success_verified?: boolean
  episodes: CompositionEpisode[]
}
type CompositionPreview = {
  preview_sha256: string
  compatible: boolean
  selected_episodes: number
  unique_episodes: number
  duplicate_episodes: number
  independent_sources: number
  total_uncompressed_bytes: number
  compatibility: { task_id: string; profile: unknown; split: string }
  parents: { version_id: string; dataset_id: string; descriptor_sha256: string; manifest_sha256: string }[]
  episodes: {
    fingerprint: string
    sources: { version_id: string; dataset_id: string; candidate_id: string; episode_sha256: string }[]
  }[]
}
type CompositionOperation = {
  id: string
  status: 'QUEUED' | 'RUNNING' | 'PUBLISHING' | 'READY' | 'FAILED'
  dataset_id?: string
  asset_id?: string
  version_id?: string
  error?: string
  preview?: CompositionPreview
}
const managedDataset = (version: Version) => version.managed_binding || version.managed_dataset
const episodeIdentity = (episode: CompositionEpisode) => episode.id || episode.episode_id || episode.candidate_id || ''
const compositionActive = (operation: CompositionOperation | null) =>
  operation?.status === 'QUEUED' || operation?.status === 'RUNNING' || operation?.status === 'PUBLISHING'
const compositionNeedsRecovery = (operation: CompositionOperation | null) =>
  operation?.status === 'PUBLISHING' && !!operation.error
const compositionStatus = {
  QUEUED: '等待组合发布',
  RUNNING: '正在复制、核验并发布',
  PUBLISHING: '正在关联组合资产版本',
  READY: '组合数据集已发布',
  FAILED: '组合发布失败',
}

function DatasetComposition({
  busy,
  revision,
  showNotice,
  onPublished,
}: {
  busy: boolean
  revision: number
  showNotice: Props['showNotice']
  onPublished: (operation: CompositionOperation) => void
}) {
  const [items, setItems] = useState<DataAsset[]>([])
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState('')
  const [listRevision, setListRevision] = useState(0)
  const [listPage, setListPage] = useState(1),
    [listPages, setListPages] = useState(1),
    [listQuery, setListQuery] = useState('')
  const [versionId, setVersionId] = useDataDraft('composition:versionId', '')
  const [dataset, setDataset] = useState<CompositionDataset | null>(null)
  const [datasetLoading, setDatasetLoading] = useState(false)
  const [datasetError, setDatasetError] = useState('')
  const [scope, setScope] = useDataDraft<'all' | 'episodes'>('composition:scope', 'all')
  const [episodeIds, setEpisodeIds] = useDataDraft<string[]>('composition:episodeIds', [])
  const [name, setName] = useDataDraft('composition:name', '组合数据集')
  const [selected, setSelected] = useDataDraft<SelectedBatch[]>('composition:selected', [])
  const [preview, setPreview] = useState<CompositionPreview | null>(null)
  const [operation, setOperation] = useDataDraft<CompositionOperation | null>('composition:operation', null)
  const [requesting, setRequesting] = useState(false)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const sequence = useRef(0)
  const keys = useRef(new Map<string, string>())
  const announced = useRef('')
  const callbacks = useRef({ onPublished, showNotice })
  callbacks.current = { onPublished, showNotice }
  const locked = busy || requesting || compositionActive(operation)
  const asset = items.find((item) => item.latest_version.id === versionId)
  const datasetId = asset ? managedDataset(asset.latest_version)?.dataset_id || '' : ''

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setListError('')
    setItems([])
    const read = async () => {
      const result = await api<Page>(
        `/data-assets/browse?mode=datasets&kind=managed&usable=true&page_size=20&page=${listPage}&query=${encodeURIComponent(listQuery)}`,
        { signal: controller.signal },
      )
      if (controller.signal.aborted) return
      const managed = result.items
      setItems(managed)
      setListPages(Math.max(1, result.pages))
      setVersionId((current) => (managed.some((item) => item.latest_version.id === current) ? current : ''))
    }
    void read()
      .catch((err) => {
        if (!controller.signal.aborted) setListError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [revision, listRevision, listPage, listQuery, setVersionId])

  useEffect(() => {
    setDataset(null)
    setDatasetError('')
    if (!datasetId) {
      setDatasetLoading(false)
      return
    }
    const controller = new AbortController()
    setDatasetLoading(true)
    void api<CompositionDataset>(`/datasets/${encodeURIComponent(datasetId)}`, { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) setDataset(result)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setDatasetError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setDatasetLoading(false)
      })
    return () => controller.abort()
  }, [datasetId, versionId])

  const operationId = operation?.id
  const pollComposition = compositionActive(operation) && !compositionNeedsRecovery(operation)
  useEffect(() => {
    if (!operationId || !pollComposition) return
    const controller = new AbortController()
    let timer = 0
    const poll = async () => {
      let keepPolling = true
      try {
        const result = await api<CompositionOperation>(`/data-asset-compositions/${encodeURIComponent(operationId)}`, {
          signal: controller.signal,
        })
        if (controller.signal.aborted) return
        setOperation(result)
        setPollError('')
        keepPolling = compositionActive(result) && !compositionNeedsRecovery(result)
      } catch (err) {
        if (!controller.signal.aborted) setPollError(message(err))
      }
      if (!controller.signal.aborted && keepPolling) timer = window.setTimeout(() => void poll(), 2000)
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [operationId, pollComposition, setOperation])

  useEffect(() => {
    if (operation?.status === 'FAILED') keys.current.clear()
    if (!operation || operation.status !== 'READY' || announced.current === operation.id) return
    announced.current = operation.id
    callbacks.current.onPublished(operation)
    callbacks.current.showNotice('组合数据集已发布，重复轨迹已去重并保留父版本血缘')
  }, [operation])

  const invalidate = () => {
    setPreview(null)
    setError('')
    setOperation(null)
    setPollError('')
  }
  const add = () => {
    if (!asset || !dataset || dataset.id !== datasetId || (scope === 'episodes' && !episodeIds.length)) return
    invalidate()
    setSelected((previous) => [
      ...previous,
      {
        key: ++sequence.current,
        name: asset.name,
        version: asset.latest_version.version,
        datasetId: dataset.id,
        count: scope === 'all' ? dataset.episodes.length : episodeIds.length,
        selection: { version_id: versionId, ...(scope === 'episodes' ? { episode_ids: [...episodeIds] } : {}) },
      },
    ])
  }
  const inspect = async (event: FormEvent) => {
    event.preventDefault()
    invalidate()
    setRequesting(true)
    try {
      setPreview(
        await api<CompositionPreview>('/data-asset-compositions/preview', {
          method: 'POST',
          body: JSON.stringify({ name: name.trim(), selections: selected.map((item) => item.selection) }),
        }),
      )
    } catch (err) {
      setError(message(err))
    } finally {
      setRequesting(false)
    }
  }
  const publish = async () => {
    if (!preview?.compatible) return
    setRequesting(true)
    setError('')
    setPollError('')
    const body = JSON.stringify({
      name: name.trim(),
      selections: selected.map((item) => item.selection),
      preview_sha256: preview.preview_sha256,
    })
    let key = keys.current.get(body)
    if (!key) {
      key = crypto.randomUUID()
      keys.current.set(body, key)
    }
    try {
      setOperation(
        await api<CompositionOperation>('/data-asset-compositions', {
          method: 'POST',
          headers: { 'Idempotency-Key': key },
          body,
        }),
      )
    } catch (err) {
      setError(message(err))
    } finally {
      setRequesting(false)
    }
  }
  const recover = async () => {
    if (!operation || !compositionNeedsRecovery(operation)) return
    setRequesting(true)
    setError('')
    setPollError('')
    try {
      setOperation(
        await api<CompositionOperation>(`/data-asset-compositions/${encodeURIComponent(operation.id)}/retry`, {
          method: 'POST',
          body: '{}',
        }),
      )
    } catch (err) {
      setError(message(err))
    } finally {
      setRequesting(false)
    }
  }

  return (
    <section className="registry-panel" aria-label="组合托管数据集">
      <div className="registry-panel-header">
        <h3>组合托管数据集</h3>
        <span className="registry-chip">选择 → 核验 → 发布</span>
      </div>
      <div className="registry-panel-body">
        <p>
          从已关联的托管批次中选择整批或部分轨迹，发布为可回放、可导出的独立数据集。仅接收已验证原生成功、任务、profile、字段结构及数据划分一致的轨迹。
        </p>
        <form className="registry-composition-form" onSubmit={(event) => void inspect(event)}>
          <label>
            组合名称
            <input
              required
              maxLength={200}
              value={name}
              disabled={locked}
              onChange={(event) => {
                setName(event.target.value)
                invalidate()
              }}
            />
          </label>
          <div className="registry-composition-picker">
            <div className="registry-actions">
              <label>
                托管批次
                <select
                  aria-label="组合托管批次"
                  value={versionId}
                  disabled={locked || loading || Boolean(listError)}
                  onChange={(event) => {
                    setVersionId(event.target.value)
                    setEpisodeIds([])
                    setScope('all')
                  }}
                >
                  <option value="">选择一个已关联的托管批次</option>
                  {items.map((item) => {
                    const available = item.latest_version.availability
                    return (
                      <option
                        key={item.latest_version.id}
                        value={item.latest_version.id}
                        disabled={item.latest_version.archived}
                      >
                        {shown(item.name)} / v{item.latest_version.version} /{' '}
                        {item.latest_version.descriptor.scope.task_ids.join('、') || '任务未声明'}
                        {available !== 'AVAILABLE' ? ` / ${statusNames[available] || available}` : ''}
                      </option>
                    )
                  })}
                </select>
              </label>
              <button
                type="button"
                className="button secondary"
                disabled={locked || loading}
                onClick={() => setListRevision((value) => value + 1)}
              >
                <RefreshCw size={14} />
                刷新批次
              </button>
            </div>
            <div className="registry-toolbar">
              <label>
                搜索可组合数据
                <input
                  value={listQuery}
                  disabled={locked}
                  onChange={(event) => {
                    setListQuery(event.target.value)
                    setListPage(1)
                  }}
                />
              </label>
              <button
                type="button"
                className="button secondary"
                disabled={locked || loading || listPage <= 1}
                onClick={() => setListPage((value) => value - 1)}
              >
                上一页
              </button>
              <span>
                {listPage} / {listPages}
              </span>
              <button
                type="button"
                className="button secondary"
                disabled={locked || loading || listPage >= listPages}
                onClick={() => setListPage((value) => value + 1)}
              >
                下一页
              </button>
            </div>
            {listError && (
              <p className="registry-error" role="alert">
                托管批次读取失败：{listError}
              </p>
            )}
            {loading ? (
              <p role="status">正在读取托管批次…</p>
            ) : (
              !items.length &&
              !listError && (
                <p className="registry-section-note">
                  暂无已关联的托管批次。先在下方关联已发布数据集，再刷新批次列表。
                </p>
              )
            )}
            {datasetError && (
              <p className="registry-error" role="alert">
                批次清单读取失败：{datasetError}
              </p>
            )}
            {datasetLoading && <p role="status">正在读取批次轨迹…</p>}
            {dataset && dataset.id === datasetId && (
              <>
                <div className="registry-chips">
                  <span className="registry-chip">{dataset.episodes.length} 条轨迹</span>
                  <span className="registry-chip">{dataset.task_id}</span>
                  <span className="registry-chip">{splitNames[dataset.split] || dataset.split}</span>
                  <span className={`registry-chip ${dataset.native_success_verified ? 'verified' : 'pending'}`}>
                    {dataset.native_success_verified ? '清单记录原生成功' : '原生成功需服务端核验'}
                  </span>
                </div>
                <div className="registry-tabs" aria-label="轨迹选择范围">
                  <button
                    type="button"
                    disabled={locked}
                    aria-pressed={scope === 'all'}
                    onClick={() => setScope('all')}
                  >
                    选择整批
                  </button>
                  <button
                    type="button"
                    disabled={locked}
                    aria-pressed={scope === 'episodes'}
                    onClick={() => setScope('episodes')}
                  >
                    指定轨迹
                  </button>
                </div>
                {scope === 'episodes' && (
                  <fieldset className="registry-composition-episodes">
                    <legend>
                      选择轨迹，已选 {episodeIds.length} / {dataset.episodes.length}
                    </legend>
                    <div className="registry-actions">
                      <button
                        type="button"
                        className="text-button"
                        disabled={locked}
                        onClick={() => setEpisodeIds(dataset.episodes.map(episodeIdentity).filter(Boolean))}
                      >
                        全选轨迹
                      </button>
                      <button type="button" className="text-button" disabled={locked} onClick={() => setEpisodeIds([])}>
                        清空轨迹选择
                      </button>
                    </div>
                    <div className="registry-checks">
                      {dataset.episodes.map((episode, index) => {
                        const id = episodeIdentity(episode)
                        return (
                          <label key={id || index}>
                            <input
                              type="checkbox"
                              disabled={locked || !id}
                              checked={episodeIds.includes(id)}
                              onChange={(event) =>
                                setEpisodeIds((previous) =>
                                  event.target.checked ? [...previous, id] : previous.filter((value) => value !== id),
                                )
                              }
                            />
                            <span>
                              轨迹 {index + 1} / <code>{id || '缺少轨迹 ID'}</code>
                              {episode.T || episode.steps ? ` / ${episode.T || episode.steps} 步` : ''}
                            </span>
                          </label>
                        )
                      })}
                    </div>
                  </fieldset>
                )}
                <div className="registry-actions">
                  <button
                    type="button"
                    className="button secondary"
                    disabled={locked || !dataset.episodes.length || (scope === 'episodes' && !episodeIds.length)}
                    onClick={add}
                  >
                    <Plus size={14} />
                    加入组合，{scope === 'all' ? dataset.episodes.length : episodeIds.length} 条
                  </button>
                  <small>允许重复加入；相同内容的轨迹发布时只保留一份。</small>
                </div>
              </>
            )}
          </div>
          {selected.length > 0 && (
            <div className="registry-table-wrap">
              <table className="registry-table">
                <caption>待组合选择（{selected.length} 项）</caption>
                <thead>
                  <tr>
                    <th>托管批次</th>
                    <th>选择范围</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {selected.map((item) => (
                    <tr key={item.key}>
                      <td>
                        {shown(item.name)} / v{item.version}
                        <br />
                        <small>{item.datasetId}</small>
                      </td>
                      <td>
                        {item.selection.episode_ids ? (
                          <details>
                            <summary>指定 {item.count} 条轨迹</summary>
                            <pre>{item.selection.episode_ids.join('\n')}</pre>
                          </details>
                        ) : (
                          `整批，${item.count} 条轨迹`
                        )}
                      </td>
                      <td>
                        <button
                          type="button"
                          className="text-button"
                          disabled={locked}
                          aria-label={`移除 ${shown(item.name)} 的第 ${selected.indexOf(item) + 1} 项选择`}
                          onClick={() => {
                            setSelected((previous) => previous.filter((value) => value.key !== item.key))
                            invalidate()
                          }}
                        >
                          移除
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="registry-actions">
            <button type="submit" className="button secondary" disabled={locked || !name.trim() || !selected.length}>
              {requesting ? <LoaderCircle size={16} className="spin" /> : <CheckCircle2 size={16} />}检查兼容性与去重
            </button>
            <span className="registry-section-note">
              {selected.length ? '修改名称或组合内容后需重新检查。' : '加入至少一个批次或一条轨迹后可预览。'}
            </span>
          </div>
        </form>
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        {preview && (
          <div className="registry-composition-preview">
            <strong>
              <CheckCircle2 size={16} />
              {preview.compatible ? '兼容检查通过，原生成功已核验' : '兼容检查未通过'}
            </strong>
            <dl className="registry-composition-counts">
              <div>
                <dt>选择轨迹</dt>
                <dd>{preview.selected_episodes}</dd>
              </div>
              <div>
                <dt>去重后轨迹</dt>
                <dd>{preview.unique_episodes}</dd>
              </div>
              <div>
                <dt>重复轨迹</dt>
                <dd>{preview.duplicate_episodes}</dd>
              </div>
              <div>
                <dt>独立来源</dt>
                <dd>{preview.independent_sources}</dd>
              </div>
            </dl>
            <p className="registry-section-note">
              重复选择不会增加独立来源。发布将保留每条轨迹的父版本与内容摘要；预计未压缩数据量{' '}
              {(preview.total_uncompressed_bytes / 1024 ** 2).toFixed(1)} MiB。
            </p>
            <dl className="registry-metadata">
              <dt>任务</dt>
              <dd>{preview.compatibility.task_id}</dd>
              <dt>数据划分</dt>
              <dd>{splitNames[preview.compatibility.split] || preview.compatibility.split}</dd>
            </dl>
            <details>
              <summary>核对 profile、结构兼容性与冻结父版本</summary>
              <pre>
                {pretty({
                  compatibility: preview.compatibility,
                  parents: preview.parents,
                  preview_sha256: preview.preview_sha256,
                })}
              </pre>
            </details>
            {preview.duplicate_episodes > 0 && (
              <details>
                <summary>重复轨迹的来源</summary>
                <pre>{pretty(preview.episodes.filter((episode) => episode.sources.length > 1))}</pre>
              </details>
            )}
            <div>
              <button
                className="button primary"
                disabled={locked || !preview.compatible || !!operation}
                onClick={() => void publish()}
              >
                <GitBranch size={16} />
                发布组合数据集
              </button>
            </div>
          </div>
        )}
        {operation && (
          <div className={`registry-composition-result ${operation.status === 'FAILED' ? 'failed' : ''}`} role="status">
            <strong>
              {compositionActive(operation) && !compositionNeedsRecovery(operation) && (
                <LoaderCircle size={16} className="spin" />
              )}
              {compositionNeedsRecovery(operation)
                ? '组合文件已保存，资产关联需要恢复'
                : compositionStatus[operation.status]}
            </strong>
            <small>操作 ID：{operation.id}</small>
            {compositionActive(operation) && !compositionNeedsRecovery(operation) && (
              <p>发布完成后可查看真实轨迹及导出文件。</p>
            )}
            {compositionNeedsRecovery(operation) && (
              <>
                <p className="registry-error">{operation.error}</p>
                <div>
                  <button className="button secondary" disabled={busy || requesting} onClick={() => void recover()}>
                    {requesting ? <LoaderCircle size={16} className="spin" /> : <RefreshCw size={16} />}恢复发布
                  </button>
                </div>
              </>
            )}
            {pollError && (
              <p className="registry-error">状态读取暂时失败：{pollError}。正在自动重试，已提交的组合操作会继续。</p>
            )}
            {operation.status === 'FAILED' && (
              <p className="registry-error">{operation.error || '发布未完成，请重新检查兼容性后再试。'}</p>
            )}
            {operation.status === 'READY' && operation.dataset_id && (
              <>
                <p>
                  数据集：<code>{operation.dataset_id}</code>
                </p>
                <div className="registry-actions">
                  <a
                    className="button secondary"
                    href={`/api/datasets/${encodeURIComponent(operation.dataset_id)}/download`}
                  >
                    <Download size={14} />
                    下载组合 ZIP
                  </a>
                  <button
                    className="button secondary"
                    onClick={() =>
                      navigateWorkspace('data', 'datasets', {
                        dataset_id: operation.dataset_id,
                        return_view: 'sources',
                      })
                    }
                  >
                    查看回放与训练格式导出
                  </button>
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </section>
  )
}

function PurposeFields({
  label,
  selected,
  onChange,
  disabled,
}: {
  label: string
  selected: Purpose[]
  onChange: (value: Purpose[]) => void
  disabled: boolean
}) {
  return (
    <fieldset className="registry-wide">
      <legend>{label}</legend>
      <div className="registry-checks">
        {(Object.entries(purposeNames) as [Purpose, string][]).map(([value, name]) => (
          <label key={value}>
            <input
              type="checkbox"
              checked={selected.includes(value)}
              disabled={disabled}
              onChange={(event) =>
                onChange(event.target.checked ? [...selected, value] : selected.filter((item) => item !== value))
              }
            />
            {name}
          </label>
        ))}
      </div>
    </fieldset>
  )
}

function SplitField({
  label,
  value,
  onChange,
  disabled,
}: {
  label: string
  value: Split
  onChange: (value: Split) => void
  disabled: boolean
}) {
  return (
    <label>
      {label}
      <select value={value} onChange={(event) => onChange(event.target.value as Split)} disabled={disabled}>
        <option value="">未指定</option>
        {Object.entries(splitNames).map(([id, name]) => (
          <option value={id} key={id}>
            {name}
          </option>
        ))}
      </select>
    </label>
  )
}

function RegistrationForm({
  sources,
  busy,
  onSave,
  onClose,
  requestedSourceId,
}: {
  requestedSourceId?: string
  sources: OfficialSource[]
  busy: boolean
  onSave: (payload: unknown) => Promise<void>
  onClose: () => void
}) {
  const [mode, setMode] = useDataDraft<'official' | 'custom'>(
    'registration:mode' + (requestedSourceId || 'custom'),
    requestedSourceId || sources.length ? 'official' : 'custom',
  )
  const [sourceId, setSourceId] = useDataDraft(
    'registration:sourceId' + (requestedSourceId || 'custom'),
    requestedSourceId ? sources.find((item) => item.id === requestedSourceId)?.id || '' : sources[0]?.id || '',
  )
  const [name, setName] = useDataDraft(
    'registration:name' + (requestedSourceId || 'custom'),
    sources.find((item) => item.id === requestedSourceId)?.name || '',
  )
  const [description, setDescription] = useDataDraft('registration:description' + (requestedSourceId || 'custom'), '')
  const [publisher, setPublisher] = useDataDraft('registration:publisher' + (requestedSourceId || 'custom'), '')
  const [url, setUrl] = useDataDraft('registration:url' + (requestedSourceId || 'custom'), '')
  const [release, setRelease] = useDataDraft('registration:release' + (requestedSourceId || 'custom'), '')
  const [benchmark, setBenchmark] = useDataDraft('registration:benchmark' + (requestedSourceId || 'custom'), '')
  const [tasks, setTasks] = useDataDraft('registration:tasks' + (requestedSourceId || 'custom'), '')
  const [robots, setRobots] = useDataDraft('registration:robots' + (requestedSourceId || 'custom'), '')
  const [controls, setControls] = useDataDraft('registration:controls' + (requestedSourceId || 'custom'), '')
  const [claimedOfficial, setClaimedOfficial] = useDataDraft(
    'registration:claimedOfficial' + (requestedSourceId || 'custom'),
    false,
  )
  const [declaredPurposes, setDeclaredPurposes] = useDataDraft<Purpose[]>(
    'registration:declaredPurposes' + (requestedSourceId || 'custom'),
    [],
  )
  const [declaredSplit, setDeclaredSplit] = useDataDraft<Split>(
    'registration:declaredSplit' + (requestedSourceId || 'custom'),
    '',
  )
  const [purposes, setPurposes] = useDataDraft<Purpose[]>('registration:purposes' + (requestedSourceId || 'custom'), [])
  const [split, setSplit] = useDataDraft<Split>('registration:split' + (requestedSourceId || 'custom'), '')
  const [files, setFiles] = useDataDraft<DataFile[]>('registration:files' + (requestedSourceId || 'custom'), [])
  const [error, setError] = useState('')
  const source = sources.find((item) => item.id === sourceId)
  const updateFile = (index: number, change: Partial<DataFile>) =>
    setFiles((previous) =>
      previous.map((item, position) =>
        position === index
          ? { ...item, ...change, ...('sha256' in change ? { sha256: change.sha256?.toLowerCase() || null } : {}) }
          : item,
      ),
    )
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setError('')
    try {
      if (mode === 'official' && !source) throw new Error('请选择一个已登记的官方来源')
      await onSave({
        name: name.trim(),
        description: description.trim(),
        purposes,
        split: split || null,
        ...(mode === 'official'
          ? { official_source_id: sourceId }
          : {
              custom_source: {
                publisher: publisher.trim(),
                source_url: url.trim() || null,
                release_revision: release.trim() || null,
                claimed_official: claimedOfficial,
                benchmark_id: benchmark.trim() || null,
                task_ids: values(tasks),
                robot_ids: values(robots),
                control_modes: values(controls),
                declared_purposes: declaredPurposes,
                declared_split: declaredSplit || null,
                files,
              },
            }),
      })
    } catch (err) {
      setError(message(err))
    }
  }
  return (
    <section id="official-source-entry" className="registry-panel registry-form-card generation-entry-target">
      <div className="registry-panel-header">
        <h3>登记数据资产</h3>
        <button className="text-button" disabled={busy} onClick={onClose} aria-label="关闭数据登记表单">
          <X size={16} />
        </button>
      </div>
      <div className="registry-panel-body">
        {requestedSourceId && !sources.some((item) => item.id === requestedSourceId) && (
          <p className="registry-error" role="alert">
            指定官方来源 {requestedSourceId} 已不在目录中；未选择其他来源。请刷新目录或手动选择。
          </p>
        )}
        <p className="registry-section-note">
          登记来源、文件描述和用途。保存不会下载文件，也不会产生可读性或任务成功的检查结果。
        </p>
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        <form className="registry-form" onSubmit={(event) => void submit(event)}>
          <label>
            名称
            <input
              required
              maxLength={200}
              value={name}
              disabled={busy}
              onChange={(event) => setName(event.target.value)}
            />
          </label>
          <label>
            来源方式
            <select
              value={mode}
              disabled={busy}
              onChange={(event) => setMode(event.target.value as 'official' | 'custom')}
            >
              <option value="official" disabled={!sources.length}>
                选择官方发布来源
              </option>
              <option value="custom">登记自定义来源</option>
            </select>
          </label>
          <label className="registry-wide">
            说明
            <textarea value={description} disabled={busy} onChange={(event) => setDescription(event.target.value)} />
          </label>
          {mode === 'official' ? (
            <>
              <label className="registry-wide">
                官方来源
                <select
                  value={sourceId}
                  disabled={busy}
                  required
                  onChange={(event) => {
                    setSourceId(event.target.value)
                    if (!name) setName(sources.find((item) => item.id === event.target.value)?.name || '')
                  }}
                >
                  <option value="">请选择</option>
                  {sources.map((item) => (
                    <option key={item.id} value={item.id}>
                      {shown(item.name)} / {item.benchmark_id}
                    </option>
                  ))}
                </select>
              </label>
              {source && (
                <div className="registry-wide">
                  <dl className="registry-metadata">
                    <dt>发布者</dt>
                    <dd>{source.publisher}</dd>
                    <dt>发布版本</dt>
                    <dd>{source.release_revision || '未记录'}</dd>
                    <dt>来源地址</dt>
                    <dd>{source.source_url}</dd>
                    <dt>声明范围</dt>
                    <dd>
                      {source.task_ids.length} 个任务，{source.robot_ids.join('、') || '本体未声明'} /{' '}
                      {source.files.length} 项文件描述
                    </dd>
                  </dl>
                  <p className="registry-section-note">
                    官方来源身份与平台检查分开记录；选择官方来源不表示数据已在本地下载或验收。
                  </p>
                </div>
              )}
            </>
          ) : (
            <>
              <label>
                发布者
                <input value={publisher} disabled={busy} onChange={(event) => setPublisher(event.target.value)} />
              </label>
              <label>
                来源 URL
                <input
                  type="url"
                  value={url}
                  disabled={busy}
                  onChange={(event) => setUrl(event.target.value)}
                  placeholder="https://…"
                />
              </label>
              <label>
                发布版本 / revision
                <input value={release} disabled={busy} onChange={(event) => setRelease(event.target.value)} />
              </label>
              <label>
                Benchmark ID（可选）
                <input
                  value={benchmark}
                  disabled={busy}
                  onChange={(event) => setBenchmark(event.target.value)}
                  placeholder="例如 libero"
                />
              </label>
              <label>
                任务 ID（逗号分隔）
                <input value={tasks} disabled={busy} onChange={(event) => setTasks(event.target.value)} />
              </label>
              <label>
                机器人 ID（逗号分隔）
                <input value={robots} disabled={busy} onChange={(event) => setRobots(event.target.value)} />
              </label>
              <label>
                控制模式（逗号分隔）
                <input value={controls} disabled={busy} onChange={(event) => setControls(event.target.value)} />
              </label>
              <div className="registry-checks">
                <label>
                  <input
                    type="checkbox"
                    checked={claimedOfficial}
                    disabled={busy}
                    onChange={(event) => setClaimedOfficial(event.target.checked)}
                  />
                  来源声明为官方（尚未核实）
                </label>
                <small>该声明不会将自定义来源升级为官方发布记录。</small>
              </div>
              <PurposeFields
                label="来源声明的用途"
                selected={declaredPurposes}
                onChange={setDeclaredPurposes}
                disabled={busy}
              />
              <SplitField label="来源声明的划分" value={declaredSplit} onChange={setDeclaredSplit} disabled={busy} />
              <details className="registry-wide">
                <summary>文件清单（{files.length} 项，可选）</summary>
                <p>只记录文件描述。路径应为数据包内相对路径；未核实的摘要和大小可以留空。</p>
                {files.map((file, index) => (
                  <fieldset key={index} className="registry-form">
                    <legend>文件 {index + 1}</legend>
                    <label>
                      相对路径
                      <input
                        required
                        value={file.path}
                        disabled={busy}
                        onChange={(event) => updateFile(index, { path: event.target.value })}
                        placeholder="episodes/demo_001.hdf5"
                      />
                    </label>
                    <label>
                      格式
                      <input
                        value={file.format}
                        disabled={busy}
                        onChange={(event) => updateFile(index, { format: event.target.value })}
                        placeholder="hdf5"
                      />
                    </label>
                    <label>
                      SHA-256（可选）
                      <input
                        pattern="[a-fA-F0-9]{64}"
                        value={file.sha256 || ''}
                        disabled={busy}
                        onChange={(event) => updateFile(index, { sha256: event.target.value || null })}
                      />
                    </label>
                    <label>
                      字节数（可选）
                      <input
                        type="number"
                        min={0}
                        step={1}
                        value={file.size_bytes ?? ''}
                        disabled={busy}
                        onChange={(event) =>
                          updateFile(index, { size_bytes: event.target.value ? Number(event.target.value) : null })
                        }
                      />
                    </label>
                    <button
                      type="button"
                      className="text-button"
                      disabled={busy}
                      onClick={() => setFiles((current) => current.filter((_, position) => position !== index))}
                    >
                      移除此文件描述
                    </button>
                  </fieldset>
                ))}
                <button
                  type="button"
                  className="button secondary"
                  disabled={busy}
                  onClick={() =>
                    setFiles((current) => [...current, { path: '', sha256: null, size_bytes: null, format: 'unknown' }])
                  }
                >
                  <Plus size={14} />
                  添加文件描述
                </button>
              </details>
            </>
          )}
          <PurposeFields label="平台计划用途" selected={purposes} onChange={setPurposes} disabled={busy} />
          <SplitField label="平台计划划分" value={split} onChange={setSplit} disabled={busy} />
          <p className="registry-section-note">计划用途和划分不会覆盖来源声明；冲突或同源划分风险由服务端校验。</p>
          <div className="registry-actions registry-wide">
            <button type="submit" className="button primary" disabled={busy}>
              {busy ? <LoaderCircle size={16} className="spin" /> : <Plus size={16} />}保存登记
            </button>
            <button type="button" className="button secondary" disabled={busy} onClick={onClose}>
              取消
            </button>
          </div>
        </form>
      </div>
    </section>
  )
}

function DerivationForm({
  asset,
  parent,
  busy,
  onSave,
}: {
  asset: DataAsset
  parent: Version
  busy: boolean
  onSave: (body: unknown) => Promise<void>
}) {
  const [parents, setParents] = useDataDraft('derivation:parents' + parent.id, [parent.id])
  const [otherParents, setOtherParents] = useDataDraft('derivation:otherParents' + parent.id, '')
  const [kind, setKind] = useDataDraft('derivation:kind' + parent.id, 'CONVERSION')
  const [method, setMethod] = useDataDraft('derivation:method' + parent.id, '')
  const [parameters, setParameters] = useDataDraft('derivation:parameters' + parent.id, '{}')
  const [purposes, setPurposes] = useDataDraft<Purpose[]>(
    'derivation:purposes' + parent.id,
    parent.descriptor.usage.platform_purposes,
  )
  const [split, setSplit] = useDataDraft<Split>(
    'derivation:split' + parent.id,
    parent.descriptor.usage.platform_split || '',
  )
  const [error, setError] = useState('')
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setError('')
    try {
      let parsed: unknown
      try {
        parsed = JSON.parse(parameters)
      } catch {
        throw new Error('处理参数不是有效的 JSON')
      }
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('处理参数需要 JSON 对象 {}')
      const ids = [...new Set([...parents, ...values(otherParents)])]
      if (!ids.length) throw new Error('至少选择一个父版本')
      await onSave({
        parent_version_ids: ids,
        process_kind: kind,
        method_id: method.trim(),
        parameters: parsed,
        purposes,
        split: split || null,
      })
    } catch (err) {
      setError(message(err))
    }
  }
  return (
    <form className="registry-form" onSubmit={(event) => void submit(event)}>
      <p className="registry-wide registry-section-note">
        保存派生版本的处理说明和血缘。此操作不会执行转换、重放或扩增，派生数据仍需后续实际生产与检查。
      </p>
      {error && (
        <p className="registry-wide registry-error" role="alert">
          {error}
        </p>
      )}
      <fieldset className="registry-wide">
        <legend>父版本</legend>
        <div className="registry-checks">
          {(asset.versions || []).map((item) => (
            <label key={item.id}>
              <input
                type="checkbox"
                checked={parents.includes(item.id)}
                disabled={busy}
                onChange={(event) =>
                  setParents(event.target.checked ? [...parents, item.id] : parents.filter((id) => id !== item.id))
                }
              />
              v{item.version} / {item.id}
            </label>
          ))}
        </div>
      </fieldset>
      <label>
        处理类型
        <select value={kind} disabled={busy} onChange={(event) => setKind(event.target.value)}>
          {['CONVERSION', 'REPLAY', 'AUGMENTATION', 'COMPOSITION'].map((value) => (
            <option key={value} value={value}>
              {processNames[value]}
            </option>
          ))}
        </select>
      </label>
      <label>
        处理方法 ID
        <input
          value={method}
          disabled={busy}
          onChange={(event) => setMethod(event.target.value)}
          placeholder="例如 hdf5_to_parquet_v1"
        />
      </label>
      <label className="registry-wide">
        其他数据资产的父版本 ID（可选，逗号分隔）
        <input value={otherParents} disabled={busy} onChange={(event) => setOtherParents(event.target.value)} />
        <small>用于组合来源；填写版本 ID，服务端会检查版本存在和来源划分。</small>
      </label>
      <label className="registry-wide">
        处理参数（JSON 对象）
        <textarea value={parameters} disabled={busy} onChange={(event) => setParameters(event.target.value)} />
        <small>记录转换或筛选参数，不执行代码。</small>
      </label>
      <PurposeFields label="平台计划用途" selected={purposes} onChange={setPurposes} disabled={busy} />
      <SplitField label="平台计划划分" value={split} onChange={setSplit} disabled={busy} />
      <div className="registry-wide">
        <button type="submit" className="button primary" disabled={busy}>
          {busy ? <LoaderCircle size={16} className="spin" /> : <GitBranch size={16} />}登记派生版本
        </button>
      </div>
    </form>
  )
}

function DatasetCards({
  rows,
  busy,
  onOpen,
}: {
  rows: DatasetRow[]
  busy: boolean
  onOpen: (row: DatasetRow) => void
}) {
  return (
    <div className="registry-dataset-grid">
      {rows.map((row) => (
        <button key={row.key} className="registry-dataset-card" disabled={busy} onClick={() => onOpen(row)}>
          <div className="registry-item-title">
            <strong>{row.title}</strong>
            <small>{row.version ? `v${row.version}` : '待关联资产'}</small>
          </div>
          <div className="registry-chips">
            <span className="registry-chip">{benchmarkName(row.benchmark)}</span>
            <span className="registry-chip">
              {row.kind === 'rollout' ? '历史模型回合' : row.kind === 'managed' ? '托管轨迹' : '来源登记'}
            </span>
            {row.archived && <span className="registry-chip">已归档</span>}
          </div>
          <dl>
            <dt>任务</dt>
            <dd>{row.task}</dd>
            <dt>检查时间</dt>
            <dd>{row.checkedAt ? date(row.checkedAt) : '未记录'}</dd>
            <dt>方法</dt>
            <dd>{row.method}</dd>
            <dt>数量</dt>
            <dd>{row.count === null ? '轨迹数量未核实' : `${row.count} 条轨迹`}</dd>
            <dt>上次记录</dt>
            <dd>
              {statusNames[row.availability] ||
                ({ READY: '已发布', PARTIAL: '部分发布', METADATA_ONLY: '仅保留元数据' } as Record<string, string>)[
                  row.availability
                ] ||
                row.availability}
            </dd>
          </dl>
          <p className="registry-card-note">
            {row.publication ? publicationNames[row.publication] || row.publication : '来源见数据清单'} /{' '}
            {row.kind === 'source' ? '登记信息不等于已获取轨迹' : row.quality}
          </p>
          <small className="registry-card-id">{row.datasetId || row.versionId}</small>
        </button>
      ))}
    </div>
  )
}

export default function DataAssetCenter({
  showNotice,
  refreshToken = 0,
  navigation,
  mode = 'sources',
  singleImportTrial = false,
  canRetryImport = false,
}: Props) {
  const route = useWorkspaceRoute()
  const selectedId = route.params.get('asset_id') || '',
    versionId = route.params.get('version_id') || '',
    datasetId = route.params.get('dataset_id') || ''
  const isDatasets = mode === 'datasets',
    detail = !!(selectedId || versionId)
  const requestedSourceId =
    navigation?.entrypoint.kind === 'official_source' ? navigation.entrypoint.source_id : undefined
  const requestedAction = route.params.get('action') || (!isDatasets && requestedSourceId && !detail ? 'register' : '')
  const action = ['register', 'link', 'compose', 'derive', 'import', 'retention'].includes(requestedAction)
    ? requestedAction
    : ''
  const tab = ['overview', 'trajectories', 'versions', 'checks'].includes(route.params.get('tab') || '')
    ? route.params.get('tab')!
    : 'overview'
  const [sources, setSources] = useState<OfficialSource[]>([]),
    [sourceLoading, setSourceLoading] = useState(false),
    [sourceError, setSourceError] = useState('')
  const [total, setTotal] = useState(0),
    [invalidIds, setInvalidIds] = useState<string[]>([]),
    [benchmarks, setBenchmarks] = useState<string[]>([])
  const [rows, setRows] = useState<DatasetRow[]>([]),
    [loading, setLoading] = useState(false),
    [error, setError] = useState('')
  const query = route.params.get('q') || '',
    benchmark = route.params.get('benchmark') || '',
    kind = route.params.get('type') || ''
  const requestedPage = Number(route.params.get('list_page') || 1),
    page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1
  const filter = (values: Record<string, string | number>) =>
    navigateWorkspace('data', mode, {
      ...Object.fromEntries(route.params),
      ...Object.fromEntries(Object.entries(values).map(([key, value]) => [key, String(value)])),
    })
  const [revision, setRevision] = useState(0),
    [busy, setBusy] = useState(false)
  const [asset, setAsset] = useState<DataAsset | null>(null),
    [detailLoading, setDetailLoading] = useState(false),
    [detailError, setDetailError] = useState('')
  const [derivationConflict, setDerivationConflict] = useState(false)
  const keys = useRef(new Map<string, string>())
  const version = asset?.versions?.find((item) => item.id === versionId),
    descriptor = version?.descriptor
  const scope = version?.resolved_scope || descriptor?.scope
  const reload = () => setRevision((value) => value + 1)
  const browse = () => {
    const previous = route.params.get('return_to') || '',
      prefix = `#/data/${mode}?`
    const params = previous.startsWith(prefix) ? new URLSearchParams(previous.slice(prefix.length)) : null
    if (
      params &&
      !['asset_id', 'version_id', 'dataset_id'].some((key) => params.has(key)) &&
      !['register', 'import', 'link', 'compose', 'derive', 'retention'].includes(params.get('action') || '')
    )
      navigateWorkspace('data', mode, Object.fromEntries(params))
    else navigateWorkspace('data', mode, { action: 'browse' })
  }
  const selectAction = (value: string) =>
    navigateWorkspace('data', value === 'register' || value === 'import' ? 'sources' : mode, {
      ...dataReturnParams(route),
      action: value,
    })
  const openVersion = (assetId: string, id?: string, destination = mode) =>
    navigateWorkspace('data', destination, {
      ...dataReturnParams(route),
      asset_id: assetId,
      version_id: id,
      tab: id ? 'overview' : 'versions',
    })
  const selectTab = (value: string) =>
    navigateWorkspace('data', mode, { ...Object.fromEntries(route.params), tab: value, action: undefined })
  useEffect(() => {
    // Admission may update a parent check. Keep the error visible until the user leaves the form.
    if (action === 'derive' || !derivationConflict) return
    setDerivationConflict(false)
    setRevision((value) => value + 1)
  }, [action, derivationConflict])
  useEffect(() => {
    if (action !== 'register') return
    const controller = new AbortController()
    setSourceLoading(true)
    setSourceError('')
    void api<{ items: OfficialSource[] }>('/data-asset-sources', { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) setSources(value.items)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setSourceError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setSourceLoading(false)
      })
    return () => controller.abort()
  }, [revision, refreshToken, action])
  useEffect(() => {
    if (detail || action) return
    const controller = new AbortController()
    setLoading(true)
    setError('')
    setRows([])
    setInvalidIds([])
    const params = new URLSearchParams({
      mode,
      query,
      benchmark_id: benchmark,
      kind,
      dataset_id: datasetId,
      page: String(page),
      page_size: '20',
    })
    void api<Page>(`/data-assets/browse?${params}`, { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return
        setRows(isDatasets ? datasetRows(result.items, result.datasets) : sourceRows(result.items, result.datasets))
        setTotal(result.total)
        setInvalidIds(result.invalid_dataset_ids || [])
        setBenchmarks(result.benchmarks)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [detail, datasetId, action, mode, isDatasets, query, benchmark, kind, page, revision, refreshToken])
  useEffect(() => {
    setAsset(null)
    setDetailError('')
    setDetailLoading(false)
    if (!detail) return
    const controller = new AbortController()
    setDetailLoading(true)
    const load = async () => {
      const fixed = versionId
        ? await api<Version>(`/data-asset-versions/${encodeURIComponent(versionId)}`, { signal: controller.signal })
        : null
      if (fixed && selectedId && fixed.asset_id !== selectedId)
        throw new Error('指定版本不属于此资产，未替换为其他版本')
      const value = await api<DataAsset>(`/data-assets/${encodeURIComponent(fixed?.asset_id || selectedId)}`, {
        signal: controller.signal,
      })
      if (fixed && !value.versions?.some((item) => item.id === versionId))
        throw new Error('资产未列出指定固定版本，未选择最新版本')
      if (!controller.signal.aborted)
        setAsset(
          fixed ? { ...value, versions: value.versions?.map((item) => (item.id === fixed.id ? fixed : item)) } : value,
        )
    }
    void load()
      .catch((err) => {
        if (!controller.signal.aborted) setDetailError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setDetailLoading(false)
      })
    return () => controller.abort()
  }, [selectedId, versionId, detail, revision, refreshToken])
  const post = async <T,>(path: string, body: unknown) => {
    const serialized = pretty(body),
      signature = path + serialized
    let key = keys.current.get(signature)
    if (!key) {
      key = crypto.randomUUID()
      keys.current.set(signature, key)
    }
    const result = await api<T>(path, { method: 'POST', headers: { 'Idempotency-Key': key }, body: serialized })
    keys.current.delete(signature)
    return result
  }
  const save = async (body: unknown) => {
    setBusy(true)
    try {
      const created = await post<DataAsset>('/data-assets', body)
      openVersion(created.id, created.latest_version.id, 'sources')
      reload()
      showNotice('数据来源已登记，尚未下载或检查')
    } finally {
      setBusy(false)
    }
  }
  const derive = async (body: unknown) => {
    if (!asset) return
    setBusy(true)
    try {
      const created = await post<Version>(`/data-assets/${encodeURIComponent(asset.id)}/versions`, body)
      setDerivationConflict(false)
      openVersion(asset.id, created.id)
      reload()
      showNotice('已登记派生说明；尚未执行数据处理')
    } catch (error) {
      if (error instanceof Error && 'status' in error && error.status === 409) setDerivationConflict(true)
      throw error
    } finally {
      setBusy(false)
    }
  }
  const pages = Math.max(1, Math.ceil(total / 20)),
    currentPage = page
  const summary = asset && version ? assetRow(asset, version) : null
  const title = isDatasets ? '数据集' : '来源管理'
  const managedId = version ? managedDataset(version)?.dataset_id : undefined
  return (
    <div className="registry-center data-workspace">
      <DataReturnLink />
      <h2 className="sr-only">{title}</h2>
      {(detail || datasetId || action) && (
        <div className="registry-actions">
          <button className="text-button" disabled={busy} onClick={browse}>
            ← 返回{title}列表
          </button>
        </div>
      )}
      {action === 'retention' && (
        <section className="registry-panel" aria-label="数据保留策略">
          <div className="registry-panel-header">
            <h3>数据保留策略</h3>
          </div>
          <DatasetRetention
            onSelect={(id) => navigateWorkspace('data', 'datasets', { ...dataReturnParams(route), dataset_id: id })}
          />
        </section>
      )}
      {action === 'import' && (
        <DataImportPanel
          navigation={navigation}
          showNotice={showNotice}
          singleImportTrial={singleImportTrial}
          canRetryImport={canRetryImport}
        />
      )}
      {action === 'compose' && (
        <>
          <p className="registry-section-note">仅可组合原生成功已核验、任务与格式兼容的托管轨迹，不含历史模型回合。</p>
          <DatasetComposition
            busy={busy}
            revision={revision + refreshToken}
            showNotice={showNotice}
            onPublished={(operation) => {
              if (operation.asset_id) openVersion(operation.asset_id, operation.version_id, 'datasets')
              reload()
            }}
          />
        </>
      )}
      {action === 'link' && (
        <PublishedDatasetLinker
          busy={busy}
          onBusy={setBusy}
          revision={revision + refreshToken}
          showNotice={showNotice}
          onLinked={(assetId, id) => {
            openVersion(assetId, id, 'datasets')
            reload()
          }}
        />
      )}
      {action === 'register' && (
        <>
          {requestedSourceId && navigation && (
            <p className="generation-entry-notice">登记 {navigation.task_name} 的官方来源；保存后可配置获取。</p>
          )}
          {sourceError && (
            <p className="registry-error" role="alert">
              {sourceError}
            </p>
          )}
          {sourceLoading ? (
            <p role="status">正在读取来源目录…</p>
          ) : (
            <RegistrationForm
              key={requestedSourceId || 'custom'}
              requestedSourceId={requestedSourceId}
              sources={sources}
              busy={busy}
              onSave={save}
              onClose={browse}
            />
          )}
        </>
      )}
      {!detail && datasetId && !action && (
        <>
          {error && (
            <p className="registry-error" role="alert">
              {error}
            </p>
          )}
          <div className="registry-actions">
            {loading ? (
              <span role="status">正在查找关联版本…</span>
            ) : (
              rows
                .filter((row) => row.datasetId === datasetId)
                .map((row) => (
                  <a
                    className="button secondary"
                    key={row.key}
                    href={workspaceHref('data', 'datasets', {
                      ...dataReturnParams(route),
                      asset_id: row.assetId,
                      version_id: row.versionId,
                      tab: 'versions',
                    })}
                  >
                    查看来源与版本，v{row.version}
                  </a>
                ))
            )}
          </div>
          <DatasetDetail
            key={datasetId}
            id={datasetId}
            refreshToken={refreshToken + revision}
            onClose={browse}
            previewOnly={singleImportTrial}
            onDeleted={() => {
              reload()
              browse()
            }}
          />
        </>
      )}
      {!detail && !datasetId && !action && (
        <>
          <div className="registry-toolbar data-toolbar">
            <input
              aria-label="搜索任务、名称或 ID"
              value={query}
              onChange={(event) => filter({ q: event.target.value, list_page: 1 })}
              placeholder="搜索任务、名称或 ID"
            />
            <select
              aria-label="Benchmark"
              value={benchmark}
              onChange={(event) => filter({ benchmark: event.target.value, list_page: 1 })}
            >
              <option value="">全部 Benchmark</option>
              {[...new Set([...benchmarks, benchmark].filter(Boolean))].sort().map((id) => (
                <option key={id} value={id}>
                  {benchmarkName(id)}
                </option>
              ))}
            </select>
            <select
              aria-label={isDatasets ? '数据类型' : '来源类型'}
              value={kind}
              onChange={(event) => filter({ type: event.target.value, list_page: 1 })}
            >
              <option value="">全部类型</option>
              {Object.entries(
                isDatasets ? { managed: '生成 / 导入轨迹', rollout: '历史模型回合' } : publicationNames,
              ).map(([id, name]) => (
                <option key={id} value={id}>
                  {name}
                </option>
              ))}
            </select>
            <div className="registry-actions data-toolbar-actions">
              {singleImportTrial ? (
                !isDatasets && (
                  <button className="button secondary" onClick={() => selectAction('import')}>
                    导入数据
                  </button>
                )
              ) : isDatasets ? (
                <>
                  <button className="button secondary" onClick={() => selectAction('retention')}>
                    数据保留策略
                  </button>
                  <button className="button secondary" onClick={() => selectAction('compose')}>
                    组合数据集
                  </button>
                  <button className="button secondary" onClick={() => selectAction('link')}>
                    关联已发布数据
                  </button>
                  <a
                    className="button secondary"
                    href={workspaceHref('data', 'sources', { ...dataReturnParams(route), action: 'import' })}
                  >
                    导入数据
                  </a>
                </>
              ) : (
                <>
                  <button className="button secondary" onClick={() => selectAction('register')}>
                    <Plus size={16} />
                    登记来源
                  </button>
                  <button className="button secondary" onClick={() => selectAction('import')}>
                    导入数据
                  </button>
                </>
              )}
            </div>
          </div>
          {error && (
            <p className="registry-error" role="alert">
              {error}
            </p>
          )}
          <InvalidDatasetNotice ids={invalidIds} />
          {loading ? (
            <div className="registry-loading" role="status">
              <LoaderCircle size={16} className="spin" />
              正在读取{title}…
            </div>
          ) : rows.length ? (
            <DatasetCards
              rows={rows}
              busy={busy}
              onOpen={(row) =>
                row.assetId
                  ? openVersion(row.assetId, row.versionId)
                  : navigateWorkspace('data', 'datasets', { ...dataReturnParams(route), dataset_id: row.datasetId })
              }
            />
          ) : (
            <div className="registry-empty">
              <Database size={20} />
              <strong>暂无匹配的{isDatasets ? '数据集' : '来源'}</strong>
            </div>
          )}
          <div className="registry-pagination">
            <span>
              共 {total} 项，第 {currentPage} / {pages} 页
            </span>
            <div className="registry-actions">
              <button
                className="button secondary"
                disabled={loading || currentPage <= 1}
                onClick={() => filter({ list_page: currentPage - 1 })}
              >
                上一页
              </button>
              <button
                className="button secondary"
                disabled={loading || currentPage >= pages}
                onClick={() => filter({ list_page: currentPage + 1 })}
              >
                下一页
              </button>
            </div>
          </div>
        </>
      )}
      {detail && (
        <section className="registry-panel" aria-label="数据资产详情">
          <div className="registry-panel-header">
            <h3>{summary?.title || asset?.name || '固定版本'}</h3>
            {version && <span className="registry-chip">v{version.version}</span>}
          </div>
          <div className="registry-panel-body">
            {detailError && (
              <p className="registry-error" role="alert">
                {detailError}
              </p>
            )}
            {detailLoading && <p role="status">正在读取固定版本…</p>}
            {!detailLoading && asset && (
              <>
                <label>
                  固定版本
                  <select
                    value={versionId}
                    disabled={busy}
                    onChange={(event) => openVersion(asset.id, event.target.value)}
                  >
                    <option value="" disabled>
                      选择固定版本
                    </option>
                    {asset.versions?.map((item) => (
                      <option key={item.id} value={item.id}>
                        v{item.version} / {date(item.created_at)}
                        {item.archived ? '，已归档' : ''}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="registry-tabs" aria-label="数据版本详情页签">
                  {Object.entries({
                    overview: '概况',
                    trajectories: singleImportTrial ? '轨迹与文件' : isDatasets ? '轨迹与导出' : '获取与文件',
                    versions: '来源与版本',
                    checks: '校验记录',
                  }).map(([id, name]) => (
                    <button
                      key={id}
                      type="button"
                      aria-pressed={tab === id && action !== 'derive'}
                      disabled={busy}
                      onClick={() => selectTab(id)}
                    >
                      {name}
                    </button>
                  ))}
                </div>
                {action === 'derive' && version ? (
                  <>
                    <h3>登记派生版本</h3>
                    <DerivationForm key={version.id} asset={asset} parent={version} busy={busy} onSave={derive} />
                  </>
                ) : version && descriptor ? (
                  <>
                    {tab === 'overview' && (
                      <>
                        <dl className="registry-metadata">
                          <dt>Benchmark</dt>
                          <dd>{benchmarkName(scope?.benchmark_id || '')}</dd>
                          <dt>任务 / 本体</dt>
                          <dd>
                            {scope?.task_ids.join('、') || '任务未声明'}
                            <br />
                            {scope?.robot_ids.join('、') || '本体未声明'}
                          </dd>
                          <dt>处理方法</dt>
                          <dd>{summary?.method}</dd>
                          <dt>轨迹数量</dt>
                          <dd>{summary?.count === null ? '未核实' : summary?.count}</dd>
                          <dt>发布来源</dt>
                          <dd>{publicationNames[descriptor.publication.kind] || descriptor.publication.kind}</dd>
                          <dt>上次文件检查</dt>
                          <dd>
                            {statusNames[version.availability] || version.availability}
                            {version.archived ? '，已归档' : ''} /{' '}
                            {version.last_checked_at ? date(version.last_checked_at) : '检查时间未记录'}
                          </dd>
                        </dl>
                        {version.resolved_scope && (
                          <p className="registry-section-note">
                            范围依据：
                            {(
                              {
                                verified: '已核对绑定证据',
                                declared: '来源声明',
                                unresolved: '证据不足',
                                conflict: '证据冲突',
                              } as Record<string, string>
                            )[version.resolved_scope.status] || version.resolved_scope.status}
                            。{version.resolved_scope.reason}
                          </p>
                        )}
                        <p className="registry-section-note">
                          {singleImportTrial && managedId
                            ? '此固定版本关联本次导入数据，可查看轨迹与文件清单。'
                            : version.rollout_binding
                              ? '此版本保存一个完整模型回合，可查看与下载；任务失败回合保留真实结果，目前不能加入托管数据组合。'
                              : managedId
                                ? '此版本关联托管数据集，可查看轨迹和可用导出；组合发布仍需服务端核验兼容性与原生成功。'
                                : '此版本是来源或处理说明登记；文件获取、可读轨迹与任务成功分别验证。'}
                        </p>
                        <div className="registry-table-wrap">
                          <table className="registry-table">
                            <thead>
                              <tr>
                                <th>用途</th>
                                <th>来源声明</th>
                                <th>平台计划</th>
                              </tr>
                            </thead>
                            <tbody>
                              <tr>
                                <th>用途</th>
                                <td>{purposesLabel(descriptor.usage.declared_purposes)}</td>
                                <td>{purposesLabel(descriptor.usage.platform_purposes)}</td>
                              </tr>
                              <tr>
                                <th>划分</th>
                                <td>{splitNames[descriptor.usage.declared_split || ''] || '未指定'}</td>
                                <td>{splitNames[descriptor.usage.platform_split || ''] || '未指定'}</td>
                              </tr>
                            </tbody>
                          </table>
                        </div>
                      </>
                    )}
                    {tab === 'trajectories' && (
                      <>
                        {managedId ? (
                          <DatasetDetail
                            key={managedId}
                            id={managedId}
                            refreshToken={refreshToken + revision}
                            onClose={() => selectTab('overview')}
                            onDeleted={reload}
                            previewOnly={singleImportTrial}
                          />
                        ) : singleImportTrial ? (
                          <p>该版本暂无可预览的导入轨迹。</p>
                        ) : version.rollout_binding ? (
                          <RolloutStatus key={version.id} version={version} onChanged={reload} />
                        ) : (
                          <>
                            <OfficialAcquisitionPanel key={version.id} version={version} onChanged={reload} />
                            {descriptor.publication.kind !== 'OFFICIAL_RELEASE' && (
                              <p>尚无绑定的可读轨迹。可从来源管理导入数据；登记文件路径不会自动获取文件。</p>
                            )}
                          </>
                        )}
                        <details>
                          <summary>固定文件清单（{descriptor.files.length} 项）</summary>
                          <div className="registry-file-list">
                            {descriptor.files.map((file, index) => (
                              <div key={index}>
                                <strong>{file.path}</strong>
                                <span>
                                  {file.format} / {file.size_bytes?.toLocaleString() ?? '未声明'} 字节
                                </span>
                                <code>{file.sha256 || '未声明摘要'}</code>
                              </div>
                            ))}
                          </div>
                        </details>
                      </>
                    )}
                    {tab === 'versions' && (
                      <>
                        <dl className="registry-metadata">
                          <dt>资产 ID</dt>
                          <dd>
                            <code>{asset.id}</code>
                          </dd>
                          <dt>版本 ID</dt>
                          <dd>
                            <code>{version.id}</code>
                          </dd>
                          <dt>描述摘要</dt>
                          <dd>
                            <code>{version.descriptor_sha256}</code>
                          </dd>
                          <dt>发布者 / 版本</dt>
                          <dd>
                            {descriptor.publication.publisher || '未声明'} /{' '}
                            {descriptor.publication.release_revision || '未声明'}
                          </dd>
                          <dt>来源地址</dt>
                          <dd>{descriptor.publication.source_url || '未声明'}</dd>
                        </dl>
                        <h3>父来源与处理关系</h3>
                        {version.resolved_parent_versions?.length ? (
                          <ul className="registry-lineage">
                            {version.resolved_parent_versions.map((parent, index) => (
                              <li key={index}>
                                <strong>
                                  {(
                                    {
                                      source_dataset: '源数据集',
                                      retry_parent: '接续父批次',
                                      declared_parent: '声明父版本',
                                    } as Record<string, string>
                                  )[parent.relation] || parent.relation}
                                </strong>{' '}
                                /{' '}
                                {(
                                  {
                                    verified: '关联已核对',
                                    unbound: '尚未关联版本',
                                    unavailable: '证据不可用',
                                    conflict: '证据冲突',
                                  } as Record<string, string>
                                )[parent.status] || parent.status}
                                <br />
                                {parent.version_id ? (
                                  <a
                                    href={workspaceHref('data', 'datasets', {
                                      ...dataReturnParams(route),
                                      version_id: parent.version_id,
                                      asset_id: parent.asset_id || undefined,
                                      tab: 'versions',
                                    })}
                                  >
                                    {parent.version_id}
                                  </a>
                                ) : parent.dataset_id ? (
                                  <a
                                    href={workspaceHref('data', 'datasets', {
                                      ...dataReturnParams(route),
                                      dataset_id: parent.dataset_id,
                                    })}
                                  >
                                    {parent.dataset_id}
                                  </a>
                                ) : (
                                  '未解析到父版本'
                                )}
                                {parent.reason && <p>{parent.reason}</p>}
                              </li>
                            ))}
                          </ul>
                        ) : descriptor.process.parent_version_ids.length ? (
                          <ul>
                            {descriptor.process.parent_version_ids.map((id) => (
                              <li key={id}>
                                <a
                                  href={workspaceHref('data', 'datasets', {
                                    ...dataReturnParams(route),
                                    version_id: id,
                                    tab: 'versions',
                                  })}
                                >
                                  {id}
                                </a>{' '}
                                ，登记关系
                              </li>
                            ))}
                          </ul>
                        ) : (
                          <p>未声明父版本。</p>
                        )}
                        <details>
                          <summary>原始来源、处理参数与血缘</summary>
                          <pre>
                            {pretty({
                              scope: descriptor.scope,
                              publication: descriptor.publication,
                              process: descriptor.process,
                              lineage: descriptor.lineage,
                            })}
                          </pre>
                        </details>
                        {!singleImportTrial && (
                          <button
                            className="button secondary"
                            disabled={busy || version.archived}
                            onClick={() =>
                              navigateWorkspace('data', mode, {
                                ...Object.fromEntries(route.params),
                                asset_id: asset.id,
                                version_id: version.id,
                                action: 'derive',
                              })
                            }
                          >
                            <GitBranch size={16} />
                            登记派生说明
                          </button>
                        )}
                      </>
                    )}
                    {tab === 'checks' && (
                      <>
                        <div className="registry-table-wrap">
                          <table className="registry-table">
                            <thead>
                              <tr>
                                <th>上次文件检查</th>
                                <th>完整性</th>
                                <th>独立读回</th>
                                <th>任务结果</th>
                              </tr>
                            </thead>
                            <tbody>
                              <tr>
                                {[
                                  version.availability,
                                  version.integrity,
                                  version.readability,
                                  version.task_result,
                                ].map((value, index) => (
                                  <td key={index}>{statusNames[value] || value}</td>
                                ))}
                              </tr>
                            </tbody>
                          </table>
                        </div>
                        <p className="registry-section-note">
                          显示上次检查结果；检查时间：
                          {version.last_checked_at ? date(version.last_checked_at) : '未记录'}。本次查询未重新验证文件。
                        </p>
                        {!singleImportTrial && (
                          <>
                            <ManagedDatasetStatus
                              key={version.id}
                              version={version}
                              busy={busy}
                              onBusy={setBusy}
                              onChecked={reload}
                              showNotice={showNotice}
                            />
                            {version.rollout_binding && (
                              <RolloutStatus key={version.id} version={version} onChanged={reload} />
                            )}
                          </>
                        )}
                        {!singleImportTrial && descriptor.publication.kind === 'OFFICIAL_RELEASE' && (
                          <>
                            <p>获取与独立检查操作位于“获取与文件”。</p>
                            <details>
                              <summary>上次来源文件检查</summary>
                              <pre>{pretty(version.last_official_check || {})}</pre>
                            </details>
                            <button className="button secondary" onClick={() => selectTab('trajectories')}>
                              查看获取与文件
                            </button>
                          </>
                        )}
                      </>
                    )}
                  </>
                ) : (
                  <>
                    <p>请选择固定版本，不会自动替换为最新版本。</p>
                    <div className="data-version-choice">
                      {asset.versions?.map((item) => (
                        <a
                          key={item.id}
                          href={workspaceHref('data', mode, {
                            asset_id: asset.id,
                            version_id: item.id,
                            tab: 'overview',
                          })}
                        >
                          v{item.version} / {date(item.created_at)}
                        </a>
                      ))}
                    </div>
                  </>
                )}
              </>
            )}
          </div>
        </section>
      )}
    </div>
  )
}
