import { useEffect, useEffectEvent, useState } from 'react'
import { usePolledResource } from '../../shared/usePolledResource'
import Pagination from '../../shared/Pagination'
import { useWorkspaceRoute, workspaceHref, navigateWorkspace } from '../../shared/workspace-navigation'
import { dataReturnParams } from '../data/data-workspace-state'
import { shown } from '../../shared/display'

type Kind = 'generation' | 'batch'
type Row = {
  id: string
  kind: Kind
  name: string
  status: string
  created_at: string
  quantity: string
  outputs: { dataset_id?: string; version_id?: string }[]
  archived?: boolean
}
type Page<T> = { items: T[]; total: number; page: number; pages: number; page_size: number }
type Generation = {
  kind: 'generation'
  id: string
  recipe_id: string
  status: string
  created_at: string
  accepted_episodes: number
  requested_episodes: number
  dataset_id?: string
}
type Batch = {
  kind: 'batch'
  id: string
  name: string
  status: string
  created_at: string
  archived: boolean
  units: { unit: string; target: number; produced: number }[]
  outputs: { dataset_id?: string; asset_version_id?: string }[]
}
const kinds: Kind[] = ['generation', 'batch']
const kindLabels: Record<string, string> = { all: '全部任务', generation: '配方生成', batch: '生成批次' }
const statusLabels: Record<string, string> = {
  queued: '排队中',
  running: '生成中',
  succeeded: '已完成',
  partial: '部分完成',
  failed: '失败',
  cancelled: '已取消',
  interrupted: '已中断',
  READY: '已冻结，待启动',
  RUNNING: '执行中',
  CANCELLING: '停止清理中',
  CANCELLED: '已停止',
  COMPLETE: '目标已完成',
  PARTIAL: '部分完成',
  BUDGET_EXHAUSTED: '预算耗尽',
  BLOCKED: '需处理',
}
const unitLabels: Record<string, string> = {
  successful_demonstrations: '成功示范',
  complete_rollouts: '完整模型回合',
  replayed_episodes: '重放轨迹',
}
const filterLabels: Record<string, string> = {
  running: '运行中',
  failed: '失败',
  queued: '排队中',
  ready: '待启动',
  partial: '部分完成',
  succeeded: '已完成',
  cancelling: '停止清理中',
  cancelled: '已取消',
  interrupted: '已中断',
  blocked: '需处理',
  budget_exhausted: '预算耗尽',
}
const active = (page: Page<Generation | Batch>) =>
  page.items.some((row) => ['queued', 'running', 'RUNNING', 'CANCELLING'].includes(row.status))

function present(item: Generation | Batch): Row {
  if (item.kind === 'generation')
    return {
      ...item,
      name: item.recipe_id,
      quantity: `${item.accepted_episodes || 0} / ${item.requested_episodes} 合格轨迹`,
      outputs: item.dataset_id ? [{ dataset_id: item.dataset_id }] : [],
    }
  return {
    ...item,
    quantity: item.units
      .map((unit) => `${unit.produced} / ${unit.target} ${unitLabels[unit.unit] || unit.unit}`)
      .join('；'),
    outputs: item.outputs.map((output) => ({ dataset_id: output.dataset_id, version_id: output.asset_version_id })),
  }
}

