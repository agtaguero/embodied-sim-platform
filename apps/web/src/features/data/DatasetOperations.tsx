import { useEffect, useState } from 'react'
import { Download, LoaderCircle } from 'lucide-react'
import { api } from '../../shared/api'
import TrainingExportDownload, { trainingExportReceipt, type TrainingExportReceipt } from './TrainingExportDownload'

type ExportOptions = {
  hdf5_available: boolean
  unavailable_reason?: string
  lerobot_v3: {
    supported: boolean
    available: boolean
    version: string
    reasons: string[]
    preserves: string
    reason?: string
    check?: { task_id: string; phase: string; refreshing: boolean; error?: string; retry_after_seconds?: number }
  }
  robomimic_hdf5: {
    supported: boolean
    reasons: string[]
    action_keys: string[]
    fields: Record<string, { shape: number[]; dtype: string }>
    profiles: unknown[]
    limitation: string
  }
}
type DeletionPreview = {
  dataset_id: string
  pinned: boolean
  can_delete: boolean
  reasons: string[]
  preview_sha256: string
  published_bytes: number
  file_count: number
  preserved: string[]
  scope: string
}
type RetentionPreview = {
  automatic_deletion: false
  candidate_count: number
  candidate_bytes: number
  items: { dataset_id: string; task_id: string; candidate: boolean; reasons: string[]; published_bytes: number }[]
  notice: string
}
const message = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const size = (value: number) => `${(value / 1024 ** 2).toFixed(1)} MiB`

