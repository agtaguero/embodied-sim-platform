import { useState } from 'react'
import type { Run } from '../../shared/api'
import { usePolledResource } from '../../shared/usePolledResource'
import { isActive } from './run-presentation'
import { Trajectory } from './Trajectory'

type Observations = {
  run_id: string
  sequence_index: number | null
  task_id: string | null
  episode_index: number | null
  available: boolean
  reason: string | null
  status: 'available' | 'waiting' | 'unrecorded' | 'invalid' | 'out_of_range'
  first_success_step?: number | null
  points: { step: number; values: number[] }[]
  preview_url: string | null
  preview: { camera: string; task_id: string; episode_index: number; step: number } | null
  preview_status: 'available' | 'waiting' | 'unrecorded' | 'invalid'
}

function lastRecording(run: Run) {
  const published = run.result
  if (published && 'benchmark_id' in published && published.benchmark_id === 'robocasa' && run.native_attempt_path) {
    const row = published.cases
      .slice()
      .reverse()
      .find((episode) => episode.video)
    if (row)
      return {
        task: row.task_id,
        episode: row.episode_index,
        url: `/api${run.native_attempt_path}/cases/${encodeURIComponent(row.case_id)}/videos/agentview_left`,
      }
  }
  const row = run.native_episodes
    ?.slice()
    .reverse()
    .find((episode) => episode.video_url)
  return row?.video_url ? { task: row.task_id, episode: row.episode_index, url: row.video_url } : null
}

export default function RoboCasaObservations({ run, mode }: { run: Run; mode: 'preview' | 'trajectory' }) {
  const [selected, setSelected] = useState('')
  const specific = mode === 'trajectory' && selected !== ''
  const index = Number(selected) - 1
  const valid = !specific || (Number.isInteger(index) && index >= 0 && index < run.episodes)
  const query = mode === 'preview' ? '?include_preview=true' : specific ? `?sequence_index=${index}` : ''
  const path = `/runs/${encodeURIComponent(run.id)}/observations${query}`
  const active = isActive(run)
  const { data, error, loading, refresh } = usePolledResource<Observations>(path, {
    enabled: valid,
    intervalMs: active ? 2000 : 0,
  })
  const current = valid && data?.run_id === run.id && (!specific || data.sequence_index === index) ? data : null
  const recording = mode === 'preview' ? lastRecording(run) : null
  const [failedImageUrl, setFailedImageUrl] = useState('')
  const previewUrl = current?.preview_url
  const frame = current?.preview
  const lastPoint = current?.points.at(-1)
  return (
    <section aria-label={mode === 'preview' ? 'RoboCasa 实时预览' : 'RoboCasa 分回合观测轨迹'}>
      {mode === 'trajectory' && (
        <div className="native-eval-actions">
          <label>
            查看第几回合{' '}
            <input
              className="robocasa-episode-input"
              type="number"
              min={1}
              max={run.episodes}
              step={1}
              placeholder="最新采样回合"
              value={selected}
              aria-invalid={!valid}
              onChange={(event) => setSelected(event.target.value)}
            />
          </label>
          {specific && (
            <button className="button secondary" onClick={() => setSelected('')}>
              跟随最新采样回合
            </button>
          )}
        </div>
      )}
      {!valid && <p role="alert">请输入 1 至 {run.episodes} 的整数。</p>}
      {valid && error && (
        <div className="run-error" role="alert">
          观测读取失败：{error}{' '}
          <button className="text-button" onClick={() => void refresh()}>
            重试
          </button>
        </div>
      )}
      {valid && loading && !current && <p role="status">正在读取原生观测…</p>}
      {mode === 'preview' &&
        current &&
        (frame && previewUrl ? (
          <figure className="robocasa-preview">
            <img
              src={previewUrl}
              alt={`${frame.task_id} 回合 ${frame.episode_index + 1} 控制步 ${frame.step} 的左相机画面`}
              onLoad={() => setFailedImageUrl('')}
              onError={() => setFailedImageUrl(previewUrl)}
            />
            <figcaption>
              {active ? '实时采样帧' : '最后保存的采样帧'} / {frame.task_id}，回合 {frame.episode_index + 1}，控制步{' '}
              {frame.step} / {frame.camera}
            </figcaption>
            {failedImageUrl === previewUrl && <p role="alert">采样帧暂时不可读取。</p>}
          </figure>
        ) : (
          <p role="status">
            {current.preview_status === 'unrecorded'
              ? '本次运行没有保存控制步相机采样帧。'
              : current.preview_status === 'invalid' || current.status === 'invalid'
                ? '无法读取本次运行的相机采样帧。'
                : '正在等待首个控制步相机采样帧。'}
          </p>
        ))}
      {mode === 'preview' && !previewUrl && recording && (
        <figure className="robocasa-preview">
          <figcaption>
            最近已完成回合的录像，{recording.task}，回合 {recording.episode + 1}
          </figcaption>
          <video controls preload="metadata" src={recording.url} aria-label="最近已完成回合的录像" />
        </figure>
      )}
      {mode === 'trajectory' &&
        current &&
        (current.available && lastPoint ? (
          <>
            <p>
              {current.task_id}，回合 {(current.episode_index ?? current.sequence_index ?? 0) + 1}，已采样至控制步{' '}
              {lastPoint.step} / X {lastPoint.values[0].toFixed(4)} m / Y {lastPoint.values[1].toFixed(4)} m / Z{' '}
              {lastPoint.values[2].toFixed(4)} m
              {current.first_success_step != null && `，首次成功步 ${current.first_success_step}`}
            </p>
            <Trajectory
              result={{ trajectory: current.points }}
              title="末端执行器位置"
              description="机器人基座坐标系，单位米。三个坐标分量分别缩放。"
              labels={['X（米）', 'Y（米）', 'Z（米）']}
            />
          </>
        ) : (
          <p role="status">{current.reason || '此回合没有控制步观测采样。'}</p>
        ))}
    </section>
  )
}
