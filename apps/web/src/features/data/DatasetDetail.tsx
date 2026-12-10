import { useEffect, useState } from 'react'
import { Download, Pause, Play } from 'lucide-react'
import { api } from '../../shared/api'
import { DatasetOperations } from './DatasetOperations'
import { trajectoryMethodName } from './data-asset-browser'
import '../generation/generation.css'

type Episode = {
  id?: string
  episode_id?: string
  candidate_id?: string
  T?: number
  steps?: number
  metadata?: Record<string, unknown>
}
type Dataset = {
  native_success_verified?: boolean
  format_verified?: boolean
  id: string
  status: string
  task_id: string
  recipe_id?: string
  trajectory_method?: string
  accepted_episodes: number
  target_episodes: number
  created_at: string
  size_bytes: number
  split: string
  episodes: Episode[]
  source_dataset_ids?: string[]
  provenance?: Record<string, unknown>
  execution?: Record<string, unknown>
  data_asset_registration_error?: string | null
}
type EpisodeDetail = {
  frames: number
  image_keys: string[]
  fields: Record<string, { shape: number[]; dtype: string }>
  metadata?: { provenance?: { method?: unknown; generation_method?: unknown } }
}
const labels: Record<string, string> = { READY: '可用', PARTIAL: '部分完成', REJECTED: '未通过' }
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const bytes = (value: number) => `${((value || 0) / 1024 ** 2).toFixed(1)} MiB`

