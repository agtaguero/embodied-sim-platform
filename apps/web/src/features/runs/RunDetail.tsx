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
import RoboCasaObservations from './RoboCasaObservations'
import { NativeAttemptLogs, NativeEvidence } from '../evaluation/NativeEvaluationsPanel'
import type { Benchmark, LogLine, Run } from '../../shared/api'
import { formatTime, isModelEvaluation, completedCount, isActive, Status } from './run-presentation'
import { EpisodeOverview, Results } from './Results'
import { Trajectory } from './Trajectory'
import { executionPhase, shown } from '../../shared/display'

function RetainedEpisodes({ episodes, active }: { episodes: NonNullable<Run['native_episodes']>; active: boolean }) {
  const [selected, setSelected] = useState(0)
  const index = Math.min(selected, episodes.length - 1)
  const row = episodes[index]
  const videos = row.video_urls ? Object.entries(row.video_urls) : row.video_url ? [['原生录像', row.video_url]] : []
  return (
    <section className="native-eval-case" aria-label="已保存的原生回合">
      <p>
        已保存 {episodes.length} 个回合。
        {active ? '完整原生评测结果尚未发布。' : '此次运行已结束，仅保留已保存的回合。'}
      </p>
      <label>
        选择回合{' '}
        <select value={index} onChange={(event) => setSelected(Number(event.target.value))}>
          {episodes.map((episode, i) => (
            <option key={`${episode.task_id}:${episode.episode_index}`} value={i}>
              {episode.task_id}，回合 {episode.episode_index + 1} / {episode.success ? '成功' : '未成功'}
            </option>
          ))}
        </select>
      </label>
      {videos.length ? (
        <div className="native-eval-videos">
          {videos.map(([camera, url]) => (
            <figure key={url}>
              <video
                controls
                preload="metadata"
                src={url}
                aria-label={`回合 ${row.episode_index + 1} 原生录像 · ${camera}`}
              />
              <figcaption>
                {row.task_id}，回合 {row.episode_index + 1}，{camera}
              </figcaption>
            </figure>
          ))}
        </div>
      ) : (
        <p>该回合暂无可播放录像。</p>
      )}
    </section>
  )
}

export function NativeRunCases({ run, path }: { run: Run; path: string }) {
  const published = run.result && 'cases' in run.result ? run.result : undefined
  if (!published?.cases.length && run.native_episodes?.length)
    return <RetainedEpisodes episodes={run.native_episodes} active={isActive(run)} />
  if (published) return <NativeEvidence path={path} result={published} />
  return <p>{isActive(run) ? '正在等待原生评测写出回合证据。' : '此运行没有可用的原生回合证据。'}</p>
}

