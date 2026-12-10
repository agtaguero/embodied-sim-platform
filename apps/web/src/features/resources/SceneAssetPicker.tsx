import { useEffect, useMemo, useState } from 'react'
import { ChevronLeft, ChevronRight, Plus, Search } from 'lucide-react'
import { api } from '../../shared/api'
import AssetThumbnail from './AssetThumbnail'
import { assetTypes, capabilityKey } from './asset-capabilities'
import type { AssetCapabilityPage, AssetCapabilitySummary, AssetType } from './asset-capabilities'
import { declaredPrimitive } from './fixed-asset-model'
import type { Resource } from './ResourceCenter'

type Props = {
  assets: Resource[]
  loading: boolean
  disabled: boolean
  nextId: string
  selectedId?: string
  onAdd: (asset: Resource, nodeId?: string) => boolean
  onReplace: (asset: Resource) => void
}
const pageSize = 8
const label = (asset: Resource) => assetTypes[asset.data.asset_type as AssetType] || String(asset.data.asset_type)
const message = (cause: unknown) => (cause instanceof Error ? cause.message : '无法读取资产版本')

export default function SceneAssetPicker({ assets, loading, disabled, nextId, selectedId, onAdd, onReplace }: Props) {
  const [query, setQuery] = useState(''),
    [type, setType] = useState(''),
    [page, setPage] = useState(0)
  const [expanded, setExpanded] = useState(false),
    [choice, setChoice] = useState(''),
    [version, setVersion] = useState(''),
    [nodeId, setNodeId] = useState('')
  const [summaries, setSummaries] = useState<Record<string, AssetCapabilitySummary>>({})
  const [versions, setVersions] = useState<Resource[]>([]),
    [error, setError] = useState(''),
    [summaryError, setSummaryError] = useState('')
  const filtered = useMemo(() => {
    const term = query.trim().toLocaleLowerCase()
    return assets.filter(
      (asset) =>
        (!type || asset.data.asset_type === type) &&
        [asset.name, asset.description, asset.resource_id, label(asset), ...asset.tags].some((text) =>
          text.toLocaleLowerCase().includes(term),
        ),
    )
  }, [assets, query, type])
  const pages = Math.max(1, Math.ceil(filtered.length / pageSize)),
    index = Math.min(page, pages - 1)
  const visible = useMemo(() => filtered.slice(index * pageSize, (index + 1) * pageSize), [filtered, index])
  const current = visible.find((asset) => asset.resource_id === choice) || visible[0]
  const currentId = current?.resource_id
  const fixed = versions.find((asset) => asset.resource_id === currentId && asset.version_id === version)
  useEffect(() => {
    const controller = new AbortController()
    setSummaryError('')
    setSummaries({})
    if (visible.length)
      void api<AssetCapabilityPage>('/asset-capabilities/summaries', {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({
          references: visible.map(({ kind, resource_id, version_id, content_sha256 }) => ({
            kind,
            resource_id,
            version_id,
            content_sha256,
          })),
        }),
      })
        .then((result) => {
          if (!controller.signal.aborted)
            setSummaries(Object.fromEntries(result.items.map((item) => [capabilityKey(item.resource), item])))
        })
        .catch((cause) => {
          if (!controller.signal.aborted) setSummaryError(message(cause))
        })
    return () => controller.abort()
  }, [visible])
  useEffect(() => {
    setVersions([])
    setVersion('')
    setError('')
    if (!expanded || !currentId) return
    const controller = new AbortController()
    void api<{ items: Resource[] }>(`/resources/${encodeURIComponent(currentId)}/versions`, {
      signal: controller.signal,
    })
      .then(({ items }) => {
        if (!controller.signal.aborted) {
          setVersions(items)
          setVersion(items[0]?.version_id || '')
        }
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setError(message(cause))
      })
    return () => controller.abort()
  }, [expanded, currentId])
  return (
    <div className="scene-project-picker">
      <label className="scene-asset-search">
        <Search size={15} aria-hidden="true" />
        <input
          type="search"
          aria-label="搜索场景资产"
          placeholder="搜索资产名称或标签"
          value={query}
          onChange={(e) => {
            setQuery(e.target.value)
            setPage(0)
          }}
        />
      </label>
      <div className="scene-picker-count">
        <select
          aria-label="筛选场景资产类型"
          value={type}
          onChange={(e) => {
            setType(e.target.value)
            setPage(0)
          }}
        >
          <option value="">全部类型</option>
          {Object.entries(assetTypes).map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
        <small>{filtered.length} 项</small>
      </div>
      <div className="scene-asset-list" aria-label="可加入的项目资产">
        {visible.map((asset) => {
          const summary = summaries[capabilityKey(asset)]
          return (
            <div
              className="scene-asset-row"
              key={asset.version_id}
              data-current={(expanded && currentId === asset.resource_id) || undefined}
            >
              <button
                className="scene-asset-choice"
                disabled={disabled}
                aria-label={'查看版本选项 ' + asset.name}
                title={'查看 ' + asset.name + ' 的历史版本'}
                onClick={() => {
                  setChoice(asset.resource_id)
                  setExpanded(true)
                }}
              >
                <AssetThumbnail
                  name={asset.name}
                  preview={summary?.preview || declaredPrimitive(asset)}
                  reason={summary?.preview_reason}
                />
                <span>
                  <strong>{asset.name.split('/').at(-1) || asset.name}</strong>
                  <small>
                    {label(asset)} · v{asset.revision}
                  </small>
                </span>
              </button>
              <button
                className="icon-button"
                disabled={disabled}
                aria-label={'加入场景 ' + asset.name + ' v' + asset.revision}
                title={'加入 ' + asset.name + ' v' + asset.revision}
                onClick={() => onAdd(asset)}
              >
                <Plus size={16} />
              </button>
            </div>
          )
        })}
        {visible.length === 0 && <small role="status">{loading ? '正在读取资产…' : '没有符合条件的资产'}</small>}
      </div>
      {summaryError && <small role="status">{summaryError}</small>}
      {pages > 1 && (
        <nav className="scene-picker-pages" aria-label="项目资产分页">
          <button
            className="icon-button"
            aria-label="上一页资产"
            disabled={index === 0}
            onClick={() => setPage(index - 1)}
          >
            <ChevronLeft size={15} />
          </button>
          <small>
            {index + 1} / {pages}
          </small>
          <button
            className="icon-button"
            aria-label="下一页资产"
            disabled={index + 1 >= pages}
            onClick={() => setPage(index + 1)}
          >
            <ChevronRight size={15} />
          </button>
        </nav>
      )}
      <details open={expanded} onToggle={(e) => setExpanded(e.currentTarget.open)} className="scene-picker-advanced">
        <summary>历史版本与节点 ID</summary>
        {expanded && current && (
          <div>
            <strong>{current.name}</strong>
            <label>
              固定资产版本
              <select
                aria-label="场景资产版本"
                disabled={disabled || !versions.length}
                value={fixed?.version_id || ''}
                onChange={(e) => setVersion(e.target.value)}
              >
                {!fixed && <option value="">读取版本…</option>}
                {versions.map((asset) => (
                  <option key={asset.version_id} value={asset.version_id}>
                    v{asset.revision} · {asset.version_id}
                  </option>
                ))}
              </select>
            </label>
            <label>
              新节点 ID
              <input
                aria-label="新场景节点ID"
                value={nodeId}
                placeholder={nextId}
                disabled={disabled}
                onChange={(e) => setNodeId(e.target.value)}
              />
            </label>
            <button
              className="button secondary"
              aria-label="添加场景资产"
              disabled={disabled || !fixed}
              onClick={() => {
                if (fixed && onAdd(fixed, nodeId.trim() || undefined)) setNodeId('')
              }}
            >
              <Plus size={14} />
              加入此版本
            </button>
            {selectedId && (
              <button
                className="text-button"
                aria-label="替换选中节点资产"
                disabled={disabled || !fixed}
                onClick={() => fixed && onReplace(fixed)}
              >
                替换 {selectedId} 的资产
              </button>
            )}
          </div>
        )}
        {error && <small role="alert">{error}</small>}
      </details>
    </div>
  )
}
