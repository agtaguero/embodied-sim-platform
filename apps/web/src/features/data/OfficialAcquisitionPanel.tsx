import { useEffect, useRef, useState } from 'react'
import { Download, RefreshCw, X } from 'lucide-react'
import { api } from '../../shared/api'
import { useDataDraft } from './data-workspace-state'

type Check = {
  checked_at?: string
  integrity: string
  readability: string
  archive_readability?: string
  episodes?: number | null
  task_result: string
  obtained_by?: string
  format_scope?: string
  errors?: string[]
}
type Operation = {
  id: string
  status: string
  error?: string | null
  received_bytes?: number
  network_received_bytes?: number
  network_reserved_bytes?: number
  elapsed_seconds: number
  attempts: number
  size_bytes: number
  result?: Check
  limits: { max_network_bytes: number; max_seconds: number }
}
type Version = {
  id: string
  archived: boolean
  format_notice?: string
  official_binding?: { file_name: string }
  last_official_check?: Check
  descriptor: { publication: { kind: string }; files: { size_bytes: number | null; format: string }[] }
}
const active = (value: Operation | null) => !!value && ['QUEUED', 'RUNNING', 'CANCELLING'].includes(value.status)
const states: Record<string, string> = {
  QUEUED: '等待获取',
  RUNNING: '正在获取与检查',
  CANCELLING: '正在取消并保存进度',
  CANCELLED: '已取消，保留进度',
  READY: '原文件已获取',
  FAILED: '获取未完成',
}
const checks: Record<string, string> = {
  PASSED: '通过',
  FAILED: '未通过',
  NOT_CHECKED: '未检查',
  NOT_SUPPORTED: '尚未适配轨迹检查',
}
const mb = (value: number) => (value / 1024 ** 2).toFixed(1) + ' MiB'
const errorText = (value: unknown) => (value instanceof Error ? value.message : '请求失败')

