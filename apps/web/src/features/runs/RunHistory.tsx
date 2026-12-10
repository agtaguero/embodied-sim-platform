import { useEffect, useState } from 'react'
import { LoaderCircle, Search, Workflow } from 'lucide-react'
import { api } from '../../shared/api'
import Pagination from '../../shared/Pagination'
import { navigateWorkspace, runHistoryFilters, useWorkspaceRoute } from '../../shared/workspace-navigation'
import type { Benchmark, CheckBatchRecord, Run, RunPage } from '../../shared/api'
import { statusLabels } from './run-presentation'
import { Empty } from '../../shared/EmptyState'
import { SearchInput } from '../../shared/SearchInput'
import { RunTable } from './RunTable'

export function RunHistory({
  benchmarks,
  selectedId,
  onSelect,
  onDelete,
  refreshToken,
}: {
  benchmarks: Benchmark[]
  selectedId?: string
  onSelect: (run: Run) => void
  onDelete: (run: Run) => void
  refreshToken: number
}) {
  const { params } = useWorkspaceRoute()
  const requestedPage = Number(params.get('page'))
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 0 ? requestedPage : 1
  const requestedSize = Number(params.get('page_size'))
  const pageSize = [10, 20, 50].includes(requestedSize) ? requestedSize : 10
  const requestedStatus = params.get('status') || 'all'
  const status = Object.hasOwn(statusLabels, requestedStatus) ? requestedStatus : 'all'
  const query = params.get('query') || ''
  const update = (patch: Record<string, string | undefined>) =>
    navigateWorkspace(
      'runs',
      'history',
      {
        ...runHistoryFilters(params),
        ...patch,
      },
      true,
    )
  const [data, setData] = useState<RunPage<Run | CheckBatchRecord> | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let disposed = false,
      timer = 0
    const controller = new AbortController()
    setData(null)
    setError('')
    const poll = async () => {
      try {
        const search = new URLSearchParams({
          page: String(page),
          page_size: String(pageSize),
          status,
          query,
          group_batches: 'true',
        })
        const result = await api<RunPage<Run | CheckBatchRecord>>(`/runs?${search}`, { signal: controller.signal })
        if (disposed) return
        setData(result)
        setError('')
        if (result.page !== page)
          navigateWorkspace('runs', 'history', { ...runHistoryFilters(params), page: String(result.page) }, true)
      } catch (failure) {
        if (!disposed) setError(failure instanceof Error ? failure.message : '运行记录暂时不可用')
      }
      if (!disposed) timer = window.setTimeout(() => void poll(), 5000)
    }
    void poll()
    return () => {
      disposed = true
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [params, page, pageSize, status, query, refreshToken, retry])
  return (
    <section className="section-panel run-history" aria-label="运行记录列表">
      <div className="section-heading runs-heading">
        <h2>全部记录 {data && <span className="count-badge">{data.total}</span>}</h2>
        <div className="table-filters">
          <label className="sr-only" htmlFor="run-status-filter">
            按运行状态筛选
          </label>
          <select
            id="run-status-filter"
            value={status}
            onChange={(event) => {
              update({ status: event.target.value === 'all' ? undefined : event.target.value, page: undefined })
            }}
          >
            <option value="all">全部状态</option>
            {Object.entries(statusLabels).map(([value, name]) => (
              <option key={value} value={value}>
                {name}
              </option>
            ))}
          </select>
          <SearchInput
            value={query}
            onChange={(value) => {
              update({ query: value || undefined, page: undefined })
            }}
            placeholder="搜索基准、套件、任务或运行…"
          />
        </div>
      </div>
      {error && (
        <div className="batch-error" role="alert">
          {error}
          <button className="text-button" onClick={() => setRetry((value) => value + 1)}>
            重试
          </button>
        </div>
      )}
      {!data && !error && (
        <div className="history-loading" role="status">
          <LoaderCircle size={16} className="spin" />
          正在加载运行记录…
        </div>
      )}
      {data && (
        <>
          {data.items.length ? (
            <RunTable
              runs={data.items}
              benchmarks={benchmarks}
              selectedId={selectedId}
              onSelect={onSelect}
              onDelete={onDelete}
              filters={runHistoryFilters(params)}
            />
          ) : status !== 'all' || query.trim() ? (
            <Empty icon={Search} title="没有匹配的运行记录" />
          ) : (
            <Empty icon={Workflow} title="还没有运行记录" />
          )}
          <Pagination
            page={data.page}
            total={data.total}
            pageSize={pageSize}
            onPageChange={(next) => update({ page: next === 1 ? undefined : String(next) })}
            onPageSizeChange={(size) => {
              update({ page_size: size === 10 ? undefined : String(size), page: undefined })
            }}
          />
        </>
      )}
    </section>
  )
}
