import { useEffect, useEffectEvent, useRef } from 'react'
import { ArrowRight, LoaderCircle, RefreshCw, Search } from 'lucide-react'
import Pagination from '../../shared/Pagination'
import { usePolledResource } from '../../shared/usePolledResource'
import type { GenerationDestination, GenerationEntrypoint } from './generation-navigation'
import './generation-capabilities.css'
import { navigateWorkspace, useWorkspaceRoute } from '../../shared/workspace-navigation'
import { useDataDraft } from '../data/data-workspace-state'
import { shown } from '../../shared/display'

type RouteId = 'expert' | 'replay' | 'augmentation'
type OfficialStatus = 'unknown' | 'documented' | 'not_found' | 'not_provided' | 'debug_only'
type Verification = 'verified' | 'unverified' | 'stale' | 'unknown'
type NativeMethod = {
  route: RouteId
  official: { status: OfficialStatus; note: string; evidence: { path: string; sha256: string; url: string }[] }
  integrated_recipe_count: number
  integrated_task_count: number
  verified_recipe_count: number
  verification_state: Verification
  bindings: {
    id: string
    task_id: string
    robot_id: string | string[]
    control_mode: string
    current_verification: Verification
  }[]
}
type Operation = {
  id: string
  kind: string
  label: string
  method?: string
  implementation_kind?: string
  status: 'available' | 'blocked' | 'unknown' | 'user_deferred'
  reason: string
  scope: 'benchmark' | 'custom' | 'legacy_custom'
  official_support: OfficialStatus
  platform_integrated?: boolean
  current_verification?: Verification
  official_note?: string
  evidence: unknown[]
  local_execution: string
  creates_new_demonstration: boolean
  entrypoint?: GenerationEntrypoint | null
}
type Task = {
  id: string
  benchmark_id: string
  task_id: string
  task_name: string
  scope: 'benchmark' | 'custom'
  task_version_id?: string | null
  routes: { id: RouteId; operations: Operation[] }[]
}
type Index = {
  schema_version: string
  read_only: boolean
  execution_authority: boolean
  catalog_status: {
    state: string
    checked_at: string | null
    error: string | null
    refreshing: boolean
    cached?: boolean
    stale?: boolean
  }
  total: number
  page: number
  page_size: number
  benchmarks: { id: string; name: string; total_tasks: number; deferred: boolean }[]
  items: Task[]
  notes: string[]
  metadata_errors?: { source: string; error: string }[]
  scope_decisions?: { benchmark_id: string; state: string; decided_on?: string | null; reason: string }[]
  native_methods?: { id: string; version: string; methods: NativeMethod[] }[]
  native_methods_reviewed_on?: string | null
}
const routes: { id: RouteId; label: string; description: string }[] = [
  { id: 'expert', label: '专家生成', description: '脚本、规划与专家策略' },
  { id: 'augmentation', label: '示范扩增', description: '以源示范生成新的场景轨迹' },
  { id: 'replay', label: '示范回放', description: '重放源示范，不计为新增独立示范' },
]
const statuses = {
  available: '可配置（执行前复核）',
  blocked: '需先处理',
  unknown: '尚未确认',
  user_deferred: '用户暂缓',
}
const officialStatuses: Record<OfficialStatus, string> = {
  unknown: '尚未核实',
  documented: '官方提供',
  not_found: '本次范围未找到',
  not_provided: '该版本未提供',
  debug_only: '仅调试用途',
}
const verificationLabels: Record<Verification, string> = {
  verified: '当前快照验收通过',
  unverified: '当前未验证',
  stale: '快照过期，待复核',
  unknown: '等待环境检查',
}
const scopes = { benchmark: '基准任务', custom: '自定义任务', legacy_custom: '历史自定义任务' }
const kinds: Record<string, string> = { expert_generate: '原生专家', augment: '原生示范扩增', replay: '示范回放' }
const implementations: Record<string, string> = {
  expert_script: '专家脚本／运动规划',
  recipe_augmentation: '原生示范扩增',
  expert_policy: '专家策略',
  unconfigured: '尚未配置实现',
  source_replay: '源示范动作重放',
  official_mimicgen: '官方 MimicGen',
}
const execution: Record<string, string> = {
  exclusive: '执行需独占原生资源',
  shared_cpu_qualified: '仅已准入的 CPU 工作可共享',
  metadata_only: '仅元数据，未授予执行资格',
}
const methods: Record<string, string> = {
  EXPERT_SCRIPT: '专家脚本',
  SCRIPT_PLANNER: '脚本／运动规划',
  POLICY_ROLLOUT: '专家策略 rollout',
  DEMO_AUGMENT: '示范扩增',
  SOURCE_REPLAY: '源动作重放',
}
const pending = (value: Index) => value.catalog_status.state === 'loading' || value.catalog_status.refreshing
const entryKinds = new Set(['recipe'])
const evidenceText = (value: unknown) => (typeof value === 'string' ? value : JSON.stringify(value))
const metadataSources: Record<string, string> = {
  scope: '任务范围决定',
  native_methods: '原生方法版本核实',
  models: '模型元数据',
  resources: '任务资源与实例凭据',
  official_sources: '官方数据来源',
}