export default function OfficialAcquisitionPanel({ version, onChanged }: { version: Version; onChanged: () => void }) {
  const [operation, setOperation] = useState<Operation | null>(null)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [network, setNetwork] = useDataDraft('official:network:' + version.id, 0)
  const [storage, setStorage] = useDataDraft(
    'official:storage:' + version.id,
    Math.max(512, Math.ceil((3 * (version.descriptor.files[0]?.size_bytes || 0)) / 1024 ** 2)),
  )
  const [seconds, setSeconds] = useDataDraft('official:seconds:' + version.id, 600)
  const key = useRef<{ body: string; key: string } | null>(null)
  const callback = useRef(onChanged)
  callback.current = onChanged
  const official = version.descriptor.publication.kind === 'OFFICIAL_RELEASE'
  useEffect(() => {
    if (!official) {
      setLoading(false)
      return
    }
    const controller = new AbortController()
    void api<{ items: Operation[] }>(`/data-asset-versions/${encodeURIComponent(version.id)}/acquisitions`, {
      signal: controller.signal,
    })
      .then((result) => {
        if (!controller.signal.aborted) setOperation(result.items[0] || null)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(errorText(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [version.id, official])
  const operationId = operation?.id
  const polling = active(operation)
  useEffect(() => {
    if (!operationId || !polling) return
    const controller = new AbortController()
    let timer = 0
    const id = operationId
    const poll = async () => {
      let again = true
      try {
        const result = await api<Operation>(`/official-acquisitions/${encodeURIComponent(id)}`, {
          signal: controller.signal,
        })
        if (controller.signal.aborted) return
        setOperation(result)
        setError('')
        again = active(result)
        if (!again) callback.current()
      } catch (err) {
        if (!controller.signal.aborted) setError(errorText(err))
      }
      if (again && !controller.signal.aborted) timer = window.setTimeout(() => void poll(), 1500)
    }
    timer = window.setTimeout(() => void poll(), 300)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [operationId, polling])
  if (!official) return null
  const command = async (action: 'acquire' | 'cancel' | 'retry' | 'check') => {
    setBusy(true)
    setError('')
    try {
      let path = '',
        body = '{}',
        headers: Record<string, string> = {}
      if (action === 'acquire') {
        path = '/official-acquisitions'
        body = JSON.stringify({
          version_id: version.id,
          max_network_bytes: Math.round(network * 1024 ** 2),
          max_storage_bytes: Math.round(storage * 1024 ** 2),
          max_expanded_bytes: Math.round(storage * 1024 ** 2),
          minimum_free_bytes: 256 * 1024 ** 2,
          max_seconds: seconds,
          max_requests: 512,
        })
        if (key.current?.body !== body) key.current = { body, key: crypto.randomUUID() }
        headers = { 'Idempotency-Key': key.current.key }
      } else if (action === 'check') path = `/data-asset-versions/${encodeURIComponent(version.id)}/check-official`
      else if (operation) path = `/official-acquisitions/${encodeURIComponent(operation.id)}/${action}`
      if (path) setOperation(await api<Operation>(path, { method: 'POST', body, headers }))
    } catch (err) {
      setError(errorText(err))
    } finally {
      setBusy(false)
    }
  }
  const report = operation?.result || version.last_official_check
  return (
    <section className="registry-composition-preview" aria-label="获取官方原文件">
      <h4>获取官方原文件</h4>
      <p>
        按已登记的固定版本获取并检查，优先复用经过完整 SHA-256
        校验的本机缓存。原文件与轨迹格式分别检查；本操作不产生原生任务成功证明。
      </p>
      <p>
        固定原文件：{mb(version.descriptor.files[0]?.size_bytes || 0)} ·{' '}
        {version.descriptor.files[0]?.format.toUpperCase()}
        {version.descriptor.files[0]?.format === 'tar' && ' · 当前支持归档结构检查，轨迹内容适配待接入'}
      </p>
      {loading && <p role="status">正在读取获取记录…</p>}
      {!operation && !loading && (
        <div className="registry-form">
          <label>
            网络上限（MiB）
            <input
              type="number"
              aria-label="官方获取网络上限"
              min={0}
              max={32768}
              value={network}
              disabled={busy}
              onChange={(e) => setNetwork(Number(e.target.value))}
            />
            <small>0 表示仅使用已有缓存。</small>
          </label>
          <label>
            存储与解压上限（MiB）
            <input
              type="number"
              min={1}
              max={32768}
              value={storage}
              disabled={busy}
              onChange={(e) => setStorage(Number(e.target.value))}
            />
          </label>
          <label>
            累计时间上限（秒）
            <input
              type="number"
              min={1}
              max={14400}
              value={seconds}
              disabled={busy}
              onChange={(e) => setSeconds(Number(e.target.value))}
            />
          </label>
          <div className="registry-wide">
            <button
              className="button primary"
              disabled={
                busy || version.archived || !Number.isInteger(seconds) || seconds < 1 || network < 0 || storage < 1
              }
              onClick={() => void command('acquire')}
            >
              <Download size={15} />
              获取并检查官方原文件
            </button>
          </div>
        </div>
      )}
      {operation && (
        <div role="status">
          <strong>{states[operation.status] || operation.status}</strong>
          <p>
            本操作已接收 {mb(operation.network_received_bytes || 0)} / 网络上限 {mb(operation.limits.max_network_bytes)}
            ；累计预留 {mb(operation.network_reserved_bytes || 0)}。已执行 {operation.attempts} 次，累计{' '}
            {operation.elapsed_seconds.toFixed(1)} 秒 / {operation.limits.max_seconds} 秒。
          </p>
          {operation.received_bytes !== undefined && (
            <p>
              传输检查点：{mb(operation.received_bytes)} / {mb(operation.size_bytes)}
            </p>
          )}
          {operation.error && <p className="registry-error">{operation.error}</p>}
          <div className="registry-actions">
            {active(operation) && (
              <button
                className="button secondary"
                disabled={busy || operation.status === 'CANCELLING'}
                onClick={() => void command('cancel')}
              >
                <X size={14} />
                取消获取
              </button>
            )}
            {['FAILED', 'CANCELLED'].includes(operation.status) && (
              <button
                className="button secondary"
                disabled={busy || version.archived}
                onClick={() => void command('retry')}
              >
                <RefreshCw size={14} />
                按原预算继续
              </button>
            )}
            {operation.status === 'READY' && (
              <button
                className="button secondary"
                disabled={busy || version.archived}
                onClick={() => void command('check')}
              >
                <RefreshCw size={14} />
                重新核验原文件
              </button>
            )}
          </div>
          <small>重试保留同一来源版本、传输进度和累计预算。失败记录与原始缓存保留。</small>
        </div>
      )}
      {version.format_notice && <p role="status">{version.format_notice}</p>}
      {report && (
        <>
          <strong>
            上次完成的检查 · {report.checked_at ? new Date(report.checked_at).toLocaleString('zh-CN') : '时间未记录'}
          </strong>
          <p>本次查询未重新核验文件；可按需发起独立检查。</p>
          <dl className="registry-metadata">
            <dt>完整性</dt>
            <dd>{checks[report.integrity] || report.integrity}</dd>
            <dt>归档结构</dt>
            <dd>{checks[report.archive_readability || 'NOT_CHECKED']}</dd>
            <dt>轨迹格式</dt>
            <dd>
              {checks[report.readability] || report.readability}
              {report.episodes != null && ` · ${report.episodes} 条轨迹`}
            </dd>
            <dt>任务结果</dt>
            <dd>本次未验证</dd>
            <dt>获取方式</dt>
            <dd>
              {report.obtained_by === 'SOURCE_REUSE'
                ? '复用正式源数据'
                : report.obtained_by === 'CACHE_REUSE'
                  ? '复用已核验缓存'
                  : report.obtained_by === 'FIXED_HTTPS'
                    ? '固定官方地址传输'
                    : '已绑定原文件复核'}
            </dd>
          </dl>
          {report.errors?.map((item, i) => (
            <p key={i} className="registry-error">
              {item}
            </p>
          ))}
        </>
      )}
      {version.official_binding && !version.archived && (
        <a
          className="button secondary"
          href={`/api/data-asset-versions/${encodeURIComponent(version.id)}/official-file`}
          download={version.official_binding.file_name}
        >
          <Download size={15} />
          读回官方原文件
        </a>
      )}
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
    </section>
  )
}
