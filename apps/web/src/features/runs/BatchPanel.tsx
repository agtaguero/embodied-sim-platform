import { useEffect, useState } from 'react'
import { ArrowUpRight, Layers3, Square } from 'lucide-react'
import { api } from '../../shared/api'
import Pagination from '../../shared/Pagination'
import type { Batch, Benchmark, Run } from '../../shared/api'
import { number, isActive, Status } from './run-presentation'
import { workspaceHref } from '../../shared/workspace-navigation'

export function BatchPanel({
  benchmarks,
  refreshToken,
  initialBatch = '',
  onSelect,
  showNotice,
}: {
  benchmarks: Benchmark[]
  initialBatch?: string
  refreshToken: number
  onSelect: (run: Run) => void
  showNotice: (message: string, error?: boolean) => void
}) {
  const [items, setItems] = useState<Batch[]>([])
  const [selectedId, setSelectedId] = useState(initialBatch)
  const [detail, setDetail] = useState<Batch | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [refreshIndex, setRefreshIndex] = useState(0)
  const [page, setPage] = useState(1)
  const runCount = detail?.run_ids.length || 0
  const currentPage = Math.min(page, Math.max(1, Math.ceil(runCount / 10)))
  useEffect(() => {
    setPage(1)
  }, [selectedId])
  useEffect(() => {
    setPage(currentPage)
  }, [currentPage])
  useEffect(() => {
    let disposed = false,
      timer = 0
    const controller = new AbortController()
    const poll = async () => {
      try {
        const data = await api<{ items: Batch[] }>('/batches', { signal: controller.signal })
        if (disposed) return
        setItems(data.items)
        const id = data.items.some((item) => item.id === selectedId) ? selectedId : data.items[0]?.id || ''
        setSelectedId(id)
        if (id) {
          const value = await api<Batch>(`/batches/${encodeURIComponent(id)}`, { signal: controller.signal })
          if (!disposed) setDetail(value)
        } else setDetail(null)
        if (!disposed) setError('')
      } catch (failure) {
        if (!disposed) setError(failure instanceof Error ? failure.message : '批次暂时不可用')
      }
      if (!disposed) timer = window.setTimeout(() => void poll(), 3000)
    }
    void poll()
    return () => {
      disposed = true
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [selectedId, refreshToken, refreshIndex])
  const cancel = async () => {
    if (!detail || busy) return
    setBusy(true)
    try {
      setDetail(await api<Batch>(`/batches/${encodeURIComponent(detail.id)}/cancel`, { method: 'POST' }))
      setRefreshIndex((value) => value + 1)
      showNotice('已请求停止整套环境运行')
    } catch (failure) {
      showNotice(failure instanceof Error ? failure.message : '取消失败', true)
    } finally {
      setBusy(false)
    }
  }
  const chooseRun = async (id: string) => {
    try {
      onSelect(await api<Run>(`/runs/${encodeURIComponent(id)}`))
    } catch (failure) {
      showNotice(failure instanceof Error ? failure.message : '读取运行失败', true)
    }
  }
  const finished = detail
    ? (detail.finished_tasks ??
      detail.completed_tasks + detail.failed_tasks + detail.cancelled_tasks + (detail.deleted_tasks || 0))
    : 0
  return (
    <section className="section-panel batch-panel">
      <div className="section-heading">
        <h2>
          <Layers3 size={16} />
          整套检查 <span className="count-badge">{items.length}</span>
        </h2>
        <a className="text-button" href={workspaceHref('runs', 'batches', { action: 'new' })}>
          新建整套检查
        </a>
      </div>
      {error && (
        <div className="batch-error" role="alert">
          {error}
        </div>
      )}
      {!items.length ? (
        <div className="batch-empty">暂无检查批次</div>
      ) : (
        <div className="batch-body">
          <label className="field">
            运行批次
            <select
              value={selectedId}
              onChange={(event) => {
                setSelectedId(event.target.value)
                setDetail(null)
              }}
            >
              {items.map((item) => (
                <option key={item.id} value={item.id}>
                  {benchmarks.find((b) => b.id === item.benchmark_id)?.name || item.benchmark_id} /{' '}
                  {item.suite || '全部任务'} / {item.id.slice(-8)}
                </option>
              ))}
            </select>
          </label>
          {detail && detail.id === selectedId && (
            <>
              <div className="batch-status">
                {!isActive(detail) && !!detail.deleted_tasks ? (
                  <span className="badge status-cleaned">
                    <span className="status-dot" />
                    数据已清理
                  </span>
                ) : (
                  <Status status={detail.status} />
                )}
                <span>{detail.planned_tasks} 个计划任务</span>
                {isActive(detail) && (
                  <button className="text-button" disabled={busy} onClick={() => void cancel()}>
                    <Square size={13} />
                    {busy ? '正在停止…' : '停止整套运行'}
                  </button>
                )}
              </div>
              <div className="run-progress">
                <span>
                  已结束 {finished} / {detail.planned_tasks}
                </span>
                <div className="progress-track">
                  <div style={{ width: `${Math.min(100, (finished / Math.max(1, detail.planned_tasks)) * 100)}%` }} />
                </div>
              </div>
              <div className="batch-metrics">
                <span>
                  完成 <strong>{detail.completed_tasks}</strong>
                </span>
                <span>
                  失败 <strong>{detail.failed_tasks}</strong>
                </span>
                <span>
                  取消 <strong>{detail.cancelled_tasks}</strong>
                </span>
                {!!detail.deleted_tasks && (
                  <span>
                    已删除 <strong>{detail.deleted_tasks}</strong>
                  </span>
                )}
                <span>
                  结果覆盖率 <strong>{number(detail.coverage * 100)}%</strong>
                </span>
                <span>
                  环境检查原生成功率{' '}
                  <strong>
                    {typeof detail.environment_success_rate === 'number'
                      ? `${number(detail.environment_success_rate * 100)}%`
                      : '未生成'}
                  </strong>
                </span>
              </div>
              <p className="batch-note">
                全部任务成功执行且每回合都有原生成功标记后才生成汇总成功率。环境检查统计不作为模型成绩。选择任务可查看详情。
              </p>
              {!!detail.deleted_tasks && (
                <p className="deleted-runs-note">
                  已删除 {detail.deleted_tasks} 项运行数据，批次结果不完整，不生成汇总成功率。
                </p>
              )}
              {!runCount && <p className="batch-note">本批次运行数据已全部删除。</p>}
              <div className="batch-run-list">
                {detail.run_ids.slice((currentPage - 1) * 10, currentPage * 10).map((id) => {
                  const run = detail.runs?.find((item) => item.id === id)
                  return (
                    <button key={id} onClick={() => void chooseRun(id)}>
                      <span>{run?.task_id || id}</span>
                      {run && <Status status={run.status} />}
                      <ArrowUpRight size={14} />
                    </button>
                  )
                })}
              </div>
              {runCount > 0 && <Pagination page={currentPage} total={runCount} pageSize={10} onPageChange={setPage} />}
            </>
          )}
        </div>
      )}
    </section>
  )
}
