import { useState } from 'react'
import { ArrowUpRight, Layers3, Square } from 'lucide-react'
import { api, type Batch, type Benchmark } from '../../shared/api'
import Pagination from '../../shared/Pagination'
import { usePolledResource } from '../../shared/usePolledResource'
import { workspaceHref } from '../../shared/workspace-navigation'
import { number, isActive, Status } from './run-presentation'

export function BatchPanel({
  batchId,
  benchmarks,
  refreshToken,
  showNotice,
  filters = {},
}: {
  batchId: string
  filters?: Record<string, string>
  benchmarks: Benchmark[]
  refreshToken: number
  showNotice: (message: string, error?: boolean) => void
}) {
  const path = '/batches/' + encodeURIComponent(batchId)
  const {
    data: detail,
    loading,
    error,
    setData,
    refresh,
  } = usePolledResource<Batch>(path, {
    intervalMs: 3000,
    refreshToken,
    pollWhile: isActive,
  })
  const [busy, setBusy] = useState(false)
  const [page, setPage] = useState(1)

  const cancel = async () => {
    if (!detail || !isActive(detail) || busy) return
    setBusy(true)
    try {
      setData(await api<Batch>(path + '/cancel', { method: 'POST' }))
      await refresh()
      showNotice('已请求停止整套检查')
    } catch (failure) {
      showNotice(failure instanceof Error ? failure.message : '停止检查失败', true)
    } finally {
      setBusy(false)
    }
  }

  const byId = new Map(detail?.runs?.map((run) => [run.id, run]))
  const members = (detail?.run_ids ?? []).map((id) => ({ id, run: byId.get(id) }))
  members.sort((a, b) => Number(b.run?.status === 'failed') - Number(a.run?.status === 'failed'))
  const currentPage = Math.min(page, Math.max(1, Math.ceil(members.length / 10)))
  const finished = detail
    ? (detail.finished_tasks ??
      detail.completed_tasks + detail.failed_tasks + detail.cancelled_tasks + (detail.deleted_tasks || 0))
    : 0

  return (
    <section className="section-panel batch-panel" aria-label="整套检查详情">
      <div className="section-heading">
        <h2>
          <Layers3 size={16} />
          整套检查
        </h2>
        {detail && isActive(detail) && (
          <button className="text-button" disabled={busy} onClick={() => void cancel()}>
            <Square size={13} />
            {busy ? '正在停止…' : '停止整套检查'}
          </button>
        )}
      </div>
      {loading && !detail && (
        <p className="batch-note" role="status">
          正在读取整套检查…
        </p>
      )}
      {error && (
        <div className="batch-error" role="alert">
          {error}{' '}
          <button className="text-button" onClick={() => void refresh()}>
            重新读取
          </button>
        </div>
      )}
      {detail && (
        <div className="batch-body">
          <div className="batch-status">
            <strong>
              {benchmarks.find((b) => b.id === detail.benchmark_id)?.name || detail.benchmark_id} /{' '}
              {detail.suite || '全部任务'}
            </strong>
            {!isActive(detail) && !!detail.deleted_tasks ? (
              <span className="badge status-cleaned">数据已清理</span>
            ) : (
              <Status status={detail.status} />
            )}
          </div>
          <div className="run-progress">
            <span>
              已结束 {finished} / {detail.planned_tasks}
            </span>
            <div className="progress-track">
              <div style={{ width: Math.min(100, (finished / Math.max(1, detail.planned_tasks)) * 100) + '%' }} />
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
            {typeof detail.environment_success_rate === 'number' && (
              <span>
                环境检查原生成功率 <strong>{number(detail.environment_success_rate * 100)}%</strong>
              </span>
            )}
          </div>
          {!!detail.deleted_tasks && (
            <p className="deleted-runs-note">已清理 {detail.deleted_tasks} 项运行数据，覆盖率按原计划计算。</p>
          )}
          {members.length ? (
            <>
              <div className="batch-run-list">
                {members.slice((currentPage - 1) * 10, currentPage * 10).map(({ id, run }) => (
                  <a
                    key={id}
                    href={workspaceHref('runs', 'history', { ...filters, batch: batchId, run: id, tab: 'logs' })}
                    aria-label={'查看 ' + (run?.task_id || id) + ' 的运行日志'}
                  >
                    <span>{run?.task_id || id}</span>
                    {run && <Status status={run.status} />}
                    <ArrowUpRight size={14} />
                  </a>
                ))}
              </div>
              <Pagination page={currentPage} total={members.length} pageSize={10} onPageChange={setPage} />
            </>
          ) : (
            <p className="batch-note">本次检查的运行数据已全部清理。</p>
          )}
        </div>
      )}
    </section>
  )
}
