import { fetchApi, readJsonResponse } from '../../shared/api'

type Transfer = { encoding: 'identity' | 'deflate'; size_bytes: number; sha256: string; part_bytes: number }
export type VisualFile = { path: string; size_bytes: number; sha256: string; url: string; transfer?: Transfer }
export type DownloadProgress = (received: number, total: number) => void

// Mirrors the visual bundle budgets enforced by the catalogue.
const maxFile = 32 * 1024 ** 2
const maxBundle = 128 * 1024 ** 2
class Interrupted extends Error {}

async function readInto(
  stream: ReadableStream<Uint8Array>,
  target: Uint8Array,
  signal: AbortSignal,
  advance?: (bytes: number) => void,
) {
  const reader = stream.getReader()
  let offset = 0
  try {
    for (;;) {
      signal.throwIfAborted()
      const { done, value } = await reader.read()
      if (done) break
      if (offset + value.length > target.length) throw new Error('模型文件长度超过清单')
      target.set(value, offset)
      offset += value.length
      advance?.(value.length)
    }
    if (offset !== target.length) throw new Interrupted('模型文件传输不完整')
  } catch (error) {
    await reader.cancel().catch(() => {})
    throw error
  } finally {
    reader.releaseLock()
  }
}

async function verify(bytes: ArrayBuffer, sha: string, path: string) {
  const digest = new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))
  if (Array.from(digest, (v) => v.toString(16).padStart(2, '0')).join('') !== sha)
    throw new Error('模型文件摘要不符：' + path)
}

export async function downloadBenchmarkFiles(files: VisualFile[], signal: AbortSignal, progress: DownloadProgress) {
  const totalRaw = files.reduce((size, f) => size + f.size_bytes, 0)
  if (files.length > 512 || totalRaw > maxBundle) throw new Error('模型文件超出预览预算')
  const entries = files.map((file) => {
    const { transfer } = file
    if (!Number.isSafeInteger(file.size_bytes) || file.size_bytes < 0 || file.size_bytes > maxFile)
      throw new Error('无效的模型文件长度')
    if (
      transfer &&
      (!['deflate', 'identity'].includes(transfer.encoding) ||
        !Number.isSafeInteger(transfer.size_bytes) ||
        transfer.size_bytes < 0 ||
        transfer.size_bytes > file.size_bytes ||
        (transfer.encoding === 'identity' && transfer.size_bytes !== file.size_bytes) ||
        !Number.isSafeInteger(transfer.part_bytes) ||
        transfer.part_bytes < 64 * 1024 ||
        transfer.part_bytes > maxFile)
    )
      throw new Error('无效的模型分段清单')
    const packed = transfer?.encoding === 'deflate' && typeof DecompressionStream === 'undefined' ? undefined : transfer
    return { file, packed, size: packed?.size_bytes ?? file.size_bytes }
  })
  const total = entries.reduce((sum, entry) => sum + entry.size, 0)
  const result = new Map<string, ArrayBuffer>()
  const jobs: (() => Promise<void>)[] = []
  const stop = new AbortController()
  const active = stop.signal
  const cancel = () => stop.abort(signal.reason)
  let received = 0
  const advance = (delta: number) => {
    received += delta
    if (!active.aborted) progress(received, total)
  }
  progress(0, total)
  for (const { file, packed, size } of entries.sort((a, b) => b.size - a.size)) {
    const partBytes = packed?.part_bytes ?? Math.max(1, size)
    const parts = Math.max(1, Math.ceil(size / partBytes))
    let remaining = parts
    let buffer: Uint8Array<ArrayBuffer> | undefined
    for (let part = 0; part < parts; part++) {
      jobs.push(async () => {
        active.throwIfAborted()
        buffer ??= new Uint8Array(size)
        const target = buffer.subarray(part * partBytes, (part + 1) * partBytes)
        const url = packed ? file.url + '&part=' + part : file.url
        const acceptGzip = packed?.encoding === 'identity' && typeof DecompressionStream !== 'undefined'
        for (let attempt = 0; ; attempt++) {
          let written = 0
          try {
            const response = await fetchApi(url, {
              signal: active,
              credentials: 'same-origin',
              redirect: 'error',
              headers: acceptGzip ? { Accept: 'application/gzip, application/octet-stream' } : undefined,
            })
            if ([502, 503, 504, 520, 521, 522, 523, 524].includes(response.status)) {
              await response.body?.cancel()
              throw new Interrupted('HTTP ' + response.status)
            }
            if (!response.ok) await readJsonResponse(response)
            if (!response.body) throw new Interrupted('模型响应没有文件内容')
            const stream =
              acceptGzip && response.headers.get('content-type') === 'application/gzip'
                ? response.body.pipeThrough(new DecompressionStream('gzip'))
                : response.body
            await readInto(stream, target, active, (n) => {
              written += n
              advance(n)
            })
            break
          } catch (error) {
            active.throwIfAborted()
            if (!(error instanceof TypeError || error instanceof Interrupted)) throw error
            if (!packed || attempt > 0)
              throw new Error('模型文件传输中断：' + file.path + '（' + (part + 1) + '/' + parts + '）', {
                cause: error,
              })
            advance(-written)
          }
        }
        if (--remaining) return
        let data = buffer.buffer
        if (packed?.encoding === 'deflate') {
          await verify(data, packed.sha256, file.path)
          const decoded = new Uint8Array(file.size_bytes)
          const stream = new Blob([data]).stream().pipeThrough(new DecompressionStream('deflate'))
          await readInto(stream, decoded, active)
          data = decoded.buffer
        }
        await verify(data, file.sha256, file.path)
        active.throwIfAborted()
        result.set(file.path, data)
        buffer = undefined
      })
    }
  }
  let next = 0
  signal.throwIfAborted()
  signal.addEventListener('abort', cancel, { once: true })
  try {
    await Promise.all(
      Array.from({ length: Math.min(4, jobs.length) }, async () => {
        while (next < jobs.length) await jobs[next++]()
      }),
    )
  } catch (error) {
    stop.abort()
    throw error
  } finally {
    signal.removeEventListener('abort', cancel)
  }
  return result
}
