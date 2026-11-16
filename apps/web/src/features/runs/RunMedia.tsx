import { useEffect, useRef, useState } from 'react'
import { ArrowDownToLine, Camera, CircleHelp, Film, LoaderCircle, Play, RefreshCw, Video, XCircle } from 'lucide-react'
import { api } from '../../shared/api'
import type { Run, RunMediaRecord } from '../../shared/api'

const statusNames: Record<RunMediaRecord['status'], string> = {
  disabled: '未启用',
  waiting: '等待画面',
  recording: '正在采集',
  complete: '采集完成',
  interrupted: '采集中断',
  error: '采集失败',
}
const seconds = (value: number) => `${Number.isFinite(value) ? value.toFixed(1) : '—'} 秒`

export default function RunMedia({ run }: { run: Run }) {
  const active = run.status === 'queued' || run.status === 'running'
  const mode = run.capture_mode || 'none'
  const [mediaState, setMedia] = useState<{ runId: string; value: RunMediaRecord | null }>({
    runId: run.id,
    value: null,
  })
  const media = mediaState.runId === run.id ? mediaState.value : null
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [selectedFile, setSelectedFile] = useState('')
  const [preferredView, setPreferredView] = useState<'live' | 'replay' | null>(null)
  const [speed, setSpeed] = useState(1)
  const [frameError, setFrameError] = useState(false)
  const [videoError, setVideoError] = useState(false)
  const videoRef = useRef<HTMLVideoElement>(null)
  const clips = media?.clips || []
  const clip = clips.find((item) => item.file === selectedFile) || clips[0]
  const frame = media?.latest_frame
  const view = preferredView === 'replay' && !clip ? 'live' : preferredView || (active || !clip ? 'live' : 'replay')
  const artifact = (file: string) => `/api/runs/${encodeURIComponent(run.id)}/artifacts/${encodeURIComponent(file)}`

  useEffect(() => {
    if (mode === 'none') return
    let stopped = false
    let timer: number | undefined
    const controller = new AbortController()
    const poll = async () => {
      let again = active
      try {
        const record = await api<RunMediaRecord>(`/runs/${encodeURIComponent(run.id)}/media`, {
          signal: controller.signal,
        })
        if (stopped) return
        setMedia({ runId: run.id, value: record })
        setError('')
        again = active || record.status === 'waiting' || record.status === 'recording'
      } catch (reason) {
        if (stopped) return
        setError(reason instanceof Error ? reason.message : '无法读取画面采集状态')
      }
      if (!stopped && again) timer = window.setTimeout(() => void poll(), active ? 500 : 1500)
    }
    void poll()
    return () => {
      stopped = true
      controller.abort()
      if (timer) window.clearTimeout(timer)
    }
  }, [run.id, active, mode, retry])

  useEffect(() => {
    setSelectedFile('')
    setPreferredView(null)
    setSpeed(1)
    setError('')
    setFrameError(false)
    setVideoError(false)
  }, [run.id])

  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = speed
  }, [speed, clip?.file, view])
  useEffect(() => {
    setVideoError(false)
  }, [clip?.file, view])

  if (mode === 'none')
    return (
      <div className="media-empty">
        <span className="media-empty-icon">
          <Camera size={28} />
        </span>
        <strong>本次运行未启用画面采集</strong>
        <p>创建新运行时选择“实时预览”或“视频录制＋预览”，即可查看引擎输出的真实画面。历史任务不会补生成视频。</p>
      </div>
    )

  const state = media?.status
  const emptyTitle = error
    ? '画面状态暂时不可用'
    : state === 'error'
      ? '引擎未能生成画面'
      : active
        ? run.status === 'queued'
          ? '等待运行开始'
          : '正在等待第一帧'
        : '本次运行没有可显示的画面'
  const emptyText = error
    ? error
    : media?.error ||
      (active
        ? '原生环境完成初始化和渲染后，真实画面会自动显示。'
        : '没有已保存的预览帧或视频，请结合运行日志检查渲染是否成功。')

  return (
    <div className="media-view">
      <div className="media-heading">
        <div>
          <h3>
            <Video size={17} />
            仿真画面与回放
          </h3>
          <p>直接读取本次运行的原生渲染帧与录制文件</p>
        </div>
        <div className="media-heading-right">
          {state && (
            <span className={`media-status media-status-${state}`}>
              <span />
              {statusNames[state]}
            </span>
          )}
          <button
            className="icon-button"
            aria-label="刷新画面采集状态"
            onClick={() => setRetry((current) => current + 1)}
          >
            <RefreshCw size={15} />
          </button>
        </div>
      </div>
      {(error || media?.error) && (frame || clips.length > 0) && (
        <div className="media-warning" role="alert">
          <XCircle size={15} />
          <span>{error || media?.error}。已保存的文件仍可查看。</span>
        </div>
      )}
      <div className={`media-layout ${clips.length ? 'has-clips' : ''}`}>
        <div className="media-main">
          <div className="media-toolbar">
            <div className="media-switch" role="group" aria-label="画面查看模式">
              <button className={view === 'live' ? 'selected' : ''} onClick={() => setPreferredView('live')}>
                <Camera size={14} />
                {active ? '实时预览' : '最后预览帧'}
              </button>
              <button
                className={view === 'replay' ? 'selected' : ''}
                disabled={!clips.length}
                onClick={() => setPreferredView('replay')}
              >
                <Film size={14} />
                视频回放
              </button>
            </div>
            <span className="media-frame-count">
              {media ? `${media.frame_count.toLocaleString('zh-CN')} 帧已采集` : '读取状态中…'}
            </span>
          </div>
          <div className="media-stage">
            {view === 'replay' && clip ? (
              <>
                <video
                  key={clip.file}
                  ref={videoRef}
                  className="simulation-video"
                  src={artifact(clip.file)}
                  controls
                  playsInline
                  preload="metadata"
                  aria-label={`第 ${clip.episode} 回合仿真录制视频`}
                  onLoadedMetadata={() => {
                    if (videoRef.current) videoRef.current.playbackRate = speed
                    setVideoError(false)
                  }}
                  onError={() => setVideoError(true)}
                />
                {videoError && (
                  <div className="media-playback-error" role="alert">
                    <XCircle size={17} />
                    <span>浏览器无法播放该视频。可下载原文件检查或使用支持该编码的播放器。</span>
                  </div>
                )}
              </>
            ) : frame ? (
              <>
                <img
                  className={`simulation-frame ${frameError ? 'is-unavailable' : ''}`}
                  src={`${artifact(frame.file)}?sequence=${encodeURIComponent(frame.sequence)}&retry=${retry}`}
                  alt={`原生仿真画面，第 ${frame.episode} 回合，第 ${frame.step} 控制步`}
                  onLoad={() => setFrameError(false)}
                  onError={() => setFrameError(true)}
                />
                {frameError && (
                  <div className="media-stage-empty">
                    <XCircle size={26} />
                    <strong>预览帧暂时不可用</strong>
                    <p>后续帧到达时会自动重试，也可刷新采集状态。</p>
                  </div>
                )}
                <div className="frame-caption">
                  <span>
                    {active && state === 'recording' ? (
                      <>
                        <span className="live-dot" />
                        LIVE
                      </>
                    ) : (
                      '已保存的预览帧'
                    )}
                  </span>
                  <span>
                    回合 {frame.episode} <i /> Step {frame.step}
                  </span>
                </div>
              </>
            ) : (
              <div className="media-stage-empty">
                {active && !error && state !== 'error' ? (
                  <LoaderCircle size={29} className="spin" />
                ) : (
                  <Camera size={31} />
                )}
                <strong>{emptyTitle}</strong>
                <p>{emptyText}</p>
                {error && (
                  <button className="button secondary" onClick={() => setRetry((current) => current + 1)}>
                    <RefreshCw size={13} />
                    重新读取
                  </button>
                )}
              </div>
            )}
          </div>
          {view === 'replay' && clip && (
            <div className="playback-controls">
              <div className="clip-facts">
                <span>
                  {clip.width} × {clip.height}
                </span>
                <span>{clip.fps} FPS</span>
                <span>{seconds(clip.duration_seconds)}</span>
                <span>{clip.frames} 帧</span>
              </div>
              <div className="playback-actions">
                <label>
                  倍速
                  <select aria-label="视频播放倍速" value={speed} onChange={(e) => setSpeed(Number(e.target.value))}>
                    {[0.25, 0.5, 1, 1.5, 2].map((value) => (
                      <option key={value} value={value}>
                        {value}×
                      </option>
                    ))}
                  </select>
                </label>
                <a className="button secondary" href={artifact(clip.file)} download={`${run.id}-${clip.file}`}>
                  <ArrowDownToLine size={14} />
                  下载视频
                </a>
              </div>
            </div>
          )}
          <div className="media-footnote">
            <CircleHelp size={13} />
            <span>
              {mode === 'preview'
                ? '本次仅保存最新预览帧，未录制视频。'
                : '预览按最新帧更新；视频按回合保存，已完成编码的回合可独立回放。'}
              {state === 'interrupted' ? ' 运行中断，已保存内容可能不包含完整回合。' : ''}
            </span>
          </div>
        </div>
        {clips.length > 0 && (
          <aside className="clip-panel">
            <div className="clip-panel-heading">
              <Film size={15} />
              <strong>回合录像</strong>
              <span>{clips.length}</span>
            </div>
            <div className="clip-list" role="group" aria-label="选择回合录像">
              {clips.map((item) => (
                <button
                  key={item.file}
                  className={`clip-item ${view === 'replay' && clip?.file === item.file ? 'active' : ''}`}
                  onClick={() => {
                    setSelectedFile(item.file)
                    setPreferredView('replay')
                  }}
                  aria-pressed={view === 'replay' && clip?.file === item.file}
                >
                  <span className="clip-play">
                    <Play size={13} fill="currentColor" />
                  </span>
                  <span>
                    <strong>第 {item.episode} 回合</strong>
                    <small>
                      {seconds(item.duration_seconds)} <i /> {item.frames} 帧
                    </small>
                  </span>
                  <span className="clip-format">MP4</span>
                </button>
              ))}
            </div>
            {active && mode === 'video' && (
              <p className="clip-pending">
                <span className="live-dot" />
                新回合编码完成后自动加入
              </p>
            )}
          </aside>
        )}
      </div>
    </div>
  )
}
