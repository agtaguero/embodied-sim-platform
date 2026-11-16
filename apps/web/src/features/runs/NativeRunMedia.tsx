import { useEffect, useRef, useState } from 'react'
import { ArrowDownToLine, ArrowUpRight, Camera, Film, RefreshCw, XCircle } from 'lucide-react'
import { api } from '../../shared/api'
import type { EvaluationMediaAvailability, EvaluationMediaDetail, EvaluationMediaPage, Run } from '../../shared/api'
import './native-run-media.css'

const pageSize = 12
const message = (error: unknown) => (error instanceof Error ? error.message : '媒体读取失败，请重试')
const unavailable: Record<EvaluationMediaAvailability, string> = {
  available: '',
  pending: '案例画面尚未保存，运行期间会自动更新。',
  not_recorded: '此历史记录没有录像，已有首尾图像仍可查看。',
  disabled: '本次运行未启用画面采集。',
  error: '媒体文件缺失或校验失败，暂时无法展示。',
}
const statuses: Record<string, string> = {
  ready: '待执行',
  running: '执行中',
  completed: '已完成',
  counted: '已计分',
  rejected: '候选已排除',
  interrupted: '已中断',
  cancelled: '已取消',
  failed: '执行失败',
  error: '执行异常',
  success: '成功',
  task_failure: '任务失败',
}
function imageLabel(name: string) {
  if (name === 'video_preview') return '录像预览'
  const phase = /before|initial/.test(name) ? '初始' : /after|final/.test(name) ? '结束' : ''
  const camera = /left_wrist/.test(name)
    ? '左腕相机'
    : /right_wrist/.test(name)
      ? '右腕相机'
      : /agentview_left/.test(name)
        ? '左视角'
        : /agentview_right/.test(name)
          ? '右视角'
          : /eye_in_hand/.test(name)
            ? '腕部相机'
            : /head|cam_high/.test(name)
              ? '主视角'
              : ''
  return phase && camera ? `${phase} · ${camera}` : name
}

function useMediaResource<T>(path: string, refresh: number | string, status: Run['status'], enabled = true) {
  const [state, setState] = useState<{ path: string; data: T | null; error: string; loading: boolean }>({
    path,
    data: null,
    error: '',
    loading: true,
  })
  useEffect(() => {
    if (!path || !enabled) return
    const controller = new AbortController()
    let timer: number | undefined
    setState((old) => ({ path, data: old.path === path ? old.data : null, error: '', loading: true }))
    const read = async () => {
      try {
        const data = await api<T>(path, { signal: controller.signal })
        if (!controller.signal.aborted) setState({ path, data, error: '', loading: false })
      } catch (error) {
        if (!controller.signal.aborted) setState({ path, data: null, error: message(error), loading: false })
      }
      if (!controller.signal.aborted && ['queued', 'running'].includes(status))
        timer = window.setTimeout(() => void read(), 2000)
    }
    void read()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [path, refresh, status, enabled])
  return state.path === path ? state : { path, data: null, error: '', loading: true }
}

export default function NativeRunMedia({ run }: { run: Run }) {
  const [selection, setSelection] = useState({ run: run.id, offset: 0, id: '' })
  const [refresh, setRefresh] = useState(0)
  const offset = selection.run === run.id ? selection.offset : 0
  const base = `/runs/${encodeURIComponent(run.id)}/evaluation-media`
  const page = useMediaResource<EvaluationMediaPage>(`${base}?offset=${offset}&limit=${pageSize}`, refresh, run.status)
  const record = page.data
  const selected =
    record?.items.find((item) => selection.run === run.id && item.id === selection.id) || record?.items[0]
  const detail = useMediaResource<EvaluationMediaDetail>(
    selected ? `${base}/cases/${encodeURIComponent(selected.id)}` : '',
    refresh,
    run.status,
  )
  const changePage = (next: number) => setSelection({ run: run.id, offset: next, id: '' })
  return (
    <section className="native-run-media" aria-label="原生评测画面与回放">
      <div className="media-heading">
        <div>
          <h3>
            <Film size={17} />
            案例画面与回放
          </h3>
          <p>按案例查看录像与三相机首尾图像</p>
        </div>
        <button className="icon-button" aria-label="刷新案例媒体" onClick={() => setRefresh((value) => value + 1)}>
          <RefreshCw size={15} />
        </button>
      </div>
      {page.error ? (
        <p className="media-warning" role="alert">
          案例目录读取失败：{page.error}
          <button className="text-button" onClick={() => setRefresh((value) => value + 1)}>
            重新读取案例目录
          </button>
        </p>
      ) : !record ? (
        <p role="status">正在读取案例目录…</p>
      ) : (
        <>
          {record.items.length ? (
            <>
              <div className="native-media-picker">
                <label>
                  查看案例
                  <select
                    aria-label="运行媒体案例"
                    value={selected?.id || ''}
                    onChange={(event) => setSelection({ run: run.id, offset, id: event.target.value })}
                  >
                    {record.items.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.label}
                      </option>
                    ))}
                  </select>
                </label>
                <div className="native-media-pagination">
                  <button
                    className="button secondary"
                    disabled={!offset || page.loading}
                    onClick={() => changePage(Math.max(0, offset - pageSize))}
                  >
                    上一页案例
                  </button>
                  <span>
                    {offset + 1}–{Math.min(offset + record.items.length, record.total)} / {record.total}
                  </span>
                  <button
                    className="button secondary"
                    disabled={offset + record.items.length >= record.total || page.loading}
                    onClick={() => changePage(offset + pageSize)}
                  >
                    下一页案例
                  </button>
                </div>
              </div>
              {selected && (
                <div className="native-media-case">
                  <div>
                    <strong>{selected.task_id}</strong>
                    <span>
                      {statuses[selected.status.toLowerCase()] || selected.status}
                      {selected.attempt != null ? ` · 尝试 ${selected.attempt}` : ''}
                      {selected.steps != null ? ` · ${selected.steps} 动作` : ''}
                    </span>
                  </div>
                  {selected.detail_url && (
                    <a className="text-button" href={selected.detail_url}>
                      查看案例证据
                      <ArrowUpRight size={14} />
                    </a>
                  )}
                </div>
              )}
              {detail.error ? (
                <p className="media-warning" role="alert">
                  案例媒体读取失败：{detail.error}
                  <button className="text-button" onClick={() => setRefresh((value) => value + 1)}>
                    重新读取案例媒体
                  </button>
                </p>
              ) : !detail.data ? (
                <p role="status">正在读取此案例媒体…</p>
              ) : (
                <NativeCaseMedia key={`${run.id}:${selected?.id}:${refresh}`} record={detail.data} />
              )}
            </>
          ) : (
            <div className="media-empty">
              <Camera size={28} />
              <strong>{offset ? '此页没有案例' : '暂无案例画面'}</strong>
              <p>{record.reason || unavailable[record.availability] || '运行开始并保存案例产物后，可在这里查看。'}</p>
              {offset > 0 && (
                <button className="button secondary" onClick={() => changePage(0)}>
                  返回第一页
                </button>
              )}
            </div>
          )}
          {record.detail_url && (
            <a className="text-button native-media-workspace" href={record.detail_url}>
              打开任务详情
              <ArrowUpRight size={14} />
            </a>
          )}
        </>
      )}
    </section>
  )
}

