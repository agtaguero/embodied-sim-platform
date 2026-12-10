import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { ArrowRight, Plus, X } from 'lucide-react'
import { api } from '../../shared/api'
import { loadAllResourcePages } from './resource-pages'
import type { ResourcePageResult } from './resource-pages'
import { StageList } from './AssetCapabilityCard'
import { assetTypes } from './asset-capabilities'
import type { AssetCapabilitySummary, AssetType } from './asset-capabilities'
import type { Resource } from './ResourceCenter'

const AssetThumbnail = lazy(() => import('./AssetThumbnail'))

export default function AssetDrawer({
  asset,
  summary,
  summaryError,
  busy,
  canRegister,
  onClose,
  onDetails,
  onScene,
}: {
  asset: Resource
  summary?: AssetCapabilitySummary
  summaryError: string
  busy: boolean
  canRegister: boolean
  onClose: () => void
  onDetails: () => void
  onScene: (scene?: Resource) => void
}) {
  const [choosing, setChoosing] = useState(false)
  const [scenes, setScenes] = useState<Resource[] | null>(null)
  const [sceneId, setSceneId] = useState('')
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const close = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    close.current?.focus({ preventScroll: true })
  }, [])
  useEffect(() => {
    if (!choosing) return
    const abort = new AbortController()
    setScenes(null)
    setError('')
    setSceneId('')
    void loadAllResourcePages((page) =>
      api<ResourcePageResult<Resource>>('/resources?kind=scene&page_size=100&page=' + page, { signal: abort.signal }),
    )
      .then((items) => {
        if (!abort.signal.aborted) setScenes(items)
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setError(cause instanceof Error ? cause.message : '读取场景失败')
      })
    return () => abort.abort()
  }, [choosing, retry])
  const data = asset.data
  const needsAdaptation =
    !['mjcf', 'urdf', 'primitive'].includes(String(data.format)) ||
    data.units !== 'm' ||
    data.coordinate_frame !== 'right_handed_z_up'
  const fixedScene = scenes?.find((item) => item.version_id === sceneId)
  return (
    <aside
      className="asset-drawer"
      aria-label="所选资产"
      onKeyDown={(event) => {
        if (event.key === 'Escape') onClose()
      }}
    >
      <header>
        <div>
          <small>
            {assetTypes[data.asset_type as AssetType]} · v{asset.revision}
          </small>
          <h2>{asset.name}</h2>
        </div>
        <button className="icon-button" ref={close} aria-label="关闭资产侧栏" onClick={onClose}>
          <X size={16} />
        </button>
      </header>
      <Suspense fallback={<p role="status">正在加载预览…</p>}>
        <AssetThumbnail
          name={asset.name}
          preview={summary?.preview || null}
          reason={summaryError || summary?.preview_reason || '正在读取预览信息…'}
        />
      </Suspense>
      <dl className="drawer-facts">
        <dt>格式</dt>
        <dd>{String(data.format).toUpperCase()}</dd>
        <dt>来源</dt>
        <dd>{asset.derived_from ? '派生资产' : asset.source.origin === 'official' ? '官方来源声明' : '项目自建'}</dd>
      </dl>
      <p className="scene-use-note">
        {needsAdaptation
          ? '可以加入草稿。运行物理检查前，需为该节点指定匹配的 MuJoCo 适配。'
          : '可将这个固定版本加入场景草稿。保存后可运行物理检查。'}
      </p>
      {!!summary?.dependencies.files.missing && (
        <p className="registry-error">缺少 {summary.dependencies.files.missing} 个声明文件</p>
      )}
      {summaryError && <p role="alert">{summaryError}</p>}
      <button
        className="button primary"
        disabled={busy || !canRegister}
        aria-expanded={choosing}
        onClick={() => setChoosing((value) => !value)}
      >
        <Plus size={15} />
        加入场景
      </button>
      {choosing && (
        <div className="scene-destination">
          <button className="button secondary" onClick={() => onScene()}>
            <Plus size={14} />
            新建场景草稿
          </button>
          {error ? (
            <p role="alert">
              {error}{' '}
              <button className="text-button" onClick={() => setRetry((n) => n + 1)}>
                重试
              </button>
            </p>
          ) : !scenes ? (
            <small role="status">正在读取项目场景…</small>
          ) : scenes.length ? (
            <>
              <label>
                已有场景
                <select value={sceneId} onChange={(event) => setSceneId(event.target.value)}>
                  <option value="">选择场景</option>
                  {scenes.map((scene) => (
                    <option key={scene.version_id} value={scene.version_id}>
                      {scene.name} · v{scene.revision}
                    </option>
                  ))}
                </select>
              </label>
              <button
                className="button secondary"
                disabled={!fixedScene}
                onClick={() => fixedScene && onScene(fixedScene)}
              >
                加入所选场景草稿
              </button>
            </>
          ) : (
            <small>项目中还没有场景。</small>
          )}
        </div>
      )}
      <details className="drawer-source">
        <summary>来源与版本检查</summary>
        {asset.description && <p>{asset.description}</p>}
        {asset.source.uri && <p>来源地址　{asset.source.uri}</p>}
        {summary && (
          <>
            <StageList summary={summary} />
            <p>已登记 {summary.adaptations.total} 个引擎适配。</p>
          </>
        )}
      </details>
      <button className="text-button" onClick={onDetails}>
        查看版本详情 <ArrowRight size={14} />
      </button>
    </aside>
  )
}
