import * as THREE from 'three'
import { disposeObject, loadGLB, nativeObjects, readServer, validateBounds } from './AssetPreview'
import type { Geometry, VisualBundle } from './AssetPreview'
import type { Rig } from './scene-articulation'
import type { Resource } from './ResourceCenter'

export type AssetThumbnailPreview =
  | { kind: 'native'; url: string; sha256: string; report_id: string; historical: true }
  | { kind: 'glb'; url: string; resource_sha256: string }
  | null
export type FilePreview = NonNullable<AssetThumbnailPreview>

export type PrimitivePreview = {
  kind: 'primitive'
  key: string
  shape: 'box' | 'sphere' | 'plane' | 'goal_marker'
  size: number[]
}
export type ModelSource = FilePreview | PrimitivePreview
export type PreviewModel = { root: THREE.Group; articulation?: Rig; partial: boolean; dispose: () => void }

export function declaredPrimitive(asset: Resource): PrimitivePreview | null {
  const data = asset.data
  if (
    asset.kind !== 'asset' ||
    data.format !== 'primitive' ||
    data.units !== 'm' ||
    data.coordinate_frame !== 'right_handed_z_up'
  )
    return null
  const p = data.declared_properties as Record<string, unknown> | undefined
  if (!p) return null
  const shape = p.shape
  if (shape !== 'box' && shape !== 'sphere' && shape !== 'plane' && shape !== 'goal_marker') return null
  const dimension = shape === 'box' ? 'half_size_m' : shape === 'plane' ? '' : 'radius_m'
  if (Object.keys(p).some((key) => key !== 'shape' && key !== 'dynamic' && key !== dimension)) return null
  const dynamic = p.dynamic ?? (data.asset_type === 'object' && shape !== 'goal_marker')
  if (typeof dynamic !== 'boolean' || (dynamic && (shape === 'plane' || shape === 'goal_marker'))) return null
  const size = shape === 'box' ? p.half_size_m : shape === 'plane' ? [2, 2, 0.1] : [p.radius_m]
  if (
    !Array.isArray(size) ||
    size.length !== (shape === 'box' || shape === 'plane' ? 3 : 1) ||
    !size.every((n) => typeof n === 'number' && Number.isFinite(n) && n >= 0.00001 && n <= 1000)
  )
    return null
  return { kind: 'primitive', key: asset.content_sha256, shape, size }
}

function primitiveModel(source: PrimitivePreview): PreviewModel {
  const [x, y, z] = source.size
  let geometry: THREE.BufferGeometry
  switch (source.shape) {
    case 'box':
      geometry = new THREE.BoxGeometry(2 * x, 2 * y, 2 * z)
      break
    case 'sphere':
      geometry = new THREE.SphereGeometry(x, 24, 16)
      break
    case 'plane':
      geometry = new THREE.PlaneGeometry(2 * x, 2 * y)
      break
    case 'goal_marker':
      geometry = new THREE.CylinderGeometry(x, x, 0.002, 24).rotateX(Math.PI / 2)
      break
  }
  const goal = source.shape === 'goal_marker'
  const material = new THREE.MeshStandardMaterial({
    color: goal ? new THREE.Color(0.1, 0.8, 0.25) : new THREE.Color(0.5, 0.5, 0.5),
    side: THREE.DoubleSide,
    transparent: goal,
    opacity: goal ? 0.7 : 1,
  })
  const mesh = new THREE.Mesh(geometry, material)
  mesh.userData.plane = source.shape === 'plane'
  const root = new THREE.Group()
  root.add(mesh)
  return { root, partial: false, dispose: () => disposeObject(root) }
}

async function readBounded(response: Response, limit: number, signal: AbortSignal): Promise<ArrayBuffer> {
  if (Number(response.headers.get('content-length')) > limit) throw new Error('预览数据超过大小上限')
  if (!response.body) throw new Error('预览响应没有内容')
  const reader = response.body.getReader(),
    chunks: Uint8Array[] = []
  let length = 0,
    complete = false
  try {
    for (;;) {
      signal.throwIfAborted()
      const { value, done } = await reader.read()
      if (done) {
        complete = true
        break
      }
      length += value.byteLength
      if (length > limit) throw new Error('预览数据超过大小上限')
      chunks.push(value)
    }
  } finally {
    if (!complete) await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
  const bytes = new Uint8Array(length)
  let offset = 0
  for (const chunk of chunks) {
    bytes.set(chunk, offset)
    offset += chunk.byteLength
  }
  return bytes.buffer
}

export async function loadPreviewModel(preview: ModelSource, signal: AbortSignal): Promise<PreviewModel> {
  signal.throwIfAborted()
  if (preview.kind === 'primitive') return primitiveModel(preview)
  let articulation: Rig | undefined
  const manager = new THREE.LoadingManager(),
    objectURLs: string[] = []
  let content: THREE.Group | undefined,
    scenes: THREE.Group[] = [],
    partial = false
  const cancel = () => manager.abort()
  const dispose = () => {
    manager.abort()
    disposeObject(content ? [content, ...scenes] : scenes)
    for (const url of objectURLs) URL.revokeObjectURL(url)
  }
  signal.addEventListener('abort', cancel, { once: true })
  try {
    const response = await readServer(preview.url, signal)
    const bytes = await readBounded(response, preview.kind === 'native' ? 16 * 1024 * 1024 : 1024 * 1024, signal)
    signal.throwIfAborted()
    if (preview.kind === 'native') {
      // Hash the original HTTP bytes before JSON decoding, exactly as stored in the report.
      const digest = await crypto.subtle.digest('SHA-256', bytes)
      if (
        Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, '0')).join('') !== preview.sha256
      )
        throw new Error('历史几何摘要与检查报告不符')
      const geometry = JSON.parse(new TextDecoder().decode(bytes)) as Geometry
      if (!Array.isArray(geometry.geoms) || !Array.isArray(geometry.meshes)) throw new Error('历史几何数据格式不完整')
      if (!geometry.geoms.length)
        throw new Error(geometry.complete ? '检查报告没有可绘制几何' : '检查报告中的几何已全部省略')
      partial = !geometry.complete || (geometry.omitted_geom_count ?? geometry.omitted_geoms?.length ?? 0) > 0
      content = nativeObjects(geometry)
      articulation = geometry.articulation
    } else {
      // This fixed-version endpoint performs the existing GLB extension / size preflight.
      const bundle = JSON.parse(new TextDecoder().decode(bytes)) as VisualBundle
      if (bundle.resource?.content_sha256 !== preview.resource_sha256)
        throw new Error('GLB 文件包与当前固定版本摘要不符')
      const loaded = await loadGLB(bundle, signal, manager, objectURLs)
      content = loaded.root
      scenes = loaded.scenes
    }
    signal.throwIfAborted()
    content.updateWorldMatrix(true, true)
    validateBounds(new THREE.Box3().setFromObject(content))
    return { root: content, articulation, partial, dispose }
  } catch (error) {
    dispose()
    throw error
  } finally {
    signal.removeEventListener('abort', cancel)
  }
}
