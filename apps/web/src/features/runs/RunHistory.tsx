import { useEffect, useState } from 'react'
import { LoaderCircle, Search, Workflow } from 'lucide-react'
import { api } from '../../shared/api'
import Pagination from '../../shared/Pagination'
import type { Benchmark, Run, RunPage } from '../../shared/api'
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
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(10)
  const [status, setStatus] = useState('all')
  const [query, setQuery] = useState('')
  const [data, setData] = useState<RunPage | null>(null)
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
        const params = new URLSearchParams({ page: String(page), page_size: String(pageSize), status, query })
        const result = await api<RunPage>(`/runs?${params}`, { signal: controller.signal })
        if (disposed) return
        setData(result)
        setError('')
        if (result.page !== page) setPage(result.page)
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
  }, [page, pageSize, status, query, refreshToken, retry])
  return (
    <section className="section-panel run-history" aria-label="运行记录列表">
      <div className="section-heading runs-heading">
        <div>
          <h2>运行记录 {data && <span className="count-badge">{data.total}</span>}</h2>
          <p>按创建时间倒序排列；删除已结束的运行会同时清理本地数据。</p>
        </div>
        <div className="table-filters">
          <label className="sr-only" htmlFor="run-status-filter">
            按运行状态筛选
          </label>
          <select
            id="run-status-filter"
            value={status}
            onChange={(event) => {
              setStatus(event.target.value)
              setPage(1)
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
              setQuery(value)
              setPage(1)
            }}
            placeholder="搜索运行 / 任务…"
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
          <LoaderCircle size={18} className="spin" />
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
            />
          ) : status !== 'all' || query.trim() ? (
            <Empty
              icon={Search}
              title="没有匹配的运行记录"
              text="尝试其他关键词或运行状态。搜索范围包含全部历史记录。"
            />
          ) : (
            <Empty
              icon={Workflow}
              title="还没有运行记录"
              text="创建环境检查或模型评测后，可在这里查看和管理运行数据。"
            />
          )}
          <Pagination
            page={data.page}
            total={data.total}
            pageSize={pageSize}
            onPageChange={setPage}
            onPageSizeChange={(size) => {
              setPageSize(size)
              setPage(1)
            }}
          />
        </>
      )}
    </section>
  )
}
