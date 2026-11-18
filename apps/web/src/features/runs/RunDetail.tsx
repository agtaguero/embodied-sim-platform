import { useEffect, useState } from 'react'
import { Activity, ArrowDownToLine, ChevronRight, Database, Square, Terminal, Trash2, X, XCircle } from 'lucide-react'
import RunMedia from './RunMedia'
import type { Benchmark, LogLine, Run } from '../../shared/api'
import { formatTime, isModelEvaluation, completedCount, isActive, Status } from './run-presentation'
import { EpisodeOverview, Results } from './Results'
import { Trajectory } from './Trajectory'

export function RunDetail({
  run,
  logs,
  logError,
  benchmarks,
  onCancel,
  onDelete,
  onClose,
}: {
  run: Run
  logs: LogLine[]
  logError: string
  benchmarks: Benchmark[]
  onCancel: () => void
  onDelete: () => void
  onClose: () => void
}) {
  const [view, setView] = useState<'logs' | 'results' | 'trajectory'>('logs')
  const [stopping, setStopping] = useState(false)
  useEffect(() => {
    setView('logs')
    setStopping(false)
  }, [run.id])
  const hasMedia = !!run.capture_mode && run.capture_mode !== 'none'
  const completed = completedCount(run)
  const progress = Math.min(100, Math.max(0, run.episodes ? (completed / run.episodes) * 100 : 0))
  const download = () => {
    const blob = new Blob([JSON.stringify(run, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${run.id}.json`
    anchor.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
  }
  return (
    <>
      <div className="section-heading detail-heading">
        <div>
          <div className="detail-kicker">
            <span className="detail-type">{isModelEvaluation(run) ? '模型评测' : '环境检查'}</span>
            <span className="mono">{run.id}</span>
          </div>
          <h2>
            {benchmarks.find((b) => b.id === run.benchmark_id)?.name || run.benchmark_id}
            <ChevronRight size={16} />
            <span>{run.task_id}</span>
            <Status status={run.status} />
          </h2>
        </div>
        <div className="detail-actions">
          {isActive(run) && (
            <button
              className="button danger-outline"
              disabled={stopping}
              onClick={() => {
                setStopping(true)
                onCancel()
                window.setTimeout(() => setStopping(false), 2000)
              }}
            >
              <Square size={13} />
              {stopping ? '正在停止…' : '停止'}
            </button>
          )}
          {!isActive(run) && (
            <button className="button danger-outline" onClick={onDelete}>
              <Trash2 size={14} />
              删除数据
            </button>
          )}
          <button className="button secondary" onClick={download}>
            <ArrowDownToLine size={14} />
            导出记录
          </button>
          <button className="icon-button" aria-label="关闭运行详情" onClick={onClose}>
            <X size={18} />
          </button>
        </div>
      </div>
      <dl className="run-meta">
        <div>
          <dt>后端</dt>
          <dd>{run.backend_id}</dd>
        </div>
        <div>
          <dt>{isModelEvaluation(run) ? '模型' : '策略'}</dt>
          <dd>{run.model_id || run.policy_id}</dd>
        </div>
        {run.checkpoint_id && (
          <div>
            <dt>上游检查点</dt>
            <dd>{run.checkpoint_id}</dd>
          </div>
        )}
        <div>
          <dt>Seed</dt>
          <dd className="mono">{run.seed}</dd>
        </div>
        {run.benchmark_id === 'libero' && (
          <div>
            <dt>官方初始状态</dt>
            <dd className="mono">{run.init_state_index ?? 0}</dd>
          </div>
        )}
        <div>
          <dt>步数上限</dt>
          <dd className="mono">{run.max_steps}</dd>
        </div>
        <div>
          <dt>开始</dt>
          <dd>{formatTime(run.started_at)}</dd>
        </div>
        <div>
          <dt>结束</dt>
          <dd>{formatTime(run.finished_at)}</dd>
        </div>
      </dl>
      <div className="run-progress">
        <span>回合进度</span>
        <div className="progress-track">
          <div style={{ width: `${progress}%` }} />
        </div>
        <span className="mono">
          {completed} / {run.episodes}
        </span>
      </div>
      {run.error && (
        <div className="run-error" role="alert">
          <XCircle size={16} />
          <span>{run.error}</span>
        </div>
      )}
      <div className={`run-detail-overview ${hasMedia ? 'has-media' : ''}`}>
        {hasMedia && (
          <section className="run-pane run-pane-media" aria-label="画面与回放">
            <RunMedia key={run.id} run={run} />
          </section>
        )}
        <section className="run-pane run-pane-results" aria-label="回合结果概览">
          <EpisodeOverview run={run} onDetails={() => setView('results')} />
        </section>
      </div>
      <div className="detail-tabs" role="tablist" aria-label="运行详情视图">
        {[
          { id: 'logs', name: '运行日志', icon: Terminal },
          { id: 'results', name: '回合明细', icon: Database },
          { id: 'trajectory', name: '观测轨迹', icon: Activity },
        ].map((item) => (
          <button
            key={item.id}
            role="tab"
            aria-selected={view === item.id}
            onClick={() => setView(item.id as typeof view)}
            className={view === item.id ? 'active' : ''}
          >
            <item.icon size={15} />
            {item.name}
            {item.id === 'logs' && isActive(run) && <span className="live-dot" />}
          </button>
        ))}
        <span className="detail-disclaimer">
          {isModelEvaluation(run)
            ? ['libero', 'maniskill', 'simpler', 'robocasa', 'robotwin'].includes(run.benchmark_id)
              ? 'VLA 模型评测 · 原生任务判定'
              : '固定协议评测 · 连续控制基线'
            : '环境验证 · 非模型评分'}
        </span>
      </div>
      <div className="detail-body" role="tabpanel">
        {view === 'logs' && (
          <div className="log-terminal">
            <div className="terminal-top">
              <span>
                <span />
                <span />
                <span />
              </span>
              <small>worker / stdout & stderr</small>
              <span className="terminal-live">{isActive(run) ? 'LIVE' : 'LOG'}</span>
            </div>
            {logError ? (
              <div className="terminal-empty">日志读取失败：{logError}</div>
            ) : !logs.length ? (
              <div className="terminal-empty">
                {isActive(run) ? '正在等待 Worker 输出日志…' : '本次运行没有日志输出。'}
              </div>
            ) : (
              <div className="log-lines" tabIndex={0} aria-label="运行日志内容">
                {logs.slice(-300).map((line, i) => (
                  <div className={`log-line level-${line.level?.toLowerCase()}`} key={`${i}-${line.time}`}>
                    <time>
                      {line.time
                        ? line.time.includes('T')
                          ? new Date(line.time).toLocaleTimeString('zh-CN', { hour12: false })
                          : line.time
                        : '—'}
                    </time>
                    <span className="log-level">{line.level || 'INFO'}</span>
                    <span>{line.message}</span>
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
        {view === 'results' && <Results run={run} />}
        {view === 'trajectory' && <Trajectory result={run.result} />}
      </div>
    </>
  )
}
