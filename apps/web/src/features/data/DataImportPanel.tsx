import { useEffect, useRef, useState } from 'react'
import { fetchApi } from '../../shared/api'
import { LoaderCircle, Upload } from 'lucide-react'
import type { GenerationNavigation } from '../generation/generation-navigation'
import { dataReturnParams } from './data-workspace-state'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import { shown } from '../../shared/display'

export default function DataImportPanel({
  navigation,
  showNotice,
}: {
  navigation?: GenerationNavigation | null
  showNotice: (text: string, error?: boolean) => void
}) {
  const route = useWorkspaceRoute()
  const [file, setFile] = useState<File | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])
  const select = (value?: File) => {
    setError('')
    setFile(null)
    if (!value) return
    if (!value.name.toLowerCase().endsWith('.zip')) {
      setError('请选择平台示范格式的 ZIP 文件。')
      return
    }
    if (value.size > 512 * 1024 ** 2) {
      setError('单个 ZIP 不能超过 512 MiB，请拆分后导入。')
      return
    }
    setFile(value)
  }
  const upload = async () => {
    if (!file || request.current) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    try {
      const response = await fetchApi('/api/datasets/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/zip' },
        body: file,
        signal: controller.signal,
      })
      const value = await response.json()
      if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : '示范数据校验失败')
      if (typeof value.id !== 'string' || !value.id)
        throw new Error('服务没有返回有效数据集，请刷新数据集列表核对导入结果。')
      if (controller.signal.aborted) return
      showNotice(
        value.data_asset_registration_error
          ? `数据已导入，但资产关联失败：${value.data_asset_registration_error}。数据文件已保留，请在数据集详情重试关联，无需重复导入。`
          : '数据已导入并通过格式检查；原生任务结果尚未验证。',
        !!value.data_asset_registration_error,
      )
      navigateWorkspace('data', 'datasets', { ...dataReturnParams(route), dataset_id: value.id })
    } catch (err) {
      if (!controller.signal.aborted) setError(err instanceof Error ? err.message : '导入失败，请重试。')
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (request.current === controller) request.current = null
    }
  }
  return (
    <section className="registry-panel" aria-label="导入示范数据">
      <div className="registry-panel-header">
        <h2>导入示范数据</h2>
        <a className="text-button" href={workspaceHref('data', 'sources')}>
          返回来源管理
        </a>
      </div>
      <div className="registry-panel-body">
        <p>上传平台示范格式的 ZIP，检查轨迹与文件后进入数据集。导入不启动模型，也不代表原生任务成功。</p>
        {navigation?.entrypoint.kind === 'dataset_import' && (
          <p className="generation-entry-notice">
            来源任务：{navigation.task_name}。实际任务与控制格式将按数据包内容核对。
          </p>
        )}
        <p className="registry-section-note">单个文件上限 512 MiB；官方数据获取请使用来源管理中的官方来源入口。</p>
        <label className="registry-field">
          示范 ZIP
          <input
            aria-label="示范 ZIP"
            type="file"
            accept=".zip,application/zip"
            disabled={busy}
            onChange={(event) => select(event.target.files?.[0])}
          />
        </label>
        {file && (
          <p>
            {shown(file.name)} / {(file.size / 1024 ** 2).toFixed(1)} MiB
          </p>
        )}
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        <div className="registry-actions">
          <button className="button primary" disabled={!file || busy} onClick={() => void upload()}>
            {busy ? <LoaderCircle size={15} className="spin" /> : <Upload size={15} />}{' '}
            {busy ? '正在导入并检查…' : '确认导入'}
          </button>
        </div>
      </div>
    </section>
  )
}
