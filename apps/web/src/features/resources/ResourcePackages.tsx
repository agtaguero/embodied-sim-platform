import { useRef, useState } from 'react'
import { Download, LoaderCircle, Package, Upload } from 'lucide-react'
import { api, fetchApi } from '../../shared/api'
import type { Resource } from './ResourceCenter'
import './ResourcePackages.css'
import { shown } from '../../shared/display'

const PACKAGE_LIMIT = 1024 * 1024 * 1024 + 16 * 1024 * 1024
const errorMessage = (error: unknown) => (error instanceof Error ? error.message : '资源包操作失败')
const size = (bytes: number) =>
  bytes < 1024
    ? `${bytes} B`
    : bytes < 1024 * 1024
      ? `${(bytes / 1024).toFixed(1)} KiB`
      : `${(bytes / 1024 / 1024).toFixed(1)} MiB`
type TransferProps = {
  busy: boolean
  onBusy: (busy: boolean) => void
  showNotice: (message: string, error?: boolean) => void
}
type ImportResult = {
  roots: Resource[]
  imported_versions: number
  existing_versions: number
  blob_count: number
  byte_count: number
}

async function responseError(response: Response): Promise<string> {
  const value = (await response.json().catch(() => null)) as {
    detail?: unknown
    message?: string
    error?: string
  } | null
  const detail =
    typeof value?.detail === 'string'
      ? value.detail
      : Array.isArray(value?.detail)
        ? value.detail
            .map((item) => (typeof item?.msg === 'string' ? item.msg : ''))
            .filter(Boolean)
            .join('；')
        : value?.detail &&
            typeof value.detail === 'object' &&
            'message' in value.detail &&
            typeof value.detail.message === 'string'
          ? value.detail.message
          : ''
  return detail || value?.message || value?.error || `资源包下载失败（HTTP ${response.status}）`
}

function downloadFilename(disposition: string | null, fallback: string): string {
  const encoded = disposition?.match(/filename\*\s*=\s*UTF-8''([^;]+)/i)?.[1]
  const plain = disposition?.match(/filename\s*=\s*(?:"([^"]*)"|([^;]+))/i)
  let filename = plain?.[1] || plain?.[2] || fallback
  if (encoded) {
    try {
      filename = decodeURIComponent(encoded.trim())
    } catch {
      filename = fallback
    }
  }
  return filename.trim().replace(/[\\/\x00-\x1f\x7f]/g, '_') || fallback
}

export function ResourcePackageExport({ resource, busy, onBusy, showNotice }: TransferProps & { resource: Resource }) {
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [result, setResult] = useState('')
  const download = async () => {
    if (busy) return
    onBusy(true)
    setError('')
    setResult('')
    setProgress('正在核对固定版本及依赖文件，并准备 ZIP…')
    try {
      const response = await fetchApi(
        `/api/resource-packages/${encodeURIComponent(resource.resource_id)}/versions/${encodeURIComponent(resource.version_id)}/export`,
      )
      if (!response.ok) throw new Error(await responseError(response))
      if (!response.headers.get('Content-Type')?.toLowerCase().includes('application/zip')) {
        await response.body?.cancel()
        throw new Error('服务端未返回 ZIP 资源包，请重试')
      }
      const length = Number(response.headers.get('Content-Length'))
      if (length > PACKAGE_LIMIT) {
        await response.body?.cancel()
        throw new Error('资源包超过 1 GiB + 16 MiB 上限')
      }
      setProgress('正在接收 ZIP；浏览器需要暂存完整资源包…')
      const blob = await response.blob()
      if (!blob.size || blob.size > PACKAGE_LIMIT)
        throw new Error(blob.size ? '资源包超过 1 GiB + 16 MiB 上限' : '服务端返回了空资源包')
      const filename = downloadFilename(
        response.headers.get('Content-Disposition'),
        `${resource.kind}-${resource.resource_id}-v${resource.revision}.resource-package.zip`,
      )
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = filename
      document.body.appendChild(link)
      link.click()
      link.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
      const note = `已准备 v${resource.revision} 的完整资源包（${size(blob.size)}），已交给浏览器下载`
      setResult(note)
      showNotice(note)
    } catch (err) {
      const note = errorMessage(err)
      setError(note)
      showNotice(note, true)
    } finally {
      onBusy(false)
      setProgress('')
    }
  }
  return (
    <section className="resource-package" aria-label="完整资源包导出">
      <div className="resource-package-heading">
        <h3>
          <Package size={17} />
          完整资源包
        </h3>
        <button type="button" className="button secondary" disabled={busy} onClick={() => void download()}>
          <Download size={14} />
          导出完整资源包 ZIP
        </button>
      </div>
      <p className="registry-section-note">
        导出当前 v{resource.revision}{' '}
        及全部固定依赖的元数据与实际文件。场景、任务和实例也会带上所依赖的资产文件；缺失或损坏的文件会阻止导出。
      </p>
      <p className="registry-section-note">
        检查记录、原生验证证据和执行资格不随包迁移。ZIP 上限为 1 GiB + 16
        MiB；浏览器需要暂存完整包，大包下载受可用内存限制。
      </p>
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      {progress && (
        <p className="resource-package-progress" role="status">
          <LoaderCircle size={15} className="spin" />
          {progress}
        </p>
      )}
      {result && (
        <p className="resource-package-result" role="status">
          {result}
        </p>
      )}
    </section>
  )
}