export default function GenerationTasksPanel({ refreshToken = 0 }: { refreshToken?: number }) {
  const route = useWorkspaceRoute(),
    requestedKind = route.params.get('kind') || 'all'
  const kind = kinds.includes(requestedKind as Kind) ? (requestedKind as Kind) : 'all'
  const query = route.params.get('q') || ''
  const status = route.params.get('status') || ''
  const archiveParam = route.params.get('archived')
  const archived = kind !== 'generation' && (archiveParam === 'true' || archiveParam === 'false') ? archiveParam : ''
  const [search, setSearch] = useState(query)
  useEffect(() => {
    setSearch(query)
  }, [query])
  const changeFilters = (value: string, nextStatus: string, nextArchived = archived) => {
    navigateWorkspace(
      'data',
      'tasks',
      {
        ...Object.fromEntries(route.params),
        q: value || undefined,
        status: nextStatus || undefined,
        archived: nextArchived || undefined,
        list_page: '1',
      },
      true,
    )
  }
  const applySearch = useEffectEvent(() => changeFilters(search, status))
  useEffect(() => {
    if (search === query) return
    const timer = window.setTimeout(() => applySearch(), 250)
    return () => window.clearTimeout(timer)
  }, [query, search])
  const requestedPage = Math.max(1, Math.trunc(Number(route.params.get('list_page'))) || 1)
  const pageSize = 20
  const params = new URLSearchParams({ kind, q: query, page: String(requestedPage), page_size: String(pageSize) })
  if (status) params.set('status', status)
  if (archived) params.set('archived', archived)
  const { data, loading, error, refresh } = usePolledResource<Page<Generation | Batch>>(`/generation-tasks?${params}`, {
    refreshToken,
    intervalMs: 10000,
    pollWhile: active,
  })
  const rows = data?.items.map(present) || []
  const page = data?.page || requestedPage
  const href = (item: Row) =>
    workspaceHref('data', 'tasks', {
      ...Object.fromEntries(route.params),
      ...dataReturnParams(route),
      kind: item.kind,
      ...(item.kind === 'generation' ? { job_id: item.id } : { batch_id: item.id }),
    })
  return (
    <section className="section-panel generation-section" aria-label="统一生成任务">
      <div className="section-heading">
        <h2 className="sr-only">生成任务</h2>
        <nav className="generation-view-tabs" aria-label="生成任务类型">
          {['all', ...kinds].map((value) => (
            <a
              key={value}
              className={kind === value ? 'is-active' : ''}
              aria-current={kind === value ? 'page' : undefined}
              href={workspaceHref('data', 'tasks', {
                ...Object.fromEntries(route.params),
                kind: value,
                archived: value === 'generation' ? undefined : archived || undefined,
                q: search || undefined,
                list_page: undefined,
              })}
            >
              {kindLabels[value]}
            </a>
          ))}
        </nav>
        <div className="generation-actions">
          <input
            className="generation-task-search"
            placeholder="搜索名称或 ID"
            aria-label="搜索生成任务"
            type="search"
            maxLength={200}
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.nativeEvent.isComposing)
                changeFilters(event.currentTarget.value, status)
            }}
          />
          <select aria-label="任务状态" value={status} onChange={(event) => changeFilters(search, event.target.value)}>
            <option value="">全部状态</option>
            {Object.entries(filterLabels).map(([value, label]) => (
              <option key={value} value={value}>
                {label}
              </option>
            ))}
          </select>
          {kind !== 'generation' && (
            <select
              aria-label="归档范围"
              value={archived}
              onChange={(event) => changeFilters(search, status, event.target.value)}
            >
              <option value="">全部归档状态</option>
              <option value="false">未归档</option>
              <option value="true">已归档批次</option>
            </select>
          )}
          <a className="button primary" href={workspaceHref('data', 'create')}>
            新建生成
          </a>
        </div>
      </div>
      <div className="generation-body">
        {requestedKind === 'model' && <p role="alert">模型采集已退役，已有 rollout 保留在数据集中。</p>}
        {loading && <p role="status">正在读取任务记录…</p>}
        {error && (
          <p role="alert" className="generation-error">
            生成任务读取失败：{error}。
            <button className="text-button" onClick={() => void refresh()}>
              重试
            </button>
          </p>
        )}
        <div className="generation-table-scroll">
          <table className="generation-table generation-task-list">
            <thead>
              <tr>
                <th>任务与类型</th>
                <th>状态</th>
                <th>产量 / 目标</th>
                <th>创建时间</th>
                <th>产物</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((item) => (
                <tr key={`${item.kind}:${item.id}`}>
                  <td>
                    <a className="generation-task" href={href(item)}>
                      {shown(item.name)}
                      <small>
                        {kindLabels[item.kind]} / {item.id}
                      </small>
                    </a>
                  </td>
                  <td data-label="状态">
                    {statusLabels[item.status] || item.status}
                    {item.archived && <small>，已归档</small>}
                  </td>
                  <td data-label="产量 / 目标">{item.quantity || '—'}</td>
                  <td data-label="创建时间">{new Date(item.created_at).toLocaleString('zh-CN')}</td>
                  <td data-label="产物">
                    {item.outputs.length === 1 ? (
                      <a
                        className="text-button"
                        href={workspaceHref('data', 'datasets', { ...dataReturnParams(route), ...item.outputs[0] })}
                      >
                        查看发布数据
                      </a>
                    ) : item.outputs.length ? (
                      <a className="text-button" href={href(item)}>
                        {item.outputs.length} 项产物
                      </a>
                    ) : (
                      '尚无发布产物'
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!loading && !rows.length && !error && <p className="generation-empty">没有匹配的生成任务。</p>}
        <Pagination
          page={page}
          total={data?.total || 0}
          pageSize={pageSize}
          onPageChange={(value) =>
            navigateWorkspace('data', 'tasks', { ...Object.fromEntries(route.params), list_page: String(value) })
          }
        />
      </div>
    </section>
  )
}
