import '../resources/resource-generation.css'
import { useEffect, useState } from 'react'
import { api } from '../../shared/api'
import { navigateWorkspace, useWorkspaceRoute } from '../../shared/workspace-navigation'
import { useDataDraft } from './data-workspace-state'
import { readableDatasetName } from './data-asset-browser'
import InvalidDatasetNotice from './InvalidDatasetNotice'

type Dataset = {
  id: string
  name?: string
  sha256: string
  status: string
  accepted_episodes: number
  task_id: string
  created_at: string
  recipe_id?: string
  source_archive_sha256?: string
}
type Props = {
  busy: boolean
  onBusy: (value: boolean) => void
  onLinked: (assetId: string, versionId: string) => void
  showNotice: (message: string, error?: boolean) => void
  revision: number
}
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败')

export default function PublishedDatasetLinker({ busy, onBusy, onLinked, showNotice, revision }: Props) {
  const [items, setItems] = useState<Dataset[] | null>(null)
  const [invalidIds, setInvalidIds] = useState<string[]>([])
  const [selected, setSelected] = useDataDraft('link-dataset:selected', '')
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    setItems(null)
    setInvalidIds([])
    setError('')
    void api<{ items: Dataset[]; invalid_dataset_ids: string[] }>('/datasets', { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return
        const available = result.items.filter(
          (item) => ['READY', 'PARTIAL'].includes(item.status) && item.accepted_episodes > 0,
        )
        setItems(available)
        setInvalidIds(result.invalid_dataset_ids || [])
        setSelected((current) => (available.some((item) => item.id === current) ? current : ''))
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err))
      })
    return () => controller.abort()
  }, [revision, attempt, setSelected])
  return (
    <section className="registry-panel" aria-label="关联已发布数据集">
      <div className="registry-panel-header">
        <h3>关联已发布数据集</h3>
      </div>
      <div className="registry-panel-body">
        <p>为现有数据集建立独立的数据资产版本。服务端核对清单、文件摘要和轨迹读回；重复关联返回已有资产。</p>
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        <InvalidDatasetNotice ids={invalidIds} />
        {items === null && error ? (
          <button className="button secondary" disabled={busy} onClick={() => setAttempt((value) => value + 1)}>
            重新读取数据集
          </button>
        ) : items === null ? (
          <p role="status">正在读取已发布数据集…</p>
        ) : items.length ? (
          <form
            className="registry-toolbar"
            onSubmit={(event) => {
              event.preventDefault()
              const dataset = items.find((item) => item.id === selected)
              if (!dataset) return
              onBusy(true)
              setError('')
              void api<{ id: string; latest_version: { id: string } }>('/data-assets/from-dataset', {
                method: 'POST',
                body: JSON.stringify({ dataset_id: dataset.id, manifest_sha256: dataset.sha256 }),
              })
                .then((asset) => {
                  onLinked(asset.id, asset.latest_version.id)
                  showNotice('数据集已核验并关联数据资产')
                })
                .catch((err) => {
                  setError(failure(err))
                  showNotice(failure(err), true)
                })
                .finally(() => onBusy(false))
            }}
          >
            <label>
              已发布的数据集
              <select
                aria-label="已发布的数据集"
                value={selected}
                disabled={busy}
                onChange={(event) => setSelected(event.target.value)}
              >
                <option value="">选择已发布的数据集</option>
                {items.map((item) => (
                  <option value={item.id} key={item.id}>
                    {readableDatasetName(item)} / {item.accepted_episodes} 条，{item.id}
                  </option>
                ))}
              </select>
            </label>
            <button className="button secondary" disabled={busy || !selected}>
              核验并关联数据资产
            </button>
          </form>
        ) : (
          <p>暂无含轨迹的已发布数据集。</p>
        )}
      </div>
    </section>
  )
}

export type ManagedVersion = {
  id: string
  managed_binding?: { dataset_id: string; manifest_sha256: string }
  last_integrity_check?: unknown
  current_availability?: string
  errors?: string[]
  last_checked_at?: string | null
}

export function ManagedDatasetStatus({
  version,
  busy,
  onBusy,
  onChecked,
  showNotice,
}: {
  version: ManagedVersion
  busy: boolean
  onBusy: (value: boolean) => void
  onChecked: () => void
  showNotice: Props['showNotice']
}) {
  const [error, setError] = useState('')
  const route = useWorkspaceRoute()
  if (!version.managed_binding) return null
  return (
    <div className="resource-generation-result" aria-label="托管数据检查">
      <p>
        关联数据集：<code>{version.managed_binding.dataset_id}</code>
      </p>
      <p className="registry-section-note">
        显示上次检查结果；本次查询不重新读取全部文件。执行与导出另行检查，可按需重新核验。
      </p>
      {version.errors?.map((reason) => (
        <p key={reason}>{reason}</p>
      ))}
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      <div className="registry-actions">
        <button
          className="button secondary"
          disabled={busy}
          onClick={() => {
            onBusy(true)
            setError('')
            void api(`/data-asset-versions/${encodeURIComponent(version.id)}/check-managed`, {
              method: 'POST',
              body: '{}',
            })
              .then(() => {
                onChecked()
                showNotice('已保存独立读回检查结果')
              })
              .catch((err) => setError(failure(err)))
              .finally(() => onBusy(false))
          }}
        >
          重新核验托管文件
        </button>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() =>
            navigateWorkspace('data', 'datasets', {
              ...Object.fromEntries(route.params),
              version_id: version.id,
              tab: 'trajectories',
            })
          }
        >
          查看轨迹与导出
        </button>
      </div>
      <details>
        <summary>上次完整检查</summary>
        <pre>{JSON.stringify(version.last_integrity_check || {}, null, 2)}</pre>
      </details>
    </div>
  )
}
