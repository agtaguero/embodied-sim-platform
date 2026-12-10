import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import { api } from '../../shared/api'
import { sameReference } from '../generation/generation-navigation'
import type { Reference, Resource } from './ResourceCenter'
import type { AssetCapabilitySummary } from './asset-capabilities'
import { capabilityKey } from './asset-capabilities'
import { declaredPrimitive, loadPreviewModel } from './fixed-asset-model'
import type { PreviewModel } from './fixed-asset-model'

type Binding = { asset: Reference; adaptation: Reference | null }
export type DraftModel = {
  assetName?: string
  label: string
  detail?: string
  needsAdaptation?: boolean
  model?: PreviewModel
}
export const draftModelKey = ({ asset, adaptation }: Binding) =>
  capabilityKey(asset) + (adaptation ? '|' + capabilityKey(adaptation) : '')

export async function readDraftModel({ asset, adaptation }: Binding, signal: AbortSignal): Promise<DraftModel> {
  const source = adaptation || asset
  const path = '/' + encodeURIComponent(source.resource_id) + '/versions/' + encodeURIComponent(source.version_id)
  const [record, summary] = await Promise.all([
    api<Resource>('/resources' + path, { signal }),
    api<AssetCapabilitySummary>('/asset-capabilities' + path, { signal }),
  ])
  if (!sameReference(record, source) || !sameReference(summary.resource, source))
    throw new Error('返回的模型与节点固定版本不符。')
  if (
    adaptation &&
    (summary.engine !== 'mujoco' || !summary.source_asset || !sameReference(summary.source_asset, asset))
  )
    return { label: '适配不匹配', detail: '请选择绑定此资产版本的 MuJoCo 适配。', needsAdaptation: true }
  const assetName = adaptation ? undefined : record.name
  const data = record.data
  const direct =
    ['primitive', 'mjcf', 'urdf'].includes(String(data.format)) &&
    data.units === 'm' &&
    data.coordinate_frame === 'right_handed_z_up'
  const needsAdaptation = !adaptation && !direct
  const preview = summary.preview || declaredPrimitive(record)
  const help = '物理检查需要匹配此版本的 MuJoCo 适配。'
  if (!preview)
    return {
      assetName,
      label: '缺少模型',
      detail: needsAdaptation ? help : summary.preview_reason || '请在资产预览中读取固定版本的原生几何。',
      needsAdaptation,
    }
  if (needsAdaptation && (preview.kind !== 'glb' || data.coordinate_frame === 'other'))
    return { assetName, label: '需要适配', detail: '请选用已转换为米制、Z 向上的 MuJoCo 适配。', needsAdaptation }
  const model = await loadPreviewModel(preview, signal)
  if (preview.kind === 'glb') {
    // Asset registration records the authored file units and up axis. Keep the file origin and all internal transforms.
    const frame = new THREE.Group()
    const unit = { m: 1, cm: 0.01, mm: 0.001 }[String(data.units)]
    if (!unit || !['right_handed_z_up', 'right_handed_y_up'].includes(String(data.coordinate_frame))) {
      model.dispose()
      return { assetName, label: '需要适配', detail: '当前模型的单位或向上轴未明确。', needsAdaptation: true }
    }
    frame.scale.setScalar(unit)
    if (data.coordinate_frame === 'right_handed_y_up') frame.rotation.x = Math.PI / 2
    frame.add(model.root)
    return { assetName, label: 'GLB 视觉模型', detail: help, needsAdaptation, model: { ...model, root: frame } }
  }
  return {
    assetName,
    label: model.partial ? '部分草稿几何' : preview.kind === 'primitive' ? '参数几何' : '草稿模型',
    model,
    detail: model.partial ? '检查记录省略了部分几何，仅显示已导出的部分。' : undefined,
  }
}

export function useDraftModels(bindings: Binding[]) {
  const cache = useRef(new Map<string, DraftModel>())
  const [models, setModels] = useState<ReadonlyMap<string, DraftModel>>(new Map())
  const [revision, setRevision] = useState(0)
  const distinct = new Map(
    bindings.map(({ asset, adaptation }) => [draftModelKey({ asset, adaptation }), { asset, adaptation }]),
  )
  const signature = JSON.stringify([...distinct].sort(([a], [b]) => a.localeCompare(b)))
  useEffect(() => {
    const owned = cache.current
    return () => {
      for (const item of owned.values()) item.model?.dispose()
      owned.clear()
    }
  }, [])
  useEffect(() => {
    const requested = new Map<string, Binding>(JSON.parse(signature))
    const owned = cache.current,
      controller = new AbortController()
    for (const [key, item] of owned) {
      if (!requested.has(key)) {
        item.model?.dispose()
        owned.delete(key)
      }
    }
    setModels(new Map(owned))
    const pending = [...requested].filter(([key]) => !owned.has(key)).values()
    async function load() {
      for (const [key, binding] of pending) {
        if (controller.signal.aborted) return
        let item: DraftModel
        try {
          item = await readDraftModel(binding, controller.signal)
        } catch (cause) {
          item = { label: '模型读取失败', detail: cause instanceof Error ? cause.message : '无法读取固定版本几何。' }
        }
        if (controller.signal.aborted) {
          item.model?.dispose()
          return
        }
        owned.set(key, item)
        setModels(new Map(owned))
      }
    }
    void load()
    void load()
    return () => controller.abort()
  }, [signature, revision])
  const refresh = (binding: Binding) => {
    const key = draftModelKey(binding)
    cache.current.get(key)?.model?.dispose()
    cache.current.delete(key)
    setRevision((value) => value + 1)
  }
  return { models, refresh }
}