export function DatasetOperations({ id, onDeleted }: { id: string; onDeleted: () => void }) {
  const [exportOpen, setExportOpen] = useState(false)
  const [options, setOptions] = useState<ExportOptions | null>(null)
  const [optionsError, setOptionsError] = useState('')
  const [format, setFormat] = useState('native_hdf5')
  const [action, setAction] = useState('')
  const [observations, setObservations] = useState<string[]>([])
  const [low, setLow] = useState('')
  const [high, setHigh] = useState('')
  const [receipt, setReceipt] = useState<TrainingExportReceipt | null>(null)
  const [preview, setPreview] = useState<DeletionPreview | null>(null)
  const [confirmation, setConfirmation] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const base = `/datasets/${encodeURIComponent(id)}`
  useEffect(() => {
    if (!exportOpen) return
    const controller = new AbortController()
    let timer: number | undefined
    let initial = true
    setOptions(null)
    setOptionsError('')
    const read = async () => {
      try {
        const value = await api<ExportOptions>(`${base}/export-options`, { signal: controller.signal })
        if (controller.signal.aborted) return
        if (value.unavailable_reason) {
          setOptions(null)
          setOptionsError(value.unavailable_reason)
          return
        }
        setOptions(value)
        if (initial) {
          const keys = value.robomimic_hdf5.action_keys
          setAction((current) => (keys.includes(current) ? current : keys[0] || ''))
        }
        initial = false
        const check = value.lerobot_v3.check
        if (check?.refreshing) timer = window.setTimeout(read, 1200)
        else if (check?.retry_after_seconds) timer = window.setTimeout(read, check.retry_after_seconds * 1000)
      } catch (err) {
        if (!controller.signal.aborted) setOptionsError(message(err))
      }
    }
    void read()
    return () => {
      controller.abort()
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [base, exportOpen])
  useEffect(() => {
    setReceipt(null)
  }, [format, action, observations, low, high])
  const exportData = async () => {
    setBusy(true)
    setError('')
    setReceipt(null)
    try {
      const bounds = (value: string) => {
        const parts = value.split(',').map((part) => part.trim())
        if (parts.some((part) => !part || !Number.isFinite(Number(part))))
          throw new Error('请填写逗号分隔的有限动作上下界')
        return parts.map(Number)
      }
      const result = await api<{ download_url: string; size_bytes?: number }>(`${base}/exports`, {
        method: 'POST',
        body: JSON.stringify({
          format,
          ...(format === 'robomimic_hdf5'
            ? { action_key: action, action_low: bounds(low), action_high: bounds(high), observation_keys: observations }
            : {}),
        }),
      })
      setReceipt(trainingExportReceipt(result, format))
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }
  const inspectDeletion = async () => {
    setBusy(true)
    setError('')
    setConfirmation('')
    try {
      setPreview(await api<DeletionPreview>(`${base}/deletion-preview`))
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }
  const pin = async () => {
    if (!preview) return
    setBusy(true)
    setError('')
    setConfirmation('')
    try {
      await api(`${base}/pin`, { method: 'PUT', body: JSON.stringify({ pinned: !preview.pinned }) })
      setPreview(await api<DeletionPreview>(`${base}/deletion-preview`))
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }
  const remove = async () => {
    if (!preview || confirmation !== id) return
    setBusy(true)
    setError('')
    try {
      await api(base, {
        method: 'DELETE',
        body: JSON.stringify({ confirm_dataset_id: confirmation, preview_sha256: preview.preview_sha256 }),
      })
      onDeleted()
    } catch (err) {
      setError(message(err))
      setPreview(null)
      setConfirmation('')
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="generation-data-operations">
      {error && (
        <p className="generation-error" role="alert">
          {error}
        </p>
      )}
      <details
        onToggle={(event) => {
          if (event.target === event.currentTarget) setExportOpen(event.currentTarget.open)
        }}
      >
        <summary>训练格式导出</summary>
        <p>格式选项来自发布摘要或轨迹元数据，仅供选择；实际导出会重新严格检查数据与兼容性。</p>
        <p>
          原样 HDF5 保存所有观测、控制和来源。LeRobot v3
          使用官方写入和读回，并附带原样数据。模型训练仍需匹配机器人与控制方式。
        </p>
        {exportOpen && optionsError && (
          <p className="generation-error" role="alert">
            {optionsError}
          </p>
        )}
        {exportOpen && !options && !optionsError && <p role="status">正在读取可用的导出格式…</p>}
        {exportOpen && options && (
          <>
            <div className="generation-form-grid">
              <label>
                格式
                <select disabled={busy} value={format} onChange={(event) => setFormat(event.target.value)}>
                  <option value="native_hdf5">原样 HDF5（完整数据合同）</option>
                  <option value="robomimic_hdf5" disabled={!options.robomimic_hdf5.supported}>
                    robomimic 离线 HDF5，显式动作映射
                  </option>
                  <option value="lerobot_v3" disabled={!options.lerobot_v3.supported}>
                    LeRobot v3，官方读回验证
                  </option>
                </select>
              </label>
            </div>
            {!options.hdf5_available && (
              <p className="generation-error">HDF5 导出暂不可用，请核对导出环境中的 h5py 依赖。</p>
            )}
            {!options.robomimic_hdf5.supported && <p>{options.robomimic_hdf5.reasons.join('；')}</p>}
            {!options.lerobot_v3.supported && <p>LeRobot v3：{options.lerobot_v3.reasons.join('；')}</p>}
            {format === 'lerobot_v3' && (
              <>
                <p>
                  {options.lerobot_v3.preserves}。密集控制保留原维度；特权状态单独保存。原始时间以纳秒字段为准，标准
                  timestamp 使用帧序与标称频率。导出不会改变训练/验证/测试划分。
                </p>
                {options.lerobot_v3.check?.refreshing ? (
                  <p role="status">
                    正在检查 CPU 导出镜像 · {options.lerobot_v3.check.task_id} · {options.lerobot_v3.check.phase}
                  </p>
                ) : (
                  !options.lerobot_v3.available && (
                    <p className="generation-error">{options.lerobot_v3.reason || '独立 LeRobot 导出环境尚未安装。'}</p>
                  )
                )}
              </>
            )}
            {format === 'robomimic_hdf5' && (
              <>
                <p>
                  每个实际控制维度映射到 [-1, 1]；超界动作会被拒绝，不裁剪。部署时必须按导出文件记录的上下界逆变换。
                </p>
                <div className="generation-form-grid">
                  <label>
                    实际动作字段
                    <select value={action} disabled={busy} onChange={(event) => setAction(event.target.value)}>
                      {options.robomimic_hdf5.action_keys.map((key) => (
                        <option key={key}>{key}</option>
                      ))}
                    </select>
                  </label>
                  <label>
                    动作下界（原单位，逗号分隔）
                    <input
                      value={low}
                      disabled={busy}
                      onChange={(event) => setLow(event.target.value)}
                      placeholder="例如 -2.8, -1.7, -1"
                    />
                  </label>
                  <label>
                    动作上界（原单位，逗号分隔）
                    <input
                      value={high}
                      disabled={busy}
                      onChange={(event) => setHigh(event.target.value)}
                      placeholder="例如 2.8, 1.7, 1"
                    />
                  </label>
                </div>
                <fieldset>
                  <legend>策略观测字段（必须明确选择）</legend>
                  {Object.keys(options.robomimic_hdf5.fields)
                    .filter((key) => key.startsWith('obs__'))
                    .map((key) => (
                      <label className="generation-observation-choice" key={key}>
                        <input
                          type="checkbox"
                          checked={observations.includes(key)}
                          disabled={busy}
                          onChange={(event) =>
                            setObservations((previous) =>
                              event.target.checked ? [...previous, key] : previous.filter((value) => value !== key),
                            )
                          }
                        />
                        {key}
                      </label>
                    ))}
                </fieldset>
                <details>
                  <summary>核对控制单位、关节顺序与数据规格</summary>
                  <pre className="generation-logs">{JSON.stringify(options.robomimic_hdf5.profiles, null, 2)}</pre>
                </details>
              </>
            )}
            <div className="generation-actions">
              <button
                className="button secondary"
                disabled={
                  busy ||
                  (format === 'lerobot_v3'
                    ? !options.lerobot_v3.available || !options.lerobot_v3.supported
                    : !options.hdf5_available) ||
                  (format === 'robomimic_hdf5' && (!low || !high || !observations.length))
                }
                onClick={() => void exportData()}
              >
                {busy ? <LoaderCircle size={14} className="spin" /> : <Download size={14} />}生成导出文件
              </button>
            </div>
          </>
        )}
        {exportOpen && <TrainingExportDownload receipt={receipt} />}
      </details>
      <details>
        <summary>保留与删除</summary>
        <p>删除前检查当前引用与文件范围。固定保留的数据集、仍被派生数据或活动作业使用的数据集不能删除。</p>
        <button className="button secondary" disabled={busy} onClick={() => void inspectDeletion()}>
          检查保留状态与删除范围
        </button>
        {preview && (
          <>
            <p>
              {preview.scope}：{preview.file_count} 个文件，{size(preview.published_bytes)}。
            </p>
            <p>继续保留：{preview.preserved.join('；')}。</p>
            <button className="text-button" disabled={busy} onClick={() => void pin()}>
              {preview.pinned ? '取消固定保留' : '固定保留此数据集'}
            </button>
            {!preview.can_delete && <p role="status">{preview.reasons.join('；')}</p>}
            {preview.can_delete && (
              <div className="generation-form-grid">
                <label className="generation-wide">
                  输入完整 ID 确认永久删除：{id}
                  <input
                    value={confirmation}
                    disabled={busy}
                    onChange={(event) => setConfirmation(event.target.value)}
                    autoComplete="off"
                  />
                </label>
                <button
                  className="button secondary"
                  disabled={busy || confirmation !== id}
                  onClick={() => void remove()}
                >
                  永久删除已发布数据集
                </button>
              </div>
            )}
          </>
        )}
      </details>
    </div>
  )
}

export function DatasetRetention({ onSelect }: { onSelect: (id: string) => void }) {
  const [days, setDays] = useState(30)
  const [keep, setKeep] = useState(1)
  const [preview, setPreview] = useState<RetentionPreview | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const inspect = async () => {
    setBusy(true)
    setError('')
    setPreview(null)
    try {
      setPreview(
        await api<RetentionPreview>('/dataset-retention/preview', {
          method: 'POST',
          body: JSON.stringify({ older_than_days: days, keep_latest_per_task_split: keep }),
        }),
      )
    } catch (err) {
      setError(message(err))
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="generation-body">
      <details>
        <summary>数据保留策略预览</summary>
        <p>不会自动删除数据。预览会保留测试集、固定版本、引用中的版本，以及每个任务与划分的最近版本。</p>
        <div className="generation-form-grid">
          <label>
            仅考虑早于多少天的版本
            <input
              type="number"
              min={0}
              max={36500}
              value={days}
              disabled={busy}
              onChange={(event) => {
                setDays(Number(event.target.value))
                setPreview(null)
              }}
            />
          </label>
          <label>
            每个任务与划分至少保留几个版本
            <input
              type="number"
              min={1}
              max={10000}
              value={keep}
              disabled={busy}
              onChange={(event) => {
                setKeep(Number(event.target.value))
                setPreview(null)
              }}
            />
          </label>
        </div>
        <button
          className="button secondary"
          disabled={
            busy ||
            !Number.isInteger(days) ||
            days < 0 ||
            days > 36500 ||
            !Number.isInteger(keep) ||
            keep < 1 ||
            keep > 10000
          }
          onClick={() => void inspect()}
        >
          预览保留建议
        </button>
        {error && (
          <p className="generation-error" role="alert">
            {error}
          </p>
        )}
        {preview && (
          <>
            <p>
              {preview.notice}。可检查 {preview.candidate_count} 个版本，已发布文件共 {size(preview.candidate_bytes)}。
            </p>
            <ul>
              {preview.items.map((item) => (
                <li key={item.dataset_id}>
                  <button className="text-button" onClick={() => onSelect(item.dataset_id)}>
                    {item.dataset_id}
                  </button>{' '}
                  / {item.candidate ? '可进入单版本删除预览' : item.reasons.join('；')}
                </li>
              ))}
            </ul>
          </>
        )}
      </details>
    </div>
  )
}
