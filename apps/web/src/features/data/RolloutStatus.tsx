import { useEffect, useRef, useState } from 'react'
import { api } from '../../shared/api'

export type RolloutVersion = {
  id: string
  archived: boolean
  availability: string
  integrity: string
  readability: string
  task_result: string
  notice?: string
  last_checked_at?: string | null
  descriptor: { files: { path: string; size_bytes: number | null }[] }
  rollout_binding?: {
    report: {
      outcome: string
      steps: number
      frames: number
      model_id: string
      policy_seed: number
      snapshot_sha256: string
      implementation_sha256: string
    }
  }
}
const errorMessage = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const names: Record<string, string> = {
  READY: '已冻结',
  RUNNING: '采集中',
  CANCELLING: '停止清理中',
  CANCELLED: '已停止',
  COMPLETE: '目标已完成',
  BUDGET_EXHAUSTED: '预算耗尽',
  BLOCKED: '需处理',
  SUCCESS: '任务成功',
  TASK_FAILURE: '到达时限，任务未成功',
  EXECUTION_ERROR: '执行异常',
  PENDING: '等待处理',
  PUBLISHED: '已发布',
  DIAGNOSTIC: '仅诊断',
  queued: '排队',
  running: '执行',
  succeeded: '执行完成',
  failed: '异常',
  cancelled: '已取消',
}
const mib = (value: number) => `${(value / 1024 ** 2).toFixed(1)} MiB`

export function RolloutStatus({
  version,
  onChanged,
}: {
  version: RolloutVersion
  onChanged: () => void | Promise<void>
}) {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const [frame, setFrame] = useState(0)
  const [preview, setPreview] = useState<{
    frame: number
    agentview_png_base64: string
    wrist_png_base64: string
  } | null>(null)
  const pending = useRef<AbortController | null>(null)
  useEffect(() => {
    setFrame(0)
    setPreview(null)
    setError('')
    setBusy(false)
    return () => {
      pending.current?.abort()
    }
  }, [version.id])
  const showFrame = async (index: number) => {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    setError('')
    try {
      const value = await api<{ frame: number; agentview_png_base64: string; wrist_png_base64: string }>(
        `/data-asset-versions/${version.id}/rollout-preview?frame=${index}`,
        { signal: controller.signal },
      )
      if (!controller.signal.aborted) {
        setPreview(value)
        setFrame(index)
      }
    } catch (e) {
      if (!controller.signal.aborted) setError(errorMessage(e))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  const check = async () => {
    pending.current?.abort()
    const controller = new AbortController()
    pending.current = controller
    setBusy(true)
    setError('')
    try {
      await api(`/data-asset-versions/${version.id}/rollout-check`, { method: 'POST', signal: controller.signal })
      if (!controller.signal.aborted) await onChanged()
    } catch (e) {
      if (!controller.signal.aborted) setError(errorMessage(e))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  const report = version.rollout_binding?.report
  if (!report) return null
  return (
    <section className="registry-section">
      <h3>历史模型 rollout</h3>
      <p>
        {names[report.outcome] || report.outcome} · {report.steps} 个动作 / {report.frames} 个观测 · 策略 seed{' '}
        {report.policy_seed}
      </p>
      <p>
        上次文件检查（
        {version.last_checked_at ? new Date(version.last_checked_at).toLocaleString('zh-CN') : '时间未记录'}）：
        {version.availability} · 完整性 {version.integrity} · 格式 {version.readability}
      </p>
      <p>
        保存双相机、机器人状态、原始与执行动作、物理判据和 integration
        state。格式通过不代表成功示范、官方成绩或训练准入。
      </p>
      {!version.archived && (
        <p>
          <a className="button secondary" href={`/api/data-asset-versions/${version.id}/rollout-download`} download>
            下载完整数据集 ZIP
          </a>{' '}
          · 打包时独立核验全部文件，临时副本在下载结束或断开后清理。
        </p>
      )}
      <div className="generation-actions">
        <button
          type="button"
          className="button secondary"
          disabled={busy || version.archived}
          onClick={() => void showFrame(0)}
        >
          首帧双相机
        </button>
        <button
          type="button"
          className="button secondary"
          disabled={busy || version.archived}
          onClick={() => void showFrame(report.steps)}
        >
          末帧双相机
        </button>
        <label>
          观测帧编号
          <input
            aria-label="Rollout 观测帧编号"
            type="number"
            min={0}
            max={report.steps}
            value={frame}
            onChange={(e) => setFrame(Number(e.target.value))}
          />
        </label>
        <button
          type="button"
          className="button secondary"
          disabled={busy || version.archived || !Number.isInteger(frame) || frame < 0 || frame > report.steps}
          onClick={() => void showFrame(frame)}
        >
          预览指定帧
        </button>
      </div>
      {busy && <p role="status">正在检查并读取选中帧…</p>}
      {preview && (
        <div>
          <p>
            第 {preview.frame} / {report.steps} 帧 · 原数组保存模型输入方向；以下展示经 180° 逆转回原生相机方向。
          </p>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: '1rem' }}>
            <figure>
              <img
                width={256}
                height={256}
                src={`data:image/png;base64,${preview.agentview_png_base64}`}
                alt={`Rollout 第${preview.frame}帧场景相机`}
              />
              <figcaption>场景相机 · 原生显示方向</figcaption>
            </figure>
            <figure>
              <img
                width={256}
                height={256}
                src={`data:image/png;base64,${preview.wrist_png_base64}`}
                alt={`Rollout 第${preview.frame}帧腕部相机`}
              />
              <figcaption>腕部相机 · 原生显示方向</figcaption>
            </figure>
          </div>
        </div>
      )}
      <button
        type="button"
        className="button secondary"
        disabled={busy || version.archived}
        onClick={() => void check()}
      >
        {busy ? '独立 CPU 检查中…' : '重新校验与格式读回'}
      </button>
      {error && (
        <p role="alert" className="generation-error">
          {error}
        </p>
      )}
      <details>
        <summary>冻结身份与文件读回</summary>
        <p>
          模型 {report.model_id}
          <br />
          快照 <code>{report.snapshot_sha256}</code>
          <br />
          采集实现 <code>{report.implementation_sha256}</code>
        </p>
        {version.descriptor.files.map((file) => (
          <div key={file.path}>
            <a href={`/api/data-asset-versions/${version.id}/rollout-files/${file.path}`} download>
              {file.path}
            </a>{' '}
            · {mib(file.size_bytes || 0)}
          </div>
        ))}
      </details>
    </section>
  )
}
