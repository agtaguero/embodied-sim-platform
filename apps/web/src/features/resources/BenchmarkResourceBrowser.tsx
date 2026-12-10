import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import {
  ArrowLeft,
  ArrowUpRight,
  Box,
  Check,
  ChevronRight,
  Layers3,
  LoaderCircle,
  LockKeyhole,
  Play,
  RefreshCw,
  Search,
} from 'lucide-react'
import { api, type Benchmark } from '../../shared/api'
import { usePolledResource } from '../../shared/usePolledResource'
import { CreateRunPanel } from '../runs/CreateRunPanel'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import type { BenchmarkVisualBundle } from './benchmark-visuals'
import './BenchmarkResourceBrowser.css'
import BenchmarkReferencePanel from './BenchmarkReferencePanel'

const BenchmarkPreview = lazy(() => import('./BenchmarkPreview'))
type Entry = {
  id: string
  kind: 'task' | 'asset'
  name: string
  benchmark: string
  native_id?: string
  suite?: string
  path?: string
  format?: string
  asset_type?: string
  preview_unavailable?: string
  reference_unavailable?: string
  read_only: true
}
type Collection = { id: string; name: string; status: string; reason: string; asset_count: number }
type Summary = { items: { id: string; name: string; engine: string; task_count: number | null }[] }
type Catalog = {
  suite_check_supported: boolean
  items: Entry[]
  total: number
  total_pages: number
  page: number
  task_count: number
  asset_count: number
  collections: Collection[]
  source: Record<string, unknown>
  manifest_sha256: string
}
type Detail = Entry & {
  scene_definition?: { kind: 'layout' | 'style'; split: string; sha256: string; yaml: string }
  source: Record<string, unknown>
  engine: string
  definition?: Record<string, unknown>
  related: Entry[]
  collections?: Collection[]
  collection?: Collection
  evidence?: { path: string; sha256: string; pinned: boolean }[]
  warnings?: string[]
  dependency_note: string
  links?: { rel?: 'diagnose'; label: string; href: string }[]
  preview_supported?: boolean
  preview_note?: string
  dependency_tokens?: string[]
}
type Preview = {
  id: string
  status: string
  created_at: string
  seed: number
  image_url: string | null
  frame_count: number
  href: string
  error?: string
}
const errorText = (cause: unknown) => (cause instanceof Error ? cause.message : '读取失败')
const typeName = (item: Entry) =>
  item.kind === 'task'
    ? '原生任务'
    : { robot: '机器人', object: '物体', furniture: '家具与器具', environment: '环境', collection: '模型' }[
        item.asset_type || ''
      ] || '模型'
const stateName = (state: string) =>
  ({ queued: '等待资源', running: '原生预览中', succeeded: '执行完成', failed: '执行失败', cancelled: '已取消' })[
    state
  ] || state
const href = (item: Entry) =>
  workspaceHref('resources', 'benchmarks', { benchmark: item.benchmark, kind: item.kind, id: item.id })

function useRead<T>(path: string | null, revision: number, directoryRevision = 0) {
  const refreshed = useRef(0)
  const [state, setState] = useState<{ key: string | null; data: T | null; error: string; loading: boolean }>({
    key: null,
    data: null,
    error: '',
    loading: false,
  })
  useEffect(() => {
    if (!path) return
    const abort = new AbortController()
    setState((previous) => ({
      key: path,
      data: previous.key === path ? previous.data : null,
      error: '',
      loading: true,
    }))
    const requestPath = directoryRevision > refreshed.current ? `${path}&refresh=true` : path
    refreshed.current = directoryRevision
    void api<T>(requestPath, { signal: abort.signal })
      .then((data) => {
        if (!abort.signal.aborted) setState({ key: path, data, error: '', loading: false })
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setState({ key: path, data: null, error: errorText(cause), loading: false })
      })
    return () => abort.abort()
  }, [path, revision, directoryRevision])
  return state.key === path ? state : { key: path, data: null, error: '', loading: !!path }
}

function Related({ items }: { items: Entry[] }) {
  const [limit, setLimit] = useState(12)
  return (
    <>
      <div className="benchmark-relations">
        {items.slice(0, limit).map((item) => (
          <a key={item.id} href={href(item)}>
            <Box size={16} />
            <span>
              <strong>{item.name}</strong>
              <small>
                {typeName(item)}
                {item.format ? ` · ${item.format.toUpperCase()}` : ''}
              </small>
            </span>
            <ChevronRight size={16} />
          </a>
        ))}
      </div>
      {items.length > limit && (
        <button className="button secondary" onClick={() => setLimit((value) => value + 24)}>
          继续查看（共 {items.length} 项）
        </button>
      )}
    </>
  )
}

