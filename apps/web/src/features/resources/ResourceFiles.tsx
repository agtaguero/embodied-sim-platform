import { useEffect, useState } from 'react'
import { Download, FileCheck2, LoaderCircle, RefreshCw } from 'lucide-react'
import { api, fetchApi } from '../../shared/api'
import type { Reference, Resource } from './ResourceCenter'
import './ResourceFiles.css'

export type FileDeclaration = { path: string; size_bytes: number; sha256: string }
export type PendingFile = FileDeclaration & { file: File }
type StoredFile = FileDeclaration & { status: 'available' | 'missing' | 'corrupt'; reason?: string }
type FileStatus = {
  resource: Reference
  entrypoint: string | null
  files: StoredFile[]
  complete: boolean
  limits: { file_bytes: number; total_bytes: number }
}
type FileCheck = {
  id: string
  resource: Reference
  created_at: string
  checker_sha256: string
  status: 'passed' | 'failed' | 'unsupported'
  format: string
  integrity: 'passed' | 'failed'
  error?: string
  inspection?: {
    declarations_truncated?: boolean
    profile: unknown
    dependencies: unknown
    document_properties: unknown
    limitations: unknown
  }
  native_execution: false
}
const FILE_LIMIT = 256 * 1024 * 1024
const TOTAL_LIMIT = 1024 * 1024 * 1024
const errorMessage = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const fileBase = (resource: Reference) =>
  `/resource-files/${encodeURIComponent(resource.resource_id)}/versions/${encodeURIComponent(resource.version_id)}`
const contentPath = (resource: Reference, path: string) =>
  `${fileBase(resource)}/content?${new URLSearchParams({ path })}`
const size = (bytes: number) =>
  bytes < 1024
    ? `${bytes} B`
    : bytes < 1024 * 1024
      ? `${(bytes / 1024).toFixed(1)} KiB`
      : `${(bytes / 1024 / 1024).toFixed(1)} MiB`
const statusLabel = { available: '可读回', missing: '未上传', corrupt: '内容不符' }
const checkLabel = { passed: '静态检查通过', failed: '检查失败', unsupported: '格式暂不支持' }

export async function readResourceFiles(files: File[], onProgress: (value: string) => void): Promise<PendingFile[]> {
  if (files.length > 512) throw new Error('每个版本最多声明 512 个文件')
  if (files.reduce((sum, file) => sum + file.size, 0) > TOTAL_LIMIT) throw new Error('所选文件总量不能超过 1 GiB')
  if (!crypto.subtle) throw new Error('当前浏览器无法计算 SHA-256，请使用 HTTPS 或本机地址打开平台')
  const paths = new Set<string>()
  const result: PendingFile[] = []
  for (const [index, file] of files.entries()) {
    // Folder selection treats the selected directory itself as the resource root.
    const path = file.webkitRelativePath ? file.webkitRelativePath.split('/').slice(1).join('/') : file.name
    if (
      !path ||
      path.length > 500 ||
      /[\\:\x00-\x1f\x7f]/.test(path) ||
      path.split('/').some((part) => !part || part.startsWith('.'))
    )
      throw new Error(`文件路径无效：${path}。请选择不含隐藏目录或特殊路径的资源文件`)
    if (paths.has(path)) throw new Error(`文件路径重复：${path}`)
    if (file.size > FILE_LIMIT) throw new Error(`${path} 超过单文件 256 MiB 上限`)
    paths.add(path)
    onProgress(`正在计算摘要 ${index + 1} / ${files.length}：${path}`)
    const digest = await crypto.subtle.digest('SHA-256', await file.arrayBuffer())
    const sha256 = Array.from(new Uint8Array(digest), (byte) => byte.toString(16).padStart(2, '0')).join('')
    result.push({ path, size_bytes: file.size, sha256, file })
  }
  return result
}

export function ResourceFileInputs({
  disabled,
  onSelect,
  prefix = '',
}: {
  disabled: boolean
  onSelect: (files: File[]) => void
  prefix?: string
}) {
  const choose = (input: HTMLInputElement) => {
    const files = Array.from(input.files || [])
    input.value = ''
    if (files.length) onSelect(files)
  }
  return (
    <div className="resource-file-inputs">
      <label>
        {prefix}选择资源文件
        <input type="file" multiple disabled={disabled} onChange={(event) => choose(event.currentTarget)} />
      </label>
      <label>
        {prefix}选择资源文件夹
        <input
          type="file"
          multiple
          {...{ webkitdirectory: '' }}
          disabled={disabled}
          onChange={(event) => choose(event.currentTarget)}
        />
      </label>
    </div>
  )
}