export default function GenerationCapabilitiesPanel({
  refreshToken,
  onOpen,
}: {
  refreshToken: number
  onOpen: (target: GenerationDestination) => void
}) {
  const workspace = useWorkspaceRoute()
  const [query, setQuery] = useDataDraft('routes:query', workspace.params.get('q') || '')
  const search = workspace.params.get('q') || ''
  const benchmark = workspace.params.get('benchmark_id') || '',
    route = workspace.params.get('route') || ''
  const page = Math.max(1, Number(workspace.params.get('catalog_page')) || 1),
    pageSize = 10
  const selectedId = workspace.params.get('task_key') || ''
  const resultHeading = useRef<HTMLHeadingElement>(null)
  const change = (values: Record<string, string | undefined>) =>
    navigateWorkspace('data', 'routes', { ...Object.fromEntries(workspace.params), ...values })
  const setPage = (value: number) => change({ catalog_page: String(value) })
  const params = new URLSearchParams({ page: String(page), page_size: String(pageSize) })
  if (benchmark) params.set('benchmark_id', benchmark)
  if (route) params.set('route', route)
  if (search) params.set('q', search)
  const index = usePolledResource<Index>(`/generation-capabilities?${params}`, {
    refreshToken,
    intervalMs: 2500,
    pollWhile: pending,
  })
  const status = index.data?.catalog_status
  const selectedTask = index.data?.items.find((task) => task.id === selectedId)
  useEffect(() => {
    if (selectedTask?.id) resultHeading.current?.scrollIntoView({ block: 'start' })
  }, [selectedTask?.id])
  const metadataErrors = index.data?.metadata_errors || []
  const lastPage = index.data ? Math.max(1, Math.ceil(index.data.total / pageSize)) : 0
  const clampPage = useEffectEvent(setPage)
  useEffect(() => {
    if (lastPage && page > lastPage) clampPage(lastPage)
  }, [lastPage, page])
  const error = index.error || status?.error
  const isPending = index.loading || !!(index.data && pending(index.data))
  const supportedSchema = !index.data || index.data.schema_version === 'generation-route-index.v1'
  const verification = (value: Verification): Verification => (index.error || !supportedSchema ? 'stale' : value)
  return (
    <section className="section-panel generation-capabilities" aria-label="三类原生方法能力索引">
      <div className="section-heading">
        <h2>
          方法能力索引 <span className="count-badge">{index.data?.total ?? '—'}</span>
        </h2>
        <button className="text-button" disabled={index.refreshing} onClick={() => void index.refresh()}>
          <RefreshCw size={14} className={index.refreshing ? 'spin' : ''} />
          刷新索引
        </button>
      </div>
      <div className="capability-content">
        <form
          className="capability-filters"
          onSubmit={(event) => {
            event.preventDefault()
            change({ q: query.trim(), catalog_page: '1', task_key: undefined })
          }}
        >
          <input
            aria-label="搜索任务"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索任务名称或 ID"
          />
          <select
            aria-label="任务目录"
            value={benchmark}
            onChange={(event) => {
              change({ benchmark_id: event.target.value, catalog_page: '1', task_key: undefined })
            }}
          >
            <option value="">全部目录</option>
            {index.data?.benchmarks.map((item) => (
              <option key={item.id} value={item.id}>
                {shown(item.name)} / {item.total_tasks} 个任务{item.deferred ? '，用户暂缓' : ''}
              </option>
            ))}
          </select>
          <select
            aria-label="筛选路线"
            value={route}
            onChange={(event) => {
              change({ route: event.target.value, catalog_page: '1', task_key: undefined })
            }}
          >
            <option value="">全部路线</option>
            {routes.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label}
              </option>
            ))}
          </select>
          <button className="button secondary" type="submit">
            <Search size={14} />
            查询
          </button>
        </form>
        <div className="capability-catalog-status" role="status">
          {isPending && <LoaderCircle size={14} className="spin" />}
          {isPending
            ? '正在读取或更新能力目录…'
            : status?.state === 'ready'
              ? '已读取当前索引快照'
              : '能力目录尚未就绪'}
          {status?.checked_at && `，检查时间 ${new Date(status.checked_at).toLocaleString('zh-CN')}`}
          {(status?.cached || status?.stale) && '，历史快照，执行资格需重新核验'}
          {route && '，筛选匹配任务，仍保留三类原生方法对照'}
        </div>
        {!!metadataErrors.length && (
          <div className="generation-error" role="alert">
            <strong>部分来源元数据未能读取，相关能力可能缺项。</strong>
            <ul>
              {metadataErrors.map((message, index) => (
                <li key={index}>
                  {metadataSources[message.source] || '目录来源'}：{message.error}
                </li>
              ))}
            </ul>
          </div>
        )}
        {error && (
          <div className="generation-error" role="alert">
            能力索引读取失败：{error}。{index.data?.items.length ? '当前保留上次读取的内容。' : ''}
            <button className="text-button" onClick={() => void index.refresh()}>
              重试
            </button>
          </div>
        )}
        {!supportedSchema && (
          <p className="generation-error" role="alert">
            能力索引版本暂不兼容，请更新页面或服务；入口已停用。
          </p>
        )}
        {!index.loading && !isPending && !error && !index.data?.items.length && (
          <p className="generation-empty">没有匹配的任务</p>
        )}
        <div className="data-route-picker">
          <label>
            对照任务
            <select
              aria-label="选择路线任务"
              value={selectedId}
              onChange={(event) => change({ task_key: event.target.value })}
            >
              <option value="">选择任务</option>
              {selectedId && !index.data?.items.some((task) => task.id === selectedId) && (
                <option value={selectedId}>所选任务不在本页：{selectedId}</option>
              )}
              {index.data?.items.map((task) => (
                <option key={task.id} value={task.id}>
                  {task.task_name} / {task.benchmark_id} / {task.task_id}
                </option>
              ))}
            </select>
          </label>
        </div>
        {!!index.data && index.data.total > 0 && (
          <Pagination page={page} total={index.data.total} pageSize={pageSize} onPageChange={setPage} />
        )}
        {selectedId && !isPending && !index.data?.items.some((task) => task.id === selectedId) && (
          <p role="status">指定任务不在当前结果页。请调整筛选或分页；没有替换为其他任务。</p>
        )}
        <div className="capability-tasks">
          {index.data?.items
            .filter((task) => task.id === selectedId)
            .map((task) => (
              <article key={task.id} className="capability-task" aria-label={`${task.task_name} 三类原生方法对照`}>
                <header>
                  <div>
                    <h3 ref={resultHeading}>{task.task_name}</h3>
                    <p>
                      {task.benchmark_id} / <code>{task.task_id}</code>
                    </p>
                  </div>
                  <span>
                    {scopes[task.scope] || task.scope}
                    {task.task_version_id && <small>版本 {task.task_version_id}</small>}
                  </span>
                </header>
                <div className="capability-routes">
                  {routes.map((definition) => {
                    const operations = task.routes.find((item) => item.id === definition.id)?.operations || []
                    return (
                      <section
                        key={definition.id}
                        className={`capability-route ${route === definition.id ? 'is-filtered' : ''}`}
                        aria-label={definition.label}
                      >
                        <h4>{definition.label}</h4>
                        <p className="capability-route-description">{definition.description}</p>
                        {!operations.length && (
                          <div className="capability-operation">
                            <span className="capability-status unknown">尚未确认</span>
                            <p>当前目录没有此路线的能力记录；官方支持情况尚未核实。</p>
                          </div>
                        )}
                        {operations.map((operation) => (
                          <div key={operation.id} className="capability-operation">
                            <strong>{operation.label}</strong>
                            <span className={`capability-status ${operation.status}`}>
                              {statuses[operation.status] || '尚未确认'}
                            </span>
                            <p className="capability-reason">
                              {operation.reason || '目录未提供详细限制；执行前需要重新核验。'}
                            </p>
                            <p>
                              {kinds[operation.kind] || '目录登记操作'} /{' '}
                              {operation.creates_new_demonstration ? '新增示范须验收' : '不计为新增示范'}
                            </p>
                            <p>
                              官方：{officialStatuses[operation.official_support] || '尚未核实'}，接入：
                              {operation.platform_integrated ? '已接入' : '待核对'}，验证：
                              {verificationLabels[verification(operation.current_verification || 'unknown')]}
                            </p>
                            {operation.official_note && <p>{operation.official_note}</p>}
                            <details>
                              <summary>实现、来源范围与执行限制</summary>
                              <dl>
                                <dt>实现</dt>
                                <dd>
                                  {implementations[operation.implementation_kind || ''] || '目录登记实现'}
                                  {operation.method && (
                                    <small>{methods[operation.method] || '详见来源证据中的方法说明'}</small>
                                  )}
                                </dd>
                                <dt>适用范围</dt>
                                <dd>{scopes[operation.scope] || '尚未记录'}</dd>
                                <dt>官方依据</dt>
                                <dd>{officialStatuses[operation.official_support] || '尚未核实'}</dd>
                                <dt>本地执行</dt>
                                <dd>{execution[operation.local_execution] || '尚未确认'}</dd>
                              </dl>
                            </details>
                            {!!operation.evidence?.length && (
                              <details>
                                <summary>来源与证据（{operation.evidence.length}）</summary>
                                <ul>
                                  {operation.evidence.map((value, index) => (
                                    <li key={index}>{evidenceText(value)}</li>
                                  ))}
                                </ul>
                              </details>
                            )}
                            {operation.status !== 'user_deferred' &&
                              operation.entrypoint &&
                              entryKinds.has(operation.entrypoint.kind) && (
                                <button
                                  className="text-button"
                                  disabled={!supportedSchema}
                                  onClick={() =>
                                    onOpen({
                                      benchmark_id: task.benchmark_id,
                                      task_id: task.task_id,
                                      task_name: task.task_name,
                                      entrypoint: operation.entrypoint!,
                                    })
                                  }
                                >
                                  定位配置表单
                                  <ArrowRight size={13} />
                                </button>
                              )}
                          </div>
                        ))}
                      </section>
                    )
                  })}
                </div>
              </article>
            ))}
        </div>
        <details className="capability-overview">
          <summary>六基准原生方法支持状态</summary>
          {!!index.data?.scope_decisions?.length && (
            <div className="capability-scope">
              {index.data.scope_decisions.map((decision) => (
                <p key={decision.benchmark_id}>
                  <strong>
                    {decision.benchmark_id} / {decision.state === 'user_deferred' ? '用户暂缓' : '当前纳入范围'}
                  </strong>
                  {decision.decided_on && `（${decision.decided_on}）`}：{decision.reason}
                </p>
              ))}
            </div>
          )}
          {!!index.data?.native_methods?.length && (
            <section className="native-method-matrix" aria-label="六基准原生方法支持状态">
              <h3>官方提供、平台接入与当前验证</h3>
              <p>
                按锁定版本核实（{index.data.native_methods_reviewed_on || '日期待确认'}
                ），接入不等于验收通过。
              </p>
              <div className="native-benchmark-grid">
                {index.data.native_methods
                  .filter((item) => !benchmark || item.id === benchmark)
                  .map((item) => (
                    <article key={item.id}>
                      <h4>{item.id}</h4>
                      <p className="native-version">锁定版本：{item.version}</p>
                      {item.methods.map((method) => (
                        <div className="native-method-summary" key={method.route}>
                          <strong>{routes.find((route) => route.id === method.route)?.label}</strong>
                          <dl>
                            <dt>官方提供</dt>
                            <dd>{officialStatuses[method.official.status]}</dd>
                            <dt>平台接入</dt>
                            <dd>
                              {method.integrated_recipe_count
                                ? `${method.integrated_task_count} 个任务，${method.integrated_recipe_count} 项配方`
                                : '尚未接入'}
                            </dd>
                            <dt>当前验证</dt>
                            <dd>
                              {method.integrated_recipe_count === 0
                                ? '无接入项'
                                : ['stale', 'unknown'].includes(verification(method.verification_state))
                                  ? verificationLabels[verification(method.verification_state)]
                                  : `${method.verified_recipe_count} / ${method.integrated_recipe_count} 项通过`}
                            </dd>
                          </dl>
                          <p>{method.official.note}</p>
                          <details>
                            <summary>锁定来源与接入范围</summary>
                            <ul>
                              {method.official.evidence.map((source) => (
                                <li key={source.path}>
                                  <a href={source.url} target="_blank" rel="noreferrer">
                                    {source.path}
                                  </a>
                                  <small>SHA-256：{source.sha256}</small>
                                </li>
                              ))}
                            </ul>
                            {!!method.bindings.length && (
                              <ul>
                                {method.bindings.map((binding) => (
                                  <li key={binding.id}>
                                    {binding.task_id} /{' '}
                                    {Array.isArray(binding.robot_id) ? binding.robot_id.join(' + ') : binding.robot_id}{' '}
                                    / {binding.control_mode}
                                    <small>{verificationLabels[verification(binding.current_verification)]}</small>
                                  </li>
                                ))}
                              </ul>
                            )}
                          </details>
                        </div>
                      ))}
                    </article>
                  ))}
              </div>
            </section>
          )}
        </details>
        {!!index.data?.notes?.length && (
          <details className="capability-notes">
            <summary>目录范围与限制</summary>
            <ul>
              {index.data.notes.map((note, index) => (
                <li key={index}>{note}</li>
              ))}
            </ul>
          </details>
        )}
      </div>
    </section>
  )
}