function NativePreview({ detail }: { detail: Detail }) {
  const base = `/benchmark-resources/${detail.benchmark}/tasks/${detail.id}/previews`
  const [revision, setRevision] = useState(0),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const [seed, setSeed] = useState('42'),
    [selected, setSelected] = useState('')
  const key = useRef<{ seed: number; key: string } | null>(null)
  const records = useRead<{ items: Preview[] }>(base, revision)
  const current = records.data?.items.find((item) => item.id === selected) || records.data?.items[0]
  const pending = records.data?.items.some((item) => ['queued', 'running'].includes(item.status))
  useEffect(() => {
    if (!pending) return
    const timer = window.setTimeout(() => setRevision((value) => value + 1), 2000)
    return () => window.clearTimeout(timer)
  }, [pending, records.data])
  return (
    <section className="benchmark-section">
      <h3>任务场景预览</h3>
      <p>{detail.preview_note}</p>
      {detail.preview_supported && (
        <form
          className="benchmark-preview-actions"
          onSubmit={(event) => {
            event.preventDefault()
            const value = Number(seed)
            if (!seed.trim() || !Number.isSafeInteger(value) || value < 0 || value > 2147483647) {
              setError('seed 需为 0–2147483647 的整数')
              return
            }
            if (!key.current || key.current.seed !== value) key.current = { seed: value, key: crypto.randomUUID() }
            setBusy(true)
            setError('')
            void api<{ id: string }>(base, {
              method: 'POST',
              headers: { 'Idempotency-Key': key.current.key },
              body: JSON.stringify({ seed: value }),
            })
              .then((run) => {
                setSelected(run.id)
                key.current = null
                setRevision((v) => v + 1)
              })
              .catch((cause) => setError(errorText(cause)))
              .finally(() => setBusy(false))
          }}
        >
          <label>
            预览 seed
            <input
              aria-label="预览 seed"
              type="number"
              min="0"
              max="2147483647"
              value={seed}
              onChange={(event) => setSeed(event.target.value)}
            />
          </label>
          <button className="button primary" disabled={busy || pending}>
            {busy ? <LoaderCircle size={16} className="spin" /> : <Play size={16} />}运行 1 步原生预览
          </button>
        </form>
      )}
      {(error || records.error) && (
        <p role="alert" className="registry-error">
          {error || records.error}
        </p>
      )}
      {current ? (
        <>
          <div className="benchmark-preview-actions">
            <select
              aria-label="选择原生预览记录"
              value={current.id}
              onChange={(event) => setSelected(event.target.value)}
            >
              {records.data?.items.map((item) => (
                <option key={item.id} value={item.id}>
                  {new Date(item.created_at).toLocaleString()} · {stateName(item.status)} · seed {item.seed}
                </option>
              ))}
            </select>
            <a className="button secondary" href={current.href}>
              查看运行记录 <ArrowUpRight size={14} />
            </a>
            {['queued', 'running'].includes(current.status) && (
              <button
                className="button secondary"
                disabled={busy}
                onClick={() => {
                  setBusy(true)
                  setError('')
                  void api(`${base}/${current.id}/cancel`, { method: 'POST' })
                    .then(() => setRevision((v) => v + 1))
                    .catch((cause) => setError(errorText(cause)))
                    .finally(() => setBusy(false))
                }}
              >
                取消预览
              </button>
            )}
          </div>
          {current.image_url ? (
            <figure className="benchmark-native-image">
              <img
                key={current.id}
                src={`${current.image_url}?sequence=${current.frame_count}`}
                alt={`${detail.name} 的实际原生相机画面`}
              />
              <figcaption>
                实际运行图像 · seed {current.seed} · {stateName(current.status)} · {current.frame_count}{' '}
                帧。此图属于所列运行记录，未重新验证当前安装身份。
              </figcaption>
            </figure>
          ) : (
            <p role="status">
              {['queued', 'running'].includes(current.status)
                ? '等待原生任务返回相机画面…'
                : '此记录没有可读回的相机图像。'}
            </p>
          )}
          {current.error && <p className="registry-error">{current.error}</p>}
        </>
      ) : (
        <p className="benchmark-empty">尚无此任务的原生预览记录。{records.loading ? '正在读取…' : ''}</p>
      )}
    </section>
  )
}

