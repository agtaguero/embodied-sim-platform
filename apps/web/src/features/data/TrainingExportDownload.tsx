import { useEffect, useRef, useState } from 'react'
import { fetchApi, readJsonResponse } from '../../shared/api'
import { downloadFilename } from '../../shared/downloads'

const exportPath = '/api/dataset-exports/'
const exportId = /^export-[0-9a-f]{32}$/
const bufferLimit = 16 * 1024 ** 2
const zip = 'application/zip'
const hdf5 = 'application/x-hdf5'

export type TrainingExportReceipt = { id: string; size?: number; format: string }

export function trainingExportReceipt(
  result: { download_url: string; size_bytes?: number },
  format: string,
): TrainingExportReceipt {
  const path = result.download_url
  if (typeof path !== 'string' || !path.startsWith(exportPath) || !exportId.test(path.slice(exportPath.length))) {
    throw new Error('服务未返回可读取的导出编号')
  }
  const size = Number.isSafeInteger(result.size_bytes) ? result.size_bytes : undefined
  return { id: path.slice(exportPath.length), size, format }
}

async function readExactBytes(body: ReadableStream<Uint8Array> | null, size: number) {
  if (!body) throw new Error('服务未返回导出文件内容')
  const data = new Uint8Array(size)
  const reader = body.getReader()
  let offset = 0
  try {
    for (;;) {
      const { done, value } = await reader.read().catch(() => {
        throw new Error('传输中断，可重新读取原导出文件')
      })
      if (done) break
      if (offset + value.byteLength > size) throw new Error('实际文件大小与声明不一致')
      data.set(value, offset)
      offset += value.byteLength
    }
  } finally {
    reader.releaseLock()
  }
  if (offset !== size) throw new Error('实际文件大小与声明不一致')
  return data
}

type Prepared = { id: string; url: string; filename: string; bytes: number; sha256?: string; manual: boolean }