export async function uploadResourceFiles(
  resource: Reference,
  files: PendingFile[],
  onProgress: (value: string) => void,
) {
  const failures: string[] = []
  let uploaded = 0
  for (const [index, item] of files.entries()) {
    onProgress(`正在上传 ${index + 1} / ${files.length}：${item.path}`)
    try {
      await api<StoredFile>(contentPath(resource, item.path), {
        method: 'PUT',
        headers: { 'Content-Type': 'application/octet-stream' },
        body: item.file,
      })
      uploaded++
    } catch (error) {
      failures.push(`${item.path}：${errorMessage(error)}`)
    }
  }
  return { uploaded, failures }
}

export function ResourceFiles({
  resource,
  busy,
  onBusy,
  showNotice,
}: {
  resource: Resource
  busy: boolean
  onBusy: (busy: boolean) => void
  showNotice: (message: string, error?: boolean) => void
}) {
  const [status, setStatus] = useState<FileStatus | null>(null)
  const [checks, setChecks] = useState<FileCheck[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [revision, setRevision] = useState(0)
  const base = fileBase(resource)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    void Promise.all([
      api<FileStatus>(base, { signal: controller.signal }),
      api<{ items: FileCheck[] }>(`${base}/checks`, { signal: controller.signal }),
    ])
      .then(([files, history]) => {
        if (!controller.signal.aborted) {
          setStatus(files)
          setChecks(history.items)
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(errorMessage(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [base, revision])
  const act = async (action: () => Promise<void>) => {
    onBusy(true)
    setError('')
    try {
      await action()
    } catch (err) {
      setError(errorMessage(err))
      showNotice(errorMessage(err), true)
    } finally {
      onBusy(false)
      setProgress('')
    }
  }
  const resume = async (files: File[]) => {
    if (!status) return
    const selected = await readResourceFiles(files, setProgress)
    const matched = new Set<string>()
    const uploads = selected.map((item) => {
      let declared = status.files.find((entry) => entry.path === item.path)
      if (!declared) {
        const candidates = status.files.filter(
          (entry) =>
            entry.path.split('/').at(-1) === item.file.name &&
            entry.sha256 === item.sha256 &&
            entry.size_bytes === item.size_bytes,
        )
        if (candidates.length === 1) declared = candidates[0]
      }
      if (!declared) throw new Error(`${item.path} 无法匹配此固定版本的声明；请选取原文件夹，或登记新版本`)
      if (declared.sha256 !== item.sha256 || declared.size_bytes !== item.size_bytes)
        throw new Error(`${declared.path} 与此版本的 SHA-256 / 字节数不符，请选择原始文件或登记新版本`)
      if (matched.has(declared.path)) throw new Error(`重复匹配 ${declared.path}，请按原始目录选择文件`)
      matched.add(declared.path)
      return { ...item, path: declared.path }
    })
    const result = await uploadResourceFiles(resource, uploads, setProgress)
    setRevision((value) => value + 1)
    if (result.failures.length)
      throw new Error(
        `已上传 ${result.uploaded} 个文件；${result.failures.length} 个失败，可重新选择文件补传。${result.failures.join('；')}`,
      )
    showNotice(`已上传 ${result.uploaded} 个文件到 v${resource.revision}，服务端已核对字节数与 SHA-256`)
  }
  const download = async (file: StoredFile) => {
    const url = `/api${contentPath(resource, file.path)}`
    // Check access and availability from the headers only; the browser then streams
    // the file to disk instead of holding up to 256 MiB in page memory.
    const controller = new AbortController()
    const response = await fetchApi(url, { signal: controller.signal })
    if (!response.ok) {
      const detail = (await response.json().catch(() => null)) as { detail?: unknown } | null
      throw new Error(typeof detail?.detail === 'string' ? detail.detail : `文件读回失败（HTTP ${response.status}）`)
    }
    controller.abort()
    const link = document.createElement('a')
    link.href = url
    link.download = file.path.split('/').at(-1) || 'resource-file'
    link.click()
    showNotice(`已开始下载 ${file.path}`)
  }
  return (
    <section className="resource-files" aria-label="资源文件与静态检查">
      <div className="resource-files-heading">
        <h3>资源文件与静态检查</h3>
        <button
          type="button"
          className="button secondary"
          disabled={busy || loading}
          onClick={() => {
            setError('')
            setRevision((value) => value + 1)
          }}
        >
          <RefreshCw size={14} />
          刷新文件状态
        </button>
      </div>
      <p className="registry-section-note">
        操作固定为 v{resource.revision} · <code>{resource.version_id}</code>
        。文件上传核对大小和摘要；静态检查读取入口文档及依赖声明，不代表引擎加载、3D 预览或执行通过。
      </p>
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      {progress && (
        <p className="resource-files-progress" role="status">
          <LoaderCircle size={15} className="spin" />
          {progress}
        </p>
      )}
      {loading ? (
        <p role="status">正在读取文件状态…</p>
      ) : (
        status && (
          <>
            <p className="resource-files-summary">
              {status.complete ? '声明文件已齐全' : '声明文件尚未齐全'} ·{' '}
              {status.files.filter((file) => file.status === 'available').length} / {status.files.length} 个可读回
              <br />
              入口：<code>{status.entrypoint || '未声明'}</code>
            </p>
            {status.files.length ? (
              <>
                <div className="registry-table-wrap">
                  <table className="registry-table resource-files-table">
                    <thead>
                      <tr>
                        <th>路径 / 摘要</th>
                        <th>大小</th>
                        <th>文件状态</th>
                        <th>读回</th>
                      </tr>
                    </thead>
                    <tbody>
                      {status.files.map((file) => (
                        <tr key={file.path}>
                          <td>
                            <code>{file.path}</code>
                            {file.path === status.entrypoint && <span className="registry-chip">入口</span>}
                            <details>
                              <summary>SHA-256</summary>
                              <code>{file.sha256}</code>
                            </details>
                          </td>
                          <td>{size(file.size_bytes)}</td>
                          <td>
                            <span className={`resource-file-status ${file.status}`}>{statusLabel[file.status]}</span>
                            {file.reason && <small>{file.reason}</small>}
                          </td>
                          <td>
                            <button
                              type="button"
                              className="button secondary"
                              aria-label={`下载 ${file.path}`}
                              disabled={busy || file.status !== 'available'}
                              onClick={() => void act(() => download(file))}
                            >
                              <Download size={14} />
                              下载
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                <ResourceFileInputs
                  prefix="补传："
                  disabled={busy || loading}
                  onSelect={(files) => void act(() => resume(files))}
                />
                <p className="registry-section-note">
                  补传只接受与本版本声明完全一致的文件；文件夹以所选目录为根保留内部相对路径。单文件上限{' '}
                  {size(status.limits.file_bytes)}，版本总量上限 {size(status.limits.total_bytes)}。
                </p>
              </>
            ) : (
              <p className="registry-section-note">本版本没有文件声明。可基于此版本登记修改并选择实际文件。</p>
            )}
            <div className="registry-actions">
              <button
                type="button"
                className="button secondary"
                disabled={busy || loading || !status.files.length}
                onClick={() =>
                  void act(async () => {
                    setProgress('正在读取文件并运行静态检查…')
                    const result = await api<FileCheck>(`${fileBase(resource)}/checks`, { method: 'POST' })
                    setChecks((previous) => [result, ...previous.filter((item) => item.id !== result.id)].slice(0, 20))
                    setRevision((value) => value + 1)
                    showNotice(`${checkLabel[result.status]}；未执行原生引擎`, result.status === 'failed')
                  })
                }
              >
                <FileCheck2 size={15} />
                运行文件静态检查
              </button>
            </div>
          </>
        )
      )}
      <div className="resource-check-history">
        <h4>最近静态检查 · {checks.length} 次</h4>
        {!checks.length ? (
          <p className="registry-section-note">暂无检查记录；上传完成后可主动检查。</p>
        ) : (
          checks.map((check, index) => (
            <details key={check.id} open={index === 0}>
              <summary>
                <span className={`resource-file-status ${check.status}`}>{checkLabel[check.status]}</span> ·{' '}
                {new Date(check.created_at).toLocaleString('zh-CN', { hour12: false })}
                {index === 0 ? ' · 最近一次' : ''}
              </summary>
              <dl className="registry-metadata">
                <dt>文件完整性</dt>
                <dd>{check.integrity === 'passed' ? '通过' : '失败'}</dd>
                <dt>格式</dt>
                <dd>{check.format}</dd>
                <dt>检查 ID</dt>
                <dd>
                  <code>{check.id}</code>
                </dd>
                <dt>检查器摘要</dt>
                <dd>
                  <code>{check.checker_sha256}</code>
                </dd>
                <dt>原生执行</dt>
                <dd>未执行</dd>
              </dl>
              {check.error && <p className="registry-error">{check.error}</p>}
              {check.inspection && (
                <>
                  <h5>检查配置与依赖</h5>
                  <pre>
                    {pretty({
                      profile: check.inspection.profile,
                      declarations_truncated: check.inspection.declarations_truncated ?? false,
                      dependencies: check.inspection.dependencies,
                    })}
                  </pre>
                  <h5>文档属性</h5>
                  <pre>{pretty(check.inspection.document_properties)}</pre>
                  <h5>检查限制</h5>
                  <pre>{pretty(check.inspection.limitations)}</pre>
                </>
              )}
            </details>
          ))
        )}
      </div>
    </section>
  )
}