type Notice = (message: string, error?: boolean) => void

function BenchmarkCheckForm({
  benchmark,
  taskId,
  showNotice,
}: {
  benchmark: string
  taskId?: string
  showNotice: Notice
}) {
  const { data, error, loading, refresh } = usePolledResource<{ items: Benchmark[] }>('/benchmarks', {
    intervalMs: 5000,
  })
  const options = data?.items.find((item) => item.id === benchmark)
  return (
    <>
      {error && (
        <div className="runtime-error" role="alert">
          {error}{' '}
          <button className="text-button" onClick={() => void refresh()}>
            重新读取
          </button>
        </div>
      )}
      {loading && !data && <p role="status">正在读取诊断选项…</p>}
      {data && !options && <p role="status">当前运行目录没有此基准的检查选项。</p>}
      {options &&
        (taskId !== undefined ? (
          <CreateRunPanel
            mode="single"
            taskId={taskId}
            benchmark={options}
            disabled={!!error}
            showNotice={showNotice}
            onCreated={(run) => {
              navigateWorkspace('runs', 'history', { run: run.id })
              showNotice('诊断试跑已提交')
            }}
          />
        ) : (
          <CreateRunPanel
            mode="batch"
            benchmark={options}
            disabled={!!error}
            showNotice={showNotice}
            onBatchCreated={(batch) => {
              navigateWorkspace('runs', 'history', { batch: batch.id })
              showNotice('已提交整套检查，共 ' + batch.planned_tasks + ' 个任务')
            }}
          />
        ))}
    </>
  )
}