export function DatasetDetail({
  id,
  onClose,
  onDeleted,
  refreshToken = 0,
  previewOnly = false,
}: {
  id: string
  onClose: () => void
  onDeleted: () => void
  refreshToken?: number
  previewOnly?: boolean
}) {
  const [dataset, setDataset] = useState<Dataset | null>(null)
  const [episodeId, setEpisodeId] = useState('')
  const [detail, setDetail] = useState<EpisodeDetail | null>(null)
  const [frame, setFrame] = useState(0)
  const [field, setField] = useState('')
  const [playing, setPlaying] = useState(false)
  const [error, setError] = useState('')
  const [bindingRevision, setBindingRevision] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setError('')
    setDataset(null)
    setEpisodeId('')
    setDetail(null)
    setPlaying(false)
    void api<Dataset>(`/datasets/${encodeURIComponent(id)}`, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return
        setDataset(value)
        const first = value.episodes?.[0]
        setEpisodeId(first?.id || first?.episode_id || first?.candidate_id || '')
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err))
      })
    return () => controller.abort()
  }, [id, refreshToken, bindingRevision])
  useEffect(() => {
    setPlaying(false)
    setFrame(0)
    setDetail(null)
    setError('')
    if (!episodeId) return
    const controller = new AbortController()
    void api<EpisodeDetail>(`/datasets/${encodeURIComponent(id)}/episodes/${encodeURIComponent(episodeId)}`, {
      signal: controller.signal,
    })
      .then((value) => {
        if (controller.signal.aborted) return
        setDetail(value)
        setField(value.image_keys?.[0] || '')
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err))
      })
    return () => controller.abort()
  }, [id, episodeId])
  useEffect(() => {
    if (!playing || !detail) return
    const timer = window.setInterval(
      () =>
        setFrame((previous) => {
          if (previous + 1 >= detail.frames) {
            setPlaying(false)
            return previous
          }
          return previous + 1
        }),
      100,
    )
    return () => window.clearInterval(timer)
  }, [playing, detail])
  const provenance = detail?.metadata?.provenance
  const method =
    trajectoryMethodName(dataset?.trajectory_method) ||
    trajectoryMethodName(provenance?.generation_method) ||
    trajectoryMethodName(provenance?.method)
  const imageUrl =
    detail && field
      ? `/api/datasets/${encodeURIComponent(id)}/episodes/${encodeURIComponent(episodeId)}/frame?index=${frame}&field=${encodeURIComponent(field)}`
      : ''
  return (
    <section className="section-panel generation-section">
      <div className="section-heading">
        <div>
          <h2>数据集详情与回放</h2>
          <p>{id}</p>
        </div>
        <div className="generation-actions">
          {!previewOnly && (
            <a className="button secondary" href={`/api/datasets/${encodeURIComponent(id)}/download`}>
              <Download size={14} />
              下载 ZIP
            </a>
          )}
          <button className="text-button" onClick={onClose}>
            收起
          </button>
        </div>
      </div>
      <div className="generation-body">
        {error && (
          <p className="generation-error" role="alert">
            {error}
          </p>
        )}
        {dataset && (
          <>
            <div className="generation-dataset-summary">
              <span>{dataset.task_id}</span>
              {method && <span>轨迹来源：{method}</span>}
              <span>{labels[dataset.status] || dataset.status}</span>
              <span>{dataset.accepted_episodes} 条轨迹</span>
              <span>{dataset.split}</span>
              <span>{bytes(dataset.size_bytes)}</span>
              <span>
                {dataset.native_success_verified
                  ? '原生成功已验证'
                  : dataset.format_verified
                    ? '格式已核验，原生成功未验证'
                    : '原生成功未验证'}
              </span>
            </div>
            {dataset.data_asset_registration_error && (
              <p className="generation-error" role="alert">
                数据文件已保留，资产关联失败：{dataset.data_asset_registration_error}。
                {!previewOnly && (
                  <button className="text-button" onClick={() => setBindingRevision((value) => value + 1)}>
                    重试资产关联
                  </button>
                )}
              </p>
            )}
            <div className="generation-form-grid">
              <label>
                轨迹
                <select value={episodeId} onChange={(event) => setEpisodeId(event.target.value)}>
                  {dataset.episodes.map((episode, index) => {
                    const key = episode.id || episode.episode_id || episode.candidate_id || String(index)
                    return (
                      <option key={key} value={key}>
                        轨迹 {index + 1} / {key}
                      </option>
                    )
                  })}
                </select>
              </label>
              {detail && detail.image_keys.length > 0 && (
                <label>
                  相机
                  <select
                    value={field}
                    onChange={(event) => {
                      setField(event.target.value)
                      setError('')
                    }}
                  >
                    {detail.image_keys.map((key) => (
                      <option key={key}>{key}</option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {detail && detail.image_keys.length === 0 && <p>本轨迹记录了 {detail.frames} 帧非图像观测。</p>}
            {imageUrl && (
              <div className="generation-player">
                <img
                  src={imageUrl}
                  alt={`真实轨迹 ${episodeId} 的第 ${frame} 帧`}
                  onError={() => {
                    setPlaying(false)
                    setError('图像读取失败，请检查数据完整性')
                  }}
                />
                <div className="generation-actions">
                  <button
                    className="button secondary"
                    onClick={() => {
                      if (frame === (detail?.frames || 1) - 1) setFrame(0)
                      setPlaying((value) => !value)
                    }}
                  >
                    {playing ? <Pause size={14} /> : <Play size={14} />} {playing ? '暂停' : '播放'}
                  </button>
                  <input
                    aria-label="轨迹帧"
                    type="range"
                    min={0}
                    max={(detail?.frames || 1) - 1}
                    value={frame}
                    onChange={(event) => {
                      setPlaying(false)
                      setFrame(Number(event.target.value))
                    }}
                  />
                  <span>
                    {frame + 1} / {detail?.frames}
                  </span>
                </div>
                <small>逐帧查看采集的真实观测；播放速度为 10 帧／秒。</small>
              </div>
            )}
            {detail && (
              <details className="generation-metadata">
                <summary>查看数据字段、单位与执行来源</summary>
                <pre>{JSON.stringify({ fields: detail.fields, metadata: detail.metadata }, null, 2)}</pre>
              </details>
            )}
            {!previewOnly && <DatasetOperations id={id} onDeleted={onDeleted} />}
          </>
        )}
      </div>
    </section>
  )
}