function NativeCaseMedia({ record }: { record: EvaluationMediaDetail }) {
  const [selectedVideo, setSelectedVideo] = useState(''),
    [speed, setSpeed] = useState(1),
    [videoError, setVideoError] = useState(false)
  const [brokenImages, setBrokenImages] = useState<string[]>([])
  const videoRef = useRef<HTMLVideoElement>(null)
  const clip = record.videos.find((item) => item.name === selectedVideo) || record.videos[0]
  const poster = record.images.find((item) => item.name === 'video_preview')
  const images = clip ? record.images.filter((item) => item.name !== 'video_preview') : record.images
  useEffect(() => {
    setVideoError(false)
  }, [clip?.url])
  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = speed
  }, [clip?.url, speed])
  const reason = record.reason || unavailable[record.availability]
  return (
    <div className="native-case-media">
      {reason && (
        <p className="media-warning" role={record.availability === 'error' ? 'alert' : 'status'}>
          {reason}
        </p>
      )}
      {clip ? (
        <>
          {record.videos.length > 1 && (
            <label className="native-video-picker">
              录像视角
              <select
                aria-label="案例录像"
                value={clip.name}
                onChange={(event) => setSelectedVideo(event.target.value)}
              >
                {record.videos.map((item) => (
                  <option key={item.name} value={item.name}>
                    {item.name}
                  </option>
                ))}
              </select>
            </label>
          )}
          <div className="media-stage">
            <video
              key={clip.url}
              ref={videoRef}
              className="simulation-video"
              src={clip.url}
              poster={poster?.url}
              controls
              playsInline
              preload="metadata"
              aria-label={`${record.label} 录像`}
              onLoadedMetadata={() => {
                if (videoRef.current) videoRef.current.playbackRate = speed
                setVideoError(false)
              }}
              onError={() => setVideoError(true)}
            />
            {videoError && (
              <div className="media-playback-error" role="alert">
                <XCircle size={17} />
                <span>浏览器无法播放此录像，可下载原文件检查。</span>
              </div>
            )}
          </div>
          <div className="playback-controls">
            <div className="clip-facts">
              <span>
                {clip.width} × {clip.height}
              </span>
              <span>{clip.fps} FPS</span>
              <span>{clip.duration_seconds.toFixed(1)} 秒</span>
              <span>{clip.frames} 帧</span>
            </div>
            <div className="playback-actions">
              <label>
                倍速
                <select
                  aria-label="视频播放倍速"
                  value={speed}
                  onChange={(event) => setSpeed(Number(event.target.value))}
                >
                  {[0.25, 0.5, 1, 1.5, 2].map((value) => (
                    <option key={value} value={value}>
                      {value}×
                    </option>
                  ))}
                </select>
              </label>
              <a className="button secondary" href={clip.url} download={clip.name}>
                <ArrowDownToLine size={14} />
                下载视频
              </a>
            </div>
          </div>
          {clip.status === 'interrupted' && (
            <p className="media-warning" role="status">
              此录像在案例结束前中断，仅包含已保存的画面。
            </p>
          )}
        </>
      ) : (
        record.availability !== 'error' && (
          <p className="native-media-note">
            {record.availability === 'pending' ? '录像完成编码后显示。' : '此案例没有已保存的录像。'}
            {record.images.length > 0 && '下方可查看首尾相机图像。'}
          </p>
        )
      )}
      {images.length > 0 && (
        <div className="native-media-images" aria-label="案例首尾相机图像">
          {images.map((item) => (
            <figure key={item.name}>
              {brokenImages.includes(item.name) ? (
                <p role="alert">该图像缺失或无法读取</p>
              ) : (
                <a href={item.url} target="_blank" rel="noreferrer">
                  <img
                    src={item.url}
                    alt={imageLabel(item.name)}
                    loading="lazy"
                    onError={() => setBrokenImages((old) => [...old, item.name])}
                  />
                </a>
              )}
              <figcaption>{imageLabel(item.name)}</figcaption>
            </figure>
          ))}
        </div>
      )}
    </div>
  )
}