export function ResourcePackageImport({
  busy,
  onBusy,
  showNotice,
  onImported,
}: TransferProps & { onImported: (resource: Resource) => void }) {
  const [file, setFile] = useState<File | null>(null)
  const [error, setError] = useState('')
  const [progress, setProgress] = useState('')
  const [result, setResult] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const choose = (selected?: File) => {
    setFile(null)
    setError('')
    setResult('')
    if (!selected) return
    if (!selected.size || selected.size > PACKAGE_LIMIT) {
      setError(selected.size ? 'ZIP 资源包不能超过 1 GiB + 16 MiB' : '请选择非空的 ZIP 资源包')
      if (inputRef.current) inputRef.current.value = ''
      return
    }
    setFile(selected)
  }
  const importPackage = async () => {
    if (busy || !file) return
    onBusy(true)
    setError('')
    setResult('')
    setProgress('正在上传 ZIP，并核对全部版本、依赖和文件摘要…')
    try {
      const imported = await api<ImportResult>('/resource-packages/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/zip' },
        body: file,
      })
      const root = imported.roots[0]
      if (!root) throw new Error('服务端未返回导入的根资源，请刷新资源列表核对结果')
      setFile(null)
      if (inputRef.current) inputRef.current.value = ''
      onImported(root)
      const note = `完整资源包已导入：新增 ${imported.imported_versions} 个版本，复用 ${imported.existing_versions} 个版本，核对 ${imported.blob_count} 个文件内容（${size(imported.byte_count)}）。已打开「${shown(root.name)}」v${root.revision}。`
      setResult(note)
      showNotice(note)
    } catch (err) {
      const note = errorMessage(err)
      setError(note)
      showNotice(note, true)
    } finally {
      onBusy(false)
      setProgress('')
    }
  }
  return (
    <section className="registry-panel" aria-label="完整资源包导入">
      <div className="registry-panel-header">
        <h3>导入完整资源包</h3>
        <Package size={18} />
      </div>
      <div className="registry-panel-body">
        <p className="registry-section-note">
          选择本平台导出的 ZIP，恢复根资源及全部固定依赖的元数据和实际文件，保留资源 ID、版本 ID
          与内容摘要。重复导入会复用相同版本和文件；身份冲突、依赖不完整或文件损坏会拒绝导入。
        </p>
        <p className="registry-section-note">
          检查记录、原生验证证据和执行资格不随包迁移，导入后需在本平台重新检查与验证。ZIP 上限为 1 GiB + 16 MiB。
        </p>
        <div className="resource-package-import-controls">
          <label htmlFor="resource-package-file">选择完整资源包 ZIP</label>
          <input
            id="resource-package-file"
            ref={inputRef}
            type="file"
            accept=".zip,application/zip"
            disabled={busy}
            onChange={(event) => choose(event.currentTarget.files?.[0])}
          />
          <button
            type="button"
            className="button primary"
            disabled={busy || !file}
            onClick={() => void importPackage()}
          >
            <Upload size={14} />
            导入完整资源包
          </button>
        </div>
        {file && (
          <p className="registry-section-note">
            已选择 {shown(file.name)} / {size(file.size)}
          </p>
        )}
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        {progress && (
          <p className="resource-package-progress" role="status">
            <LoaderCircle size={15} className="spin" />
            {progress}
          </p>
        )}
        {result && (
          <p className="resource-package-result" role="status">
            {result}
          </p>
        )}
      </div>
    </section>
  )
}
