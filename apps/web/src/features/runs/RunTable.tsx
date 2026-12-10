import { ArrowUpRight, Trash2, Workflow } from 'lucide-react'
import type { Benchmark, CheckBatchRecord, Run } from '../../shared/api'
import { formatTime, isModelEvaluation, completedCount, isActive, Status } from './run-presentation'
import { workspaceHref } from '../../shared/workspace-navigation'
import { Empty } from '../../shared/EmptyState'

export function RunTable({
  runs,
  benchmarks,
  selectedId,
  onSelect,
  onDelete,
  filters = {},
}: {
  runs: (Run | CheckBatchRecord)[]
  benchmarks: Benchmark[]
  selectedId?: string
  onSelect: (run: Run) => void
  onDelete?: (run: Run) => void
  filters?: Record<string, string>
}) {
  if (!runs.length) return <Empty icon={Workflow} title="还没有运行记录" />
  return (
    <div className="table-scroll">
      <table className="run-table">
        <thead>
          <tr>
            <th>任务 / 运行</th>
            <th>状态</th>
            <th>进度</th>
            <th>创建时间</th>
            <th aria-label="操作" />
          </tr>
        </thead>
        <tbody>
          {runs.map((run) =>
            run.record_kind === 'batch' ? (
              <tr key={'batch/' + run.id}>
                <td>
                  <a className="run-name" href={workspaceHref('runs', 'history', { ...filters, batch: run.id })}>
                    {benchmarks.find((b) => b.id === run.benchmark_id)?.name || run.benchmark_id}
                    <small>
                      整套检查 / {run.suite || '全部任务'} <span> / {run.id.slice(-8)}</span>
                    </small>
                  </a>
                </td>
                <td>
                  {run.deleted_tasks && !isActive(run) ? (
                    <span className="badge status-cleaned">数据已清理</span>
                  ) : (
                    <Status status={run.status} />
                  )}
                </td>
                <td className="mono">
                  已结束 {run.finished_tasks} / {run.planned_tasks} <small> · 失败 {run.failed_tasks}</small>
                </td>
                <td className="table-time">{formatTime(run.created_at)}</td>
                <td>
                  <a
                    className="icon-button"
                    aria-label={'查看整套检查 ' + run.id}
                    href={workspaceHref('runs', 'history', { ...filters, batch: run.id })}
                  >
                    <ArrowUpRight size={16} />
                  </a>
                </td>
              </tr>
            ) : (
              <tr key={run.id} className={selectedId === run.id ? 'selected-row' : ''}>
                <td>
                  <button className="run-name" onClick={() => onSelect(run)}>
                    {benchmarks.find((b) => b.id === run.benchmark_id)?.name || run.benchmark_id}
                    <small>
                      {run.check_batch_id ? '整套检查子任务' : isModelEvaluation(run) ? '模型评测' : '环境检查'} /{' '}
                      {run.task_id} <span> / {run.id.slice(-8)}</span>
                    </small>
                  </button>
                </td>
                <td>
                  <Status status={run.status} />
                </td>
                <td className="mono">
                  {completedCount(run)}
                  <span className="muted"> / {run.episodes} 回合</span>
                  {(isActive(run) || run.native_attempt_path) && (
                    <progress
                      className="run-list-progress"
                      aria-label={`运行 ${run.id} 回合进度`}
                      max={run.episodes}
                      value={completedCount(run)}
                    />
                  )}
                </td>
                <td className="table-time">{formatTime(run.created_at)}</td>
                <td>
                  <div className="run-row-actions">
                    <button className="icon-button" aria-label={`查看运行 ${run.id}`} onClick={() => onSelect(run)}>
                      <ArrowUpRight size={16} />
                    </button>
                    {onDelete && (
                      <button
                        className="icon-button delete-run-button"
                        disabled={isActive(run)}
                        title={isActive(run) ? '运行结束后可删除' : '删除运行及本地数据'}
                        aria-label={`删除运行 ${run.id}`}
                        onClick={() => onDelete(run)}
                      >
                        <Trash2 size={16} />
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            ),
          )}
        </tbody>
      </table>
    </div>
  )
}