function ResourceDetail({ detail, diagnose, showNotice }: { detail: Detail; diagnose: boolean; showNotice: Notice }) {
  const [bundle, setBundle] = useState<BenchmarkVisualBundle | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])
  return (
    <article className="benchmark-detail">
      <header>
        <div className="benchmark-eyebrow">
          <LockKeyhole size={13} />
          官方来源 · 只读 · {detail.engine}
        </div>
        <h2>{detail.name}</h2>
        <p>{detail.path || detail.native_id}</p>
        <div className="benchmark-preview-actions">
          {detail.links?.map((link) => (
            <a
              key={link.href}
              className="button secondary"
              href={diagnose && link.rel === 'diagnose' ? href(detail) : link.href}
            >
              {diagnose && link.rel === 'diagnose' ? '收起诊断试跑' : link.label}
              <ArrowUpRight size={14} />
            </a>
          ))}
        </div>
      </header>
      {diagnose &&
        detail.kind === 'task' &&
        (detail.links?.some((link) => link.rel === 'diagnose') ? (
          detail.native_id && (
            <BenchmarkCheckForm benchmark={detail.benchmark} taskId={detail.native_id} showNotice={showNotice} />
          )
        ) : (
          <p className="benchmark-empty" role="status">
            {detail.preview_note || '此任务未开放诊断试跑。'}
          </p>
        ))}
      {detail.kind === 'asset' &&
        !detail.scene_definition &&
        !detail.preview_unavailable &&
        !detail.reference_unavailable && (
          <BenchmarkReferencePanel key={detail.id} benchmark={detail.benchmark} identifier={detail.id} />
        )}
      {detail.reference_unavailable && <p className="benchmark-empty">{detail.reference_unavailable}</p>}
      {detail.scene_definition ? (
        <section className="benchmark-section">
          <h3>{detail.scene_definition.kind === 'layout' ? '厨房布局' : '厨房样式'}</h3>
          <p>
            {detail.scene_definition.split === 'train' ? '训练集' : '测试集'} · SHA-256{' '}
            <code>{detail.scene_definition.sha256}</code>
          </p>
          <pre>{detail.scene_definition.yaml}</pre>
        </section>
      ) : detail.kind === 'asset' ? (
        <section className="benchmark-section">
          <div className="benchmark-section-heading">
            <h3>真实模型预览</h3>
            <button
              className="button primary"
              disabled={busy || !!detail.preview_unavailable}
              onClick={() => {
                pending.current?.abort()
                const abort = new AbortController()
                pending.current = abort
                setBusy(true)
                setError('')
                setBundle(null)
                void api<BenchmarkVisualBundle>(`/benchmark-resources/${detail.benchmark}/assets/${detail.id}/bundle`, {
                  signal: abort.signal,
                })
                  .then((value) => {
                    if (!abort.signal.aborted) setBundle(value)
                  })
                  .catch((cause) => {
                    if (!abort.signal.aborted) setError(errorText(cause))
                  })
                  .finally(() => {
                    if (!abort.signal.aborted) setBusy(false)
                  })
              }}
            >
              {busy ? <LoaderCircle size={16} className="spin" /> : <Box size={16} />}加载实际模型文件
            </button>
          </div>
          {error && (
            <p className="registry-error" role="alert">
              {error}
            </p>
          )}
          {bundle ? (
            <Suspense fallback={<p role="status">正在准备三维查看器…</p>}>
              <BenchmarkPreview bundle={bundle} />
            </Suspense>
          ) : detail.preview_unavailable ? (
            <p className="benchmark-empty">此模型暂不能静态预览。{detail.preview_unavailable}</p>
          ) : (
            <p className="benchmark-empty">
              点击加载实际文件，查看可旋转、缩放的模型。预览使用文件静态姿态，物理与任务适配仍由原生入口检查。
            </p>
          )}
          {bundle && (
            <details>
              <summary>
                模型文件及依赖（{bundle.files.length} 个，{(bundle.total_bytes / 1024 ** 2).toFixed(1)} MiB）
              </summary>
              <ul className="benchmark-file-list">
                {bundle.files.map((file) => (
                  <li key={file.path}>
                    <span>{file.path}</span>
                    <small>{(file.size_bytes / 1024).toFixed(1)} KiB</small>
                    <code title={file.sha256}>{file.sha256.slice(0, 12)}</code>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      ) : (
        <NativePreview detail={detail} />
      )}
      <section className="benchmark-section">
        <h3>
          {detail.kind === 'task' ? '关联资产' : '关联任务'} <small>{detail.related.length}</small>
        </h3>
        <p>{detail.dependency_note}</p>
        {detail.related.length ? (
          <Related items={detail.related} />
        ) : (
          <p className="benchmark-empty">
            尚无可静态确认的直接关联。可继续浏览下方资产包；程序生成的几何与动态选择由原生场景预览确认。
          </p>
        )}
        {detail.warnings?.map((warning) => (
          <p className="registry-error" key={warning}>
            {warning}
          </p>
        ))}
        {!!detail.dependency_tokens?.length && (
          <details>
            <summary>源声明中的资产名称</summary>
            <p>{detail.dependency_tokens.join('、')}</p>
          </details>
        )}
        {(detail.collections || (detail.collection ? [detail.collection] : [])).map((collection) => (
          <a
            key={collection.id}
            className="benchmark-collection"
            href={workspaceHref('resources', 'benchmarks', {
              benchmark: detail.benchmark,
              kind: 'asset',
              collection: collection.id,
            })}
          >
            <Layers3 size={18} />
            <span>
              <strong>{collection.name}</strong>
              <small>
                {collection.asset_count} 个模型 · {collection.reason}
              </small>
            </span>
            <ChevronRight size={16} />
          </a>
        ))}
      </section>
      <section className="benchmark-section">
        <h3>来源与固定声明</h3>
        <dl className="benchmark-facts">
          <dt>来源</dt>
          <dd>{String(detail.source.repository || detail.benchmark)}</dd>
          <dt>上游版本</dt>
          <dd>{String(detail.source.revision || detail.source.version || '见固定任务声明')}</dd>
          <dt>编辑权限</dt>
          <dd>
            <LockKeyhole size={13} /> 只读；不会写入或覆盖官方安装文件
          </dd>
        </dl>
        {detail.evidence?.map((item) => (
          <p className="benchmark-evidence" key={item.path}>
            {item.path}
            <small>
              {item.pinned ? '已核对固定摘要' : '当前安装文件摘要'} · {item.sha256}
            </small>
          </p>
        ))}
        {detail.definition && (
          <details>
            <summary>查看原生任务声明</summary>
            <pre>{JSON.stringify(detail.definition, null, 2)}</pre>
          </details>
        )}
      </section>
    </article>
  )
}

export default function BenchmarkResourceBrowser({
  refreshToken = 0,
  showNotice,
}: {
  refreshToken?: number
  showNotice: Notice
}) {
  const route = useWorkspaceRoute(),
    benchmark = route.params.get('benchmark') || 'libero',
    kind = route.params.get('kind') === 'asset' ? 'asset' : 'task'
  const id = route.params.get('id') || '',
    query = route.params.get('query') || '',
    collection = route.params.get('collection') || ''
  const number = Number(route.params.get('page')),
    page = Number.isInteger(number) && number > 0 ? number : 1
  const [search, setSearch] = useState(query),
    [revision, setRevision] = useState(0)
  const legacyTask = !id && kind === 'task' ? route.params.get('task') : null
  const creatingSuite = !id && kind === 'task' && route.params.get('action') === 'check-suite'
  const summary = useRead<Summary>('/benchmark-resources', refreshToken)
  const params = new URLSearchParams({
    kind,
    page: String(page),
    page_size: '24',
    query,
    collection,
  })
  if (legacyTask) {
    params.set('native_id', legacyTask)
    params.set('page_size', '1')
  }
  const catalog = useRead<Catalog>(
    id ? null : `/benchmark-resources/${encodeURIComponent(benchmark)}?${params}`,
    refreshToken + revision,
    revision,
  )
  const detail = useRead<Detail>(
    id ? `/benchmark-resources/${encodeURIComponent(benchmark)}/${kind}/${encodeURIComponent(id)}` : null,
    refreshToken + revision,
  )
  const resolvedTask = legacyTask ? catalog.data?.items.find((item) => item.native_id === legacyTask) : undefined
  useEffect(() => {
    if (resolvedTask)
      navigateWorkspace(
        'resources',
        'benchmarks',
        { benchmark, kind: 'task', id: resolvedTask.id, action: 'diagnose' },
        true,
      )
  }, [benchmark, resolvedTask])
  const navigate = (patch: Record<string, string | undefined>) =>
    navigateWorkspace('resources', 'benchmarks', {
      benchmark,
      kind,
      query: query || undefined,
      collection: collection || undefined,
      page: page > 1 ? String(page) : undefined,
      ...patch,
    })
  useEffect(() => setSearch(query), [query])
  return (
    <div className="benchmark-browser">
      <nav className="benchmark-tabs" aria-label="选择 Benchmark">
        {summary.data?.items.map((item) => (
          <button
            key={item.id}
            aria-pressed={benchmark === item.id}
            onClick={() =>
              navigate({ benchmark: item.id, id: undefined, query: undefined, collection: undefined, page: undefined })
            }
          >
            <span>{item.name}</span>
            <small>
              {item.task_count != null && item.task_count + ' 任务 · '}
              {item.engine}
            </small>
          </button>
        ))}
      </nav>
      {summary.error && (
        <p className="registry-error" role="alert">
          {summary.error}
        </p>
      )}
      {legacyTask ? (
        <p role="status" className="benchmark-empty">
          {catalog.error ||
            (catalog.loading || resolvedTask ? '正在定位原任务…' : '此任务已不在当前 Benchmark 目录中。')}
        </p>
      ) : id ? (
        <>
          <a className="benchmark-back" href={workspaceHref('resources', 'benchmarks', { benchmark, kind })}>
            <ArrowLeft size={15} />
            返回{kind === 'task' ? '任务' : '资产'}目录
          </a>
          {detail.loading && <p role="status">正在读取资源详情…</p>}
          {detail.error && (
            <p className="registry-error" role="alert">
              {detail.error}
            </p>
          )}
          {detail.data && (
            <ResourceDetail
              key={`${benchmark}/${kind}/${id}`}
              detail={detail.data}
              diagnose={route.params.get('action') === 'diagnose'}
              showNotice={showNotice}
            />
          )}
        </>
      ) : creatingSuite ? (
        <>
          <a className="benchmark-back" href={workspaceHref('resources', 'benchmarks', { benchmark, kind: 'task' })}>
            <ArrowLeft size={15} /> 返回任务列表
          </a>
          {catalog.error && (
            <p className="registry-error" role="alert">
              {catalog.error}
            </p>
          )}
          {catalog.loading && !catalog.data && <p role="status">正在读取基准目录…</p>}
          {catalog.data &&
            (catalog.data.suite_check_supported ? (
              <BenchmarkCheckForm key={benchmark} benchmark={benchmark} showNotice={showNotice} />
            ) : (
              <p className="benchmark-empty" role="status">
                此基准当前未开放整套环境检查。
              </p>
            ))}
        </>
      ) : (
        <>
          <div className="benchmark-list-toolbar">
            <div className="resource-detail-tabs">
              <button
                aria-current={kind === 'task' ? 'page' : undefined}
                onClick={() => navigate({ kind: 'task', collection: undefined, page: undefined, query: undefined })}
              >
                原生任务
              </button>
              <button
                aria-current={kind === 'asset' ? 'page' : undefined}
                onClick={() => navigate({ kind: 'asset', collection: undefined, page: undefined, query: undefined })}
              >
                安装资产
              </button>
            </div>
            <form
              onSubmit={(event) => {
                event.preventDefault()
                navigate({ query: search || undefined, page: undefined })
              }}
            >
              <Search size={15} />
              <input
                aria-label="搜索 Benchmark 资源"
                placeholder="搜索任务、模型或原始路径"
                value={search}
                onChange={(event) => setSearch(event.target.value)}
              />
              <button className="button secondary">搜索</button>
            </form>
            {kind === 'task' && catalog.data?.suite_check_supported && (
              <a
                className="button secondary"
                href={workspaceHref('resources', 'benchmarks', { benchmark, kind: 'task', action: 'check-suite' })}
              >
                <Layers3 size={15} /> 整套检查
              </a>
            )}
            <button className="button secondary" disabled={catalog.loading} onClick={() => setRevision((v) => v + 1)}>
              <RefreshCw size={15} />
              刷新目录
            </button>
          </div>
          {catalog.data && (
            <>
              <div className="benchmark-summary">
                <span>
                  <strong>{catalog.data.task_count}</strong> 个任务配置
                </span>
                <span>
                  <strong>{catalog.data.asset_count}</strong> 个安装模型
                </span>
                <span>
                  <Check size={14} />
                  固定任务清单 · 原文件只读
                </span>
              </div>
              {kind === 'asset' && (
                <div className="benchmark-collection-filters">
                  <button
                    aria-pressed={!collection}
                    onClick={() => navigate({ collection: undefined, page: undefined })}
                  >
                    全部资产包
                  </button>
                  {catalog.data.collections.map((item) => (
                    <button
                      key={item.id}
                      aria-pressed={collection === item.id}
                      onClick={() => navigate({ collection: item.id, page: undefined })}
                    >
                      {item.name}
                      <small>{item.asset_count}</small>
                    </button>
                  ))}
                </div>
              )}
              {catalog.data.collections
                .filter((item) => item.status !== 'installed')
                .map((item) => (
                  <p className="registry-notice" key={item.id}>
                    {item.name}：{item.reason}
                  </p>
                ))}
            </>
          )}
          {catalog.loading && (
            <p className="benchmark-loading" role="status">
              <LoaderCircle size={18} className="spin" />
              正在读取官方目录与安装资产…
            </p>
          )}
          {catalog.error && (
            <p className="registry-error" role="alert">
              {catalog.error}
            </p>
          )}
          <div className="benchmark-card-grid">
            {catalog.data?.items.map((item) => (
              <a key={item.id} href={href(item)} className="benchmark-card">
                <div className="benchmark-card-top">
                  <span>{item.kind === 'task' ? <Play size={20} /> : <Box size={20} />}</span>
                  <small>
                    <LockKeyhole size={11} />
                    只读
                  </small>
                </div>
                <h3>{item.name}</h3>
                <p>{item.kind === 'task' ? item.native_id : item.path}</p>
                <div className="benchmark-card-bottom">
                  <span>
                    {item.suite || typeName(item)}
                    {item.format ? ` · ${item.format.toUpperCase()}` : ''}
                  </span>
                  <ArrowUpRight size={17} />
                </div>
              </a>
            ))}
          </div>
          {catalog.data && !catalog.data.items.length && (
            <p className="benchmark-empty">
              没有匹配的{kind === 'task' ? '任务' : '资产'}。可调整搜索条件或检查资产安装情况。
            </p>
          )}
          {catalog.data && (
            <div className="benchmark-pagination">
              <span>
                共 {catalog.data.total} 项 · 第 {page} / {catalog.data.total_pages} 页
              </span>
              <button
                className="button secondary"
                disabled={page <= 1}
                onClick={() => navigate({ page: String(page - 1) })}
              >
                上一页
              </button>
              <button
                className="button secondary"
                disabled={page >= catalog.data.total_pages}
                onClick={() => navigate({ page: String(page + 1) })}
              >
                下一页
              </button>
            </div>
          )}
        </>
      )}
    </div>
  )
}
