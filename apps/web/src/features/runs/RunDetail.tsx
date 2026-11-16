import { useEffect, useState } from 'react'
import {
  Activity,
  ArrowDownToLine,
  ChevronRight,
  Database,
  Square,
  Terminal,
  Trash2,
  Video,
  X,
  XCircle,
} from 'lucide-react'
import RunMedia from './RunMedia'
import NativeRunMedia from './NativeRunMedia'
import type { Benchmark, LogLine, Run } from '../../shared/api'
import { formatTime, isModelEvaluation, completedCount, isActive, Status } from './run-presentation'
import { Results } from './Results'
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
  const [view, setView] = useState<'media' | 'logs' | 'results' | 'trajectory'>(
    ['robotwin_native', 'robocasa_native_stream'].includes(run.source_kind || '') ||
      (run.capture_mode && run.capture_mode !== 'none')
      ? 'media'
      : 'logs',
  )
  const [stopping, setStopping] = useState(false)
  useEffect(() => {
    setView(
      ['robotwin_native', 'robocasa_native_stream'].includes(run.source_kind || '') ||
        (run.capture_mode && run.capture_mode !== 'none')
        ? 'media'
        : 'logs',
    )
    setStopping(false)
  }, [run.id])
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
            {isModelEvaluation(run) ? 'MODEL EVALUATION' : 'ENVIRONMENT CHECK'} <span className="mono">{run.id}</span>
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
      <div className="run-config-strip">
        <span>
          后端 <b>{run.backend_id}</b>
        </span>
        <span>
          {isModelEvaluation(run) ? '模型' : '策略'} <b>{run.model_id || run.policy_id}</b>
        </span>
        <span>
          Seed <b>{run.seed}</b>
        </span>
        {run.benchmark_id === 'libero' && (
          <span>
            官方初始状态 <b>{run.init_state_index ?? 0}</b>
          </span>
        )}
        <span>
          步数上限 <b>{run.max_steps}</b>
        </span>
        <span>
          开始 <b>{formatTime(run.started_at)}</b>
        </span>
        <span>
          结束 <b>{formatTime(run.finished_at)}</b>
        </span>
      </div>
      <div className="run-progress">
        <span>{run.source_kind === 'robotwin_native' ? '有效位置进度' : '回合进度'}</span>
        <div className="progress-track">
          <div style={{ width: `${progress}%` }} />
        </div>
        <span className="mono">
          {run.source_kind === 'robocasa_native_stream' && run.result?.cursor == null ? '—' : completed} /{' '}
          {run.episodes}
        </span>
      </div>
      {run.error && (
        <div className="run-error" role="alert">
          <XCircle size={16} />
          <span>{run.error}</span>
        </div>
      )}
      <div className="detail-tabs" role="tablist" aria-label="运行详情视图">
        {[
          { id: 'media', name: '画面与回放', icon: Video },
          { id: 'logs', name: '运行日志', icon: Terminal },
          { id: 'results', name: '回合结果', icon: Database },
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
        {view === 'media' &&
          (['robotwin_native', 'robocasa_native_stream'].includes(run.source_kind || '') ? (
            <NativeRunMedia key={run.id} run={run} />
          ) : (
            <RunMedia key={run.id} run={run} />
          ))}{' '}
        {view === 'results' && <Results run={run} />}{' '}
        {view === 'trajectory' &&
          (run.source_kind === 'robocasa_native_stream' ? <Results run={run} /> : <Trajectory result={run.result} />)}
      </div>
    </>
  )
}
