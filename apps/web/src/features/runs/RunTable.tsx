import { ArrowUpRight, Trash2, Workflow } from 'lucide-react'
import type { Benchmark, Run } from '../../shared/api'
import { formatTime, isModelEvaluation, completedCount, isActive, Status } from './run-presentation'
import { Empty } from '../../shared/EmptyState'

export function RunTable({
  runs,
  benchmarks,
  selectedId,
  onSelect,
  onDelete,
}: {
  runs: Run[]
  benchmarks: Benchmark[]
  selectedId?: string
  onSelect: (run: Run) => void
  onDelete?: (run: Run) => void
}) {
  if (!runs.length)
    return (
      <Empty
        icon={Workflow}
        title="还没有运行记录"
        text="选择一个已就绪的 Benchmark，创建环境检查，或到模型中心发起固定协议评测。"
      />
    )
  return (
    <div className="table-scroll">
      <table className="run-table">
        <thead>
          <tr>
            <th>任务 / 运行</th>
            <th>状态</th>
            <th>回合</th>
            <th>创建时间</th>
            <th aria-label="操作" />
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.id} className={selectedId === run.id ? 'selected-row' : ''}>
              <td>
                <button className="run-name" onClick={() => onSelect(run)}>
                  {benchmarks.find((b) => b.id === run.benchmark_id)?.name || run.benchmark_id}
                  <small>
                    {isModelEvaluation(run) ? '模型评测' : '环境检查'} · {run.task_id} <span>· {run.id.slice(-8)}</span>
                  </small>
                </button>
              </td>
              <td>
                <Status status={run.status} />
              </td>
              <td className="mono">
                {run.source_kind === 'robocasa_native_stream' && run.result?.cursor == null ? '—' : completedCount(run)}
                <span className="muted"> / {run.episodes}</span>
              </td>
              <td className="table-time">{formatTime(run.created_at)}</td>
              <td>
                <div className="run-row-actions">
                  <button className="icon-button" aria-label={`查看运行 ${run.id}`} onClick={() => onSelect(run)}>
                    <ArrowUpRight size={17} />
                  </button>
                  {onDelete && (
                    <button
                      className="icon-button delete-run-button"
                      disabled={isActive(run)}
                      title={isActive(run) ? '运行结束后可删除' : '删除运行及本地数据'}
                      aria-label={`删除运行 ${run.id}`}
                      onClick={() => onDelete(run)}
                    >
                      <Trash2 size={15} />
                    </button>
                  )}
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
