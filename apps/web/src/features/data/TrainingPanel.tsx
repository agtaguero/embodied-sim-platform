import { useEffect, useRef, useState } from 'react'
import { api } from '../../shared/api'

type Options = {
  observation_keys: string[]
  observation_widths: Record<string, number>
  max_observation_width: number
  action_keys: string[]
  frames: number
  episodes: number
  input_identity: { sha256: string; dataset_sha256: string }
  resources: { cpu_slots: number; memory_mib: number; gpu_memory_mib: number; ephemeral_storage_mib: number }
  robot_control: Record<string, unknown>
  scope: string
}
type Training = {
  task_id: string
  revision: number
  status: string
  stop_reason?: string
  result_error?: string
  report?: {
    steps: number
    frames: number
    losses: { step: number; loss: number }[]
    reload_forward: { passed: boolean }
  }
  files?: { name: string; download_url: string; sha256: string; size_bytes: number; version_id: string }[]
}
const terminal = new Set(['SUCCEEDED', 'FAILED', 'CANCELLED', 'EXPIRED'])
const message = (error: unknown) => (error instanceof Error ? error.message : '训练请求失败')

export function TrainingPanel({ datasetId }: { datasetId: string }) {
  const [open, setOpen] = useState(false)
  const [exportId, setExportId] = useState('')
  const [options, setOptions] = useState<Options | null>(null)
  const [observations, setObservations] = useState<string[]>([])
  const [action, setAction] = useState('action')
  const [steps, setSteps] = useState(20)
  const [learningRate, setLearningRate] = useState(0.001)
  const [items, setItems] = useState<Training[]>([])
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const inFlight = useRef(false)
  const pending = useRef<{ body: string; key: string } | null>(null)
  const monitoring = useRef(false)
  const recordsVersion = useRef(0)
  const lifetime = useRef<AbortController | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    lifetime.current = controller
    monitoring.current = false
    recordsVersion.current += 1
    return () => controller.abort()
  }, [datasetId])
  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    let timer: number | undefined
    const read = async () => {
      const version = recordsVersion.current
      try {
        const result = await api<{ items: Training[] }>(`/trainings?dataset_id=${encodeURIComponent(datasetId)}`, {
          signal: controller.signal,
        })
        if (controller.signal.aborted || version !== recordsVersion.current) return
        setItems(result.items)
        setPollError('')
        monitoring.current = result.items.some((item) => !terminal.has(item.status))
        if (monitoring.current) timer = window.setTimeout(read, 1500)
      } catch (err) {
        if (!controller.signal.aborted && version === recordsVersion.current) {
          setPollError(message(err))
          if (monitoring.current) timer = window.setTimeout(read, 1500)
        }
      }
    }
    void read()
    return () => {
      controller.abort()
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [datasetId, open, refresh])
  const inspect = async () => {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setOptions(null)
    setError('')
    const signal = lifetime.current?.signal
    try {
      const result = await api<Options>(
        `/datasets/${encodeURIComponent(datasetId)}/training-options?export_id=${encodeURIComponent(exportId.trim())}`,
        { signal },
      )
      if (signal?.aborted) return
      setOptions(result)
      let width = 0
      setObservations(
        result.observation_keys.filter((key) => {
          const next = width + result.observation_widths[key]
          if (next > result.max_observation_width) return false
          width = next
          return true
        }),
      )
      setAction(result.action_keys[0])
    } catch (err) {
      if (!signal?.aborted) setError(message(err))
    } finally {
      inFlight.current = false
      if (!signal?.aborted) setBusy(false)
    }
  }
  const submit = async () => {
    if (!options || inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    const signal = lifetime.current?.signal
    const body = JSON.stringify({
      dataset_id: datasetId,
      export_id: exportId.trim(),
      observation_keys: observations,
      action_key: action,
      steps,
      learning_rate: learningRate,
      batch_size: 32,
      hidden_dim: 32,
      seed: 7,
    })
    if (pending.current?.body !== body) pending.current = { body, key: crypto.randomUUID() }
    try {
      const result = await api<Training>('/trainings', {
        method: 'POST',
        headers: { 'idempotency-key': pending.current.key },
        body,
        signal,
      })
      if (signal?.aborted) return
      // Retain a key only while the result is uncertain. A confirmed response
      // completes this submission; the next explicit submit is a new intent.
      pending.current = null
      recordsVersion.current += 1
      if (!terminal.has(result.status)) monitoring.current = true
      setItems((previous) => [result, ...previous.filter((item) => item.task_id !== result.task_id)])
      setRefresh((value) => value + 1)
    } catch (err) {
      if (!signal?.aborted) setError(message(err))
    } finally {
      inFlight.current = false
      if (!signal?.aborted) setBusy(false)
    }
  }
  const cancel = async (item: Training) => {
    if (inFlight.current) return
    inFlight.current = true
    setBusy(true)
    setError('')
    const signal = lifetime.current?.signal
    try {
      await api(`/trainings/${item.task_id}/cancel`, {
        method: 'POST',
        headers: { 'idempotency-key': crypto.randomUUID() },
        body: JSON.stringify({ expected_revision: item.revision }),
        signal,
      })
      if (!signal?.aborted) {
        recordsVersion.current += 1
        setRefresh((value) => value + 1)
      }
    } catch (err) {
      if (!signal?.aborted) setError(message(err))
    } finally {
      inFlight.current = false
      if (!signal?.aborted) setBusy(false)
    }
  }
  const observationWidth = options ? observations.reduce((total, key) => total + options.observation_widths[key], 0) : 0
  return (
    <details
      className="generation-data-operations"
      onToggle={(event) => {
        if (event.target === event.currentTarget) setOpen(event.currentTarget.open)
      }}
    >
      <summary>K3s 最小模型训练</summary>
      {open && (
        <>
          <p>使用当前数据集已导出的 LeRobot v3 训练包，训练数值观测到原始动作的行为克隆模型。仅使用 TRAIN 划分。</p>
          <p>训练器为 CPU 小型 MLP；批大小 32、隐藏维度 32、种子 7。不训练视觉策略，不代表机器人任务成功率。</p>
          <label>
            LeRobot v3 导出编号
            <input
              value={exportId}
              disabled={busy}
              placeholder="export-…"
              onChange={(event) => {
                setExportId(event.target.value)
                setOptions(null)
              }}
            />
          </label>
          <button
            className="button secondary"
            disabled={busy || !/^export-[0-9a-f]{32}$/.test(exportId.trim())}
            onClick={() => void inspect()}
          >
            检查训练输入
          </button>
          {options && (
            <>
              <p>
                {options.episodes} 条轨迹，{options.frames} 帧；ZIP SHA-256：{options.input_identity.sha256}
              </p>
              <p>
                请求 {options.resources.cpu_slots} CPU、{options.resources.memory_mib} MiB 内存、0 GPU；暂存{' '}
                {options.resources.ephemeral_storage_mib} MiB。
              </p>
              <fieldset>
                <legend>策略数值观测</legend>
                {options.observation_keys.map((key) => (
                  <label key={key} className="generation-observation-choice">
                    <input
                      type="checkbox"
                      disabled={busy}
                      checked={observations.includes(key)}
                      onChange={(event) => {
                        setObservations((previous) =>
                          event.target.checked ? [...previous, key] : previous.filter((value) => value !== key),
                        )
                      }}
                    />
                    {key} · {options.observation_widths[key]} 维
                  </label>
                ))}
              </fieldset>
              <p>
                已选择 {observationWidth} / {options.max_observation_width} 维数值观测。
              </p>
              {observationWidth > options.max_observation_width && (
                <p role="alert" className="generation-error">
                  所选观测超过训练器上限，请取消部分字段。
                </p>
              )}
              <label>
                原始动作字段
                <select disabled={busy} value={action} onChange={(event) => setAction(event.target.value)}>
                  {options.action_keys.map((key) => (
                    <option key={key}>{key}</option>
                  ))}
                </select>
              </label>
              <label>
                优化步数
                <input
                  type="number"
                  min={1}
                  max={1000}
                  value={steps}
                  disabled={busy}
                  onChange={(event) => setSteps(Number(event.target.value))}
                />
              </label>
              <label>
                学习率
                <input
                  type="number"
                  min={0.000001}
                  max={0.1}
                  step={0.001}
                  value={learningRate}
                  disabled={busy}
                  onChange={(event) => setLearningRate(Number(event.target.value))}
                />
              </label>
              <details>
                <summary>机器人与控制合同</summary>
                <pre>{JSON.stringify(options.robot_control, null, 2)}</pre>
              </details>
              <button
                className="button primary"
                disabled={
                  busy ||
                  !observations.length ||
                  !Number.isSafeInteger(observationWidth) ||
                  observationWidth > options.max_observation_width ||
                  !Number.isInteger(steps) ||
                  steps < 1 ||
                  steps > 1000 ||
                  !Number.isFinite(learningRate) ||
                  learningRate <= 0 ||
                  learningRate > 0.1
                }
                onClick={() => void submit()}
              >
                {busy ? '正在提交…' : '提交最小训练'}
              </button>
            </>
          )}
          {(error || pollError) && (
            <p role="alert" className="generation-error">
              {error || pollError}
            </p>
          )}
          <button className="text-button" disabled={busy} onClick={() => setRefresh((value) => value + 1)}>
            刷新训练记录
          </button>
          {items.map((item) => (
            <article key={item.task_id}>
              <p role="status">
                {item.task_id} · {item.status}
                {item.stop_reason ? ` · ${item.stop_reason}` : ''}
              </p>
              {item.result_error && (
                <p role="alert" className="generation-error">
                  {item.result_error}
                </p>
              )}
              {!terminal.has(item.status) && (
                <button
                  className="button secondary"
                  disabled={busy || item.status === 'CANCELLING'}
                  onClick={() => void cancel(item)}
                >
                  取消训练
                </button>
              )}
              {item.report && (
                <>
                  <p>
                    完成 {item.report.steps} 次真实优化更新，读取 {item.report.frames} 帧；checkpoint 重新加载前向：
                    {item.report.reload_forward.passed ? '通过' : '未通过'}。
                  </p>
                  <pre className="generation-logs">
                    {item.report.losses.map((row) => `step=${row.step} loss=${row.loss}`).join('\n')}
                  </pre>
                </>
              )}
              {item.files?.map((file) => (
                <p key={file.name}>
                  <a href={file.download_url} download>
                    {file.name}
                  </a>{' '}
                  · {file.size_bytes} 字节 · SHA-256 {file.sha256} · VersionId {file.version_id}
                </p>
              ))}
            </article>
          ))}
        </>
      )}
    </details>
  )
}