export default function TrainingExportDownload({ receipt }: { receipt: TrainingExportReceipt | null }) {
  const input = useRef<HTMLInputElement>(null)
  const request = useRef<AbortController | null>(null)
  const manualError = useRef(false)
  const receiptKey = JSON.stringify([receipt?.id, receipt?.size, receipt?.format])
  const [scope, setScope] = useState(receiptKey)
  const [previous, setPrevious] = useState('')
  const [confirmedPrevious, setConfirmedPrevious] = useState<{ id: string; scope: string } | null>(null)
  const [prepared, setPrepared] = useState<Prepared | null>(null)
  const [pending, setReading] = useState(false)
  const [error, setError] = useState('')
  const [handedOff, setHandedOff] = useState<'manual' | 'generated' | null>(null)
  const previousId = previous.trim()
  // A new receipt must never render a previous receipt's save link, even before
  // the effect has cancelled its request and released its object URL.
  const current = scope === receiptKey
  const reading = current && pending
  const previousAvailable = current && confirmedPrevious?.scope === receiptKey && confirmedPrevious.id === previousId

  useEffect(() => {
    setScope(receiptKey)
    setPrepared(null)
    setConfirmedPrevious(null)
    setReading(false)
    setError('')
    setHandedOff(null)
    return () => {
      request.current?.abort()
      request.current = null
    }
  }, [receiptKey])
  useEffect(
    () => () => {
      if (prepared) URL.revokeObjectURL(prepared.url)
    },
    [prepared],
  )

  const prepare = async (id: string, generated?: TrainingExportReceipt) => {
    if (request.current) return
    manualError.current = !generated
    setError('')
    setHandedOff(null)
    if (!exportId.test(id)) {
      setError('请输入有效导出编号，格式为 export- 加 32 位小写十六进制字符。')
      input.current?.focus()
      return
    }
    const controller = new AbortController()
    request.current = controller
    setPrepared(null)
    if (!generated) setConfirmedPrevious(null)
    setReading(true)
    let response: Response | undefined
    try {
      response = await fetchApi(exportPath + id, {
        mode: 'same-origin',
        credentials: 'same-origin',
        redirect: 'error',
        cache: 'no-store',
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      const mime = response.headers.get('Content-Type')?.split(';', 1)[0].trim().toLowerCase()
      if (!response.ok && mime === 'application/json') await readJsonResponse(response)
      if (response.status !== 200) throw new Error(`读取导出失败（HTTP ${response.status}）`)
      if ((mime !== zip && mime !== hdf5) || (generated && mime !== (generated.format === 'lerobot_v3' ? zip : hdf5))) {
        throw new Error('服务未返回预期的 ZIP 或 HDF5 导出文件')
      }
      // A manually entered ID is only a candidate until its response is a file.
      // The later direct stream remains browser-owned and is not byte-verified here.
      if (!generated) setConfirmedPrevious({ id, scope: receiptKey })
      const length = response.headers.get('Content-Length')
      const bytes = length === null ? generated?.size : Number(length)
      if (bytes === undefined || bytes > bufferLimit) {
        throw new Error('文件大小未知或超过 16 MiB，请使用浏览器流式下载。')
      }
      if (!Number.isSafeInteger(bytes) || bytes < 1 || (generated?.size !== undefined && bytes !== generated.size)) {
        throw new Error('导出文件大小与服务回执不一致')
      }
      const disposition = response.headers.get('Content-Disposition')
      const filename = downloadFilename(disposition, `${id}.${mime === zip ? 'zip' : 'hdf5'}`)
      const data = await readExactBytes(response.body, bytes)
      const digest = globalThis.crypto?.subtle && (await globalThis.crypto.subtle.digest('SHA-256', data))
      const sha256 = digest && Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
      if (!controller.signal.aborted) {
        setPrepared({
          id,
          filename,
          bytes,
          sha256,
          manual: !generated,
          url: URL.createObjectURL(new Blob([data], { type: mime })),
        })
      }
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '无法读取导出文件')
    } finally {
      void response?.body?.cancel().catch(() => {})
      if (request.current === controller) request.current = null
      if (!controller.signal.aborted) setReading(false)
    }
  }

  const stream = (id: string, label: string, manual = false) => (
    <a
      className="button secondary"
      href={exportPath + id}
      download
      onClick={() => setHandedOff(manual ? 'manual' : 'generated')}
    >
      {label}
    </a>
  )
  return (
    <>
      {receipt && (
        <>
          <p>
            导出编号 <code>{receipt.id}</code>
          </p>
          <div className="generation-actions">
            {receipt.size !== undefined && receipt.size > 0 && receipt.size <= bufferLimit ? (
              <button
                type="button"
                className="button secondary"
                disabled={reading}
                onClick={() => void prepare(receipt.id, receipt)}
              >
                {receipt.format === 'lerobot_v3' ? '准备下载 LeRobot v3 ZIP' : '准备下载 HDF5'}
              </button>
            ) : null}
            {!reading && stream(receipt.id, '流式下载刚生成的文件')}
          </div>
        </>
      )}
      <form
        onSubmit={(event) => {
          event.preventDefault()
          void prepare(previousId)
        }}
      >
        <label className="generation-wide">
          已有导出编号
          <input
            ref={input}
            value={previous}
            onChange={(event) => {
              setPrevious(event.target.value)
              setConfirmedPrevious(null)
              if (prepared?.manual) setPrepared(null)
              if (handedOff === 'manual') setHandedOff(null)
              if (manualError.current) setError('')
            }}
            placeholder="export-…"
            autoComplete="off"
            spellCheck={false}
            disabled={reading}
          />
        </label>
        <div className="generation-actions">
          <button type="submit" className="button secondary" disabled={reading || !previousId}>
            核对已有导出
          </button>
          {!reading && previousAvailable && stream(previousId, '流式下载已有文件', true)}
        </div>
      </form>
      {!reading && (receipt || previousAvailable) && <p>流式下载由浏览器直接接收，页面不校验其大小或 SHA-256。</p>}
      {reading && <p role="status">正在读取并核对导出文件…</p>}
      {current && error && (
        <p role="alert" className="generation-error">
          {error}
        </p>
      )}
      {current && prepared && (
        <div>
          <p role="status">
            已收到 {prepared.bytes.toLocaleString('zh-CN')} 字节 · <code>{prepared.id}</code>
          </p>
          {prepared.sha256 && (
            <p>
              SHA-256 <code>{prepared.sha256}</code>
            </p>
          )}
          <a
            className="button primary"
            href={prepared.url}
            download={prepared.filename}
            onClick={() => setHandedOff(prepared.manual ? 'manual' : 'generated')}
          >
            保存 {prepared.filename}
          </a>
        </div>
      )}
      {current && handedOff && <p role="status">下载已交给浏览器，请在下载记录中查看。</p>}
    </>
  )
}
