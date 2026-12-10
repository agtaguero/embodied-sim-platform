import { lazy, Suspense, useEffect, useState } from 'react'
import { ArrowUpRight, Layers3 } from 'lucide-react'
import { api } from '../../shared/api'
import type { Reference, Resource } from './ResourceCenter'
import type { AssetThumbnailPreview } from './AssetThumbnail'
import { capabilityKey } from './asset-capabilities'

const AssetThumbnail = lazy(() => import('./AssetThumbnail'))
type SceneSummary = {
  resource: Reference
  status: string | null
  physics: string | null
  preview: AssetThumbnailPreview
}
const statusNames: Record<string, string> = {
  queued: '检查排队中',
  running: '检查中',
  failed: '检查失败',
  cancelled: '已取消',
  interrupted: '已中断',
}
function resultLabel(summary?: SceneSummary) {
  if (!summary) return '读取中…'
  if (!summary.status) return '尚未检查'
  if (summary.status === 'completed')
    return summary.physics === 'passed'
      ? '上次物理检查通过'
      : summary.physics === 'failed'
        ? '上次物理检查失败'
        : '物理未验证'
  return statusNames[summary.status] || summary.status
}
export default function SceneLibrary({
  items,
  onEdit,
  onDetails,
}: {
  items: Resource[]
  onEdit: (scene: Resource) => void
  onDetails: (scene: Resource) => void
}) {
  const [summaries, setSummaries] = useState<Record<string, SceneSummary>>({})
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const abort = new AbortController()
    setSummaries({})
    setError('')
    const references = items.map(({ kind, resource_id, version_id, content_sha256 }) => ({
      kind,
      resource_id,
      version_id,
      content_sha256,
    }))
    void api<{ items: SceneSummary[] }>('/scene-compositions/summaries', {
      method: 'POST',
      body: JSON.stringify({ references }),
      signal: abort.signal,
    })
      .then((result) => {
        if (abort.signal.aborted) return
        const values = Object.fromEntries(result.items.map((item) => [capabilityKey(item.resource), item]))
        if (references.some((ref) => !values[capabilityKey(ref)])) throw new Error('检查摘要缺少所选版本')
        setSummaries(values)
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setError(cause instanceof Error ? cause.message : '读取检查摘要失败')
      })
    return () => abort.abort()
  }, [items, retry])
  return (
    <div className="scene-library-list">
      {error && (
        <p role="alert" className="registry-error">
          {error}{' '}
          <button className="text-button" onClick={() => setRetry((n) => n + 1)}>
            重试
          </button>
        </p>
      )}
      {items.map((scene) => {
        const summary = summaries[capabilityKey(scene)]
        return (
          <article className="scene-library-row" key={scene.version_id}>
            <div className="scene-row-thumbnail">
              {summary?.preview ? (
                <Suspense fallback={<Layers3 size={20} />}>
                  <AssetThumbnail name={scene.name} preview={summary.preview} />
                </Suspense>
              ) : (
                <Layers3 size={20} aria-label="暂无场景预览" />
              )}
            </div>
            <div className="scene-row-title">
              <button className="text-button" onClick={() => onDetails(scene)}>
                {scene.name}
              </button>
              <small>
                v{scene.revision} · {Array.isArray(scene.data.objects) ? scene.data.objects.length : 0} 个对象
              </small>
            </div>
            <span className="scene-row-status">{error ? '状态读取失败' : resultLabel(summary)}</span>
            <button className="button secondary" onClick={() => onEdit(scene)}>
              打开编辑器 <ArrowUpRight size={14} />
            </button>
          </article>
        )
      })}
    </div>
  )
}