export function RunDetail({
  run,
  entryTab,
  logs,
  logError,
  benchmarks,
  onCancel,
  onDelete,
  onClose,
}: {
  run: Run
  entryTab?: string | null
  logs: LogLine[]
  logError: string
  benchmarks: Benchmark[]
  onCancel: () => void
  onDelete: () => void
  onClose: () => void
}) {
  const nativePath = run.native_attempt_path
  const observations = !!nativePath && run.source_kind === 'robocasa_serial_native'
  const tabs = nativePath
    ? [
        ...(observations ? [{ id: 'preview', name: '实时预览', icon: Video }] : []),
        { id: 'logs', name: '运行日志', icon: Terminal },
        { id: 'results', name: observations ? '回合明细' : '回合与录像', icon: Database },
        ...(observations ? [{ id: 'trajectory', name: '观测轨迹', icon: Activity }] : []),
        { id: 'events', name: '平台事件', icon: Activity },
      ]
    : [
        { id: 'logs', name: '运行日志', icon: Terminal },
        { id: 'results', name: '回合明细', icon: Database },
        { id: 'trajectory', name: '观测轨迹', icon: Activity },
      ]
  const initialView = tabs.find((tab) => tab.id === entryTab)?.id ?? (nativePath ? 'results' : 'logs')
  const [view, setView] = useState(initialView)
  const [stopping, setStopping] = useState(false)
  useEffect(() => {
    setView(initialView)
    setStopping(false)
  }, [run.id, initialView])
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
          {run.dispatch && (
            <p>
              队列状态 {run.dispatch.state} · 排队截止 {new Date(run.dispatch.queue_deadline_at).toLocaleString()}
              {run.dispatch.reason && <> · {run.dispatch.reason}</>}
              {run.dispatch.task_ids.map((id) => (
                <span key={id}>
                  {' '}
                  · <a href={`/api/v2/tasks/${encodeURIComponent(id)}/events`}>任务事件 {id}</a>
                </span>
              ))}
            </p>
          )}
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
            <X size={16} />
          </button>
        </div>
      </div>
      {run.progress_error && <p role="alert">{run.progress_error}</p>}
      <dl className="run-meta">
        {nativePath && (
          <div>
            <dt>执行阶段</dt>
            <dd>
              {executionPhase(
                isActive(run) ? run : { status: run.status, phase: run.cleanup_pending ? 'cleaning_up' : undefined },
              )}
            </dd>
          </div>
        )}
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
        <div
          className="progress-track"
          role="progressbar"
          aria-label="已完成回合"
          aria-valuemin={0}
          aria-valuemax={run.episodes}
          aria-valuenow={completed}
        >
          <div style={{ width: `${progress}%` }} />
        </div>
        <span className="mono">
          {completed} / {run.episodes}
        </span>
      </div>
      {isActive(run) && run.current_episode && (
        <p className="run-live-step">
          {run.current_episode.task_id} · 回合 {run.current_episode.episode_index + 1} · 控制步{' '}
          {run.current_episode.step} / {run.max_steps}
        </p>
      )}
      {run.error && (
        <div className="run-error" role="alert">
          <XCircle size={16} />
          <span>{run.error}</span>
        </div>
      )}
      {!nativePath && (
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
      )}
      <div className="detail-tabs" role="tablist" aria-label="运行详情视图">
        {tabs.map((item) => (
          <button
            key={item.id}
            role="tab"
            aria-selected={view === item.id}
            onClick={() => setView(item.id)}
            className={view === item.id ? 'active' : ''}
          >
            <item.icon size={16} />
            {shown(item.name)}
            {item.id === 'logs' && isActive(run) && <span className="live-dot" />}
          </button>
        ))}
        <span className="detail-disclaimer">
          {isModelEvaluation(run)
            ? nativePath || ['libero', 'maniskill', 'simpler', 'robocasa', 'robotwin'].includes(run.benchmark_id)
              ? 'VLA 模型评测，原生任务判定'
              : '固定协议评测，连续控制基线'
            : '环境验证，非模型评分'}
        </span>
      </div>
      <div className="detail-body" role="tabpanel">
        {view === 'logs' && nativePath && (
          <NativeAttemptLogs
            key={nativePath}
            path={nativePath}
            active
            polling={isActive(run)}
            policy={run.benchmark_id !== 'maniskill'}
            revision={run.status}
            initiallyOpen
          />
        )}
        {((view === 'logs' && !nativePath) || view === 'events') && (
          <div className="log-terminal">
            <div className="terminal-top">
              <span>
                <span />
                <span />
                <span />
              </span>
              <small>{nativePath ? '平台事件' : 'worker / stdout & stderr'}</small>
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
        {view === 'results' && (nativePath ? <NativeRunCases run={run} path={nativePath} /> : <Results run={run} />)}
        {observations && (view === 'preview' || view === 'trajectory') && (
          <RoboCasaObservations key={run.id + view} run={run} mode={view} />
        )}
        {!nativePath && view === 'trajectory' && <Trajectory result={run.result} />}
      </div>
    </>
  )
}
