import { useEffect, useState } from 'react'
import { api } from '../../shared/api'
import Pagination from '../../shared/Pagination'
import { useWorkspaceRoute, workspaceHref, navigateWorkspace } from '../../shared/workspace-navigation'
import { dataReturnParams } from '../data/data-workspace-state'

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
type Source = { items: Row[]; loading: boolean; error: string }
type Page<T> = { items: T[]; total: number; page: number; pages: number; page_size: number }
type Generation = {
  id: string
  recipe_id: string
  status: string
  created_at: string
  accepted_episodes: number
  requested_episodes: number
  dataset_id?: string
}
type Batch = {
  id: string
  name: string
  status: string
  created_at: string
  archived: boolean
  totals: { by_unit: { unit: string; target: number; produced: number }[] }
  members: { outputs: { dataset_id?: string; asset_version_id?: string }[] }[]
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
const active = (row: Row) => ['queued', 'running', 'RUNNING', 'CANCELLING'].includes(row.status)
const emptySource = (): Source => ({ items: [], loading: true, error: '' })

/** Traversal is bounded and rejects shifting/incomplete snapshots instead of
 * presenting a first page or partially read source as its full history. */
export async function loadAllTaskPages<T extends { id: string }>(path: string, signal: AbortSignal): Promise<T[]> {
  const rows: T[] = [],
    ids = new Set<string>()
  let total = -1,
    pages = 1
  for (let page = 1; page <= pages; page++) {
    if (signal.aborted) throw new Error('读取已取消')
    const result = await api<Page<T>>(`${path}?page=${page}&page_size=100`, { signal })
    if (signal.aborted) throw new Error('读取已取消')
    if (
      result.page !== page ||
      result.page_size !== 100 ||
      !Number.isSafeInteger(result.total) ||
      result.total < 0 ||
      result.pages !== Math.max(1, Math.ceil(result.total / 100)) ||
      result.pages > 200 ||
      (total >= 0 && total !== result.total)
    )
      throw new Error('任务分页总数已变化或超出读取范围，请刷新重试')
    total = result.total
    pages = result.pages
    for (const row of result.items) {
      if (ids.has(row.id)) throw new Error('任务分页发生变化，请刷新重试')
      ids.add(row.id)
      rows.push(row)
    }
  }
  if (rows.length !== total) throw new Error('任务列表尚未完整读取，请刷新重试')
  return rows
}
async function loadSource(kind: Kind, signal: AbortSignal): Promise<Row[]> {
  if (kind === 'generation') {
    const value = await api<{ items: Generation[] }>('/generations', { signal })
    return value.items.map((item) => ({
      ...item,
      kind,
      name: item.recipe_id,
      quantity: `${item.accepted_episodes || 0} / ${item.requested_episodes} 合格轨迹`,
      outputs: item.dataset_id ? [{ dataset_id: item.dataset_id }] : [],
    }))
  }
  return (await loadAllTaskPages<Batch>('/generation-batches', signal)).map((item) => ({
    ...item,
    kind,
    quantity: item.totals.by_unit
      .map((unit) => `${unit.produced} / ${unit.target} ${unitLabels[unit.unit] || unit.unit}`)
      .join('；'),
    outputs: item.members.flatMap((member) =>
      member.outputs.map((output) => ({ dataset_id: output.dataset_id, version_id: output.asset_version_id })),
    ),
  }))
}

export default function GenerationTasksPanel({ refreshToken = 0 }: { refreshToken?: number }) {
  const route = useWorkspaceRoute(),
    requestedKind = route.params.get('kind') || 'all'
  const kind = kinds.includes(requestedKind as Kind) ? (requestedKind as Kind) : 'all'
  const [sources, setSources] = useState<Record<Kind, Source>>({ generation: emptySource(), batch: emptySource() })
  const [revision, setRevision] = useState(0)
  const query = route.params.get('q') || ''
  const requestedPage = Math.max(1, Math.trunc(Number(route.params.get('list_page'))) || 1),
    pageSize = 20
  useEffect(() => {
    const controller = new AbortController()
    let timer = 0
    const selectedKinds = kind === 'all' ? kinds : [kind]
    setSources({ generation: emptySource(), batch: emptySource() })
    const load = async () => {
      let hasActive = false
      await Promise.all(
        selectedKinds.map(async (source) => {
          try {
            const items = await loadSource(source, controller.signal)
            if (controller.signal.aborted) return
            hasActive ||= items.some(active)
            setSources((previous) => ({ ...previous, [source]: { items, loading: false, error: '' } }))
          } catch (error) {
            if (!controller.signal.aborted)
              setSources((previous) => ({
                ...previous,
                [source]: { items: [], loading: false, error: error instanceof Error ? error.message : '请求失败' },
              }))
          }
        }),
      )
      if (!controller.signal.aborted && hasActive) timer = window.setTimeout(() => void load(), 10000)
    }
    void load()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [refreshToken, revision, kind])
  const selectedKinds = kind === 'all' ? kinds : [kind]
  const allRows = selectedKinds.flatMap((source) => sources[source].items)
  const rows = allRows
    .filter((item) => `${item.name} ${item.id}`.toLowerCase().includes(query.trim().toLowerCase()))
    .sort((a, b) => b.created_at.localeCompare(a.created_at) || b.id.localeCompare(a.id))
  const page = Math.min(requestedPage, Math.max(1, Math.ceil(rows.length / pageSize)))
  const loading = selectedKinds.some((source) => sources[source].loading),
    errors = selectedKinds.filter((source) => sources[source].error)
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
        <div>
          <h2>生成任务</h2>
          <p>按类型查看原生生成和批次记录。批次与其成员分别保留，不合并计量单位。</p>
        </div>
        <div className="generation-actions">
          <button className="text-button" onClick={() => setRevision((value) => value + 1)}>
            刷新任务
          </button>
          <a className="button secondary" href={workspaceHref('data', 'create')}>
            新建生成
          </a>
        </div>
      </div>
      <div className="generation-body">
        {requestedKind === 'model' && (
          <p role="alert">模型采集已退役。已有 rollout 保留在数据集中；以下列出当前原生生成任务。</p>
        )}
        <nav className="generation-view-tabs" aria-label="生成任务类型">
          {['all', ...kinds].map((value) => (
            <a
              key={value}
              className={kind === value ? 'is-active' : ''}
              aria-current={kind === value ? 'page' : undefined}
              href={workspaceHref('data', 'tasks', { kind: value })}
            >
              {kindLabels[value]}
            </a>
          ))}
        </nav>
        <label className="generation-task-search">
          搜索任务名称或 ID
          <input
            aria-label="搜索生成任务"
            value={query}
            onChange={(event) =>
              navigateWorkspace(
                'data',
                'tasks',
                { ...Object.fromEntries(route.params), q: event.target.value || undefined, list_page: '1' },
                true,
              )
            }
          />
        </label>
        {loading && <p role="status">正在读取任务记录及分页…</p>}
        {errors.map((source) => (
          <p key={source} role="alert" className="generation-error">
            {kindLabels[source]}读取失败：{sources[source].error}。该类型未计入当前列表。
            <button className="text-button" onClick={() => setRevision((value) => value + 1)}>
              重试
            </button>
          </p>
        ))}
        {!loading && (
          <p>
            {errors.length ? '已读取类型' : '当前范围'}共 {allRows.length} 条记录{query && `，匹配 ${rows.length} 条`}。
          </p>
        )}
        <div className="generation-table-scroll">
          <table className="generation-table">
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
              {rows.slice((page - 1) * pageSize, page * pageSize).map((item) => (
                <tr key={`${item.kind}:${item.id}`}>
                  <td>
                    <a className="generation-task" href={href(item)}>
                      {item.name}
                      <small>
                        {kindLabels[item.kind]} · {item.id}
                      </small>
                    </a>
                  </td>
                  <td>
                    {statusLabels[item.status] || item.status}
                    {item.archived && <small> · 已归档</small>}
                  </td>
                  <td>{item.quantity || '—'}</td>
                  <td>{new Date(item.created_at).toLocaleString('zh-CN')}</td>
                  <td>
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
        {!loading && !rows.length && !errors.length && <p className="generation-empty">没有匹配的生成任务。</p>}
        <Pagination
          page={page}
          total={rows.length}
          pageSize={pageSize}
          onPageChange={(value) =>
            navigateWorkspace('data', 'tasks', { ...Object.fromEntries(route.params), list_page: String(value) })
          }
        />
      </div>
    </section>
  )
}
