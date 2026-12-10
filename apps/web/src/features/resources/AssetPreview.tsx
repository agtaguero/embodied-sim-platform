import { useEffect, useRef, useState } from 'react'
import { Box, Expand, FlaskConical, LoaderCircle, RotateCcw } from 'lucide-react'
import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { api, fetchApi } from '../../shared/api'
import type { Rig } from './scene-articulation'
import type { Resource } from './ResourceCenter'
import './AssetPreview.css'

type NativeGeom = {
  id: number
  name: string
  type: string
  position: number[]
  rotation: number[]
  size: number[]
  rgba: number[]
  mesh_id: number | null
  group: number
  contype: number
  conaffinity: number
  body_id?: number
  node_id?: string
}
type NativeMesh = {
  id: number
  encoding?: string
  vertex_count?: number
  face_count?: number
  vertices_base64?: string
  faces_base64?: string
  vertices?: number[][]
  faces?: number[][]
}
export type Geometry = {
  schema_version: string
  coordinate_frame: string
  geoms: NativeGeom[]
  meshes: NativeMesh[]
  complete: boolean
  omitted_geoms: unknown[]
  omitted_geom_count?: number
  limitations: string[]
  articulation?: Rig
  node_poses?: Record<string, { position: number[]; quaternion: number[] }>
}
export type Inspection = {
  id: string
  created_at: string
  status: string
  archived?: boolean
  dispatch?: { state: string; queue_deadline_at: string; task_ids: string[] }
  engine_load: { status: string; diagnosis?: string }
  physics: {
    status: string
    diagnosis?: string
    requested_steps?: number
    completed_steps?: number
    simulation_seconds?: number | null
    finite?: boolean | null
    warnings?: unknown[]
    contacts_initial?: { count: number; min_distance: number | null } | null
    contacts_final?: { count: number; min_distance: number | null } | null
  }
  model?: {
    engine?: string
    engine_version?: string
    nq?: number
    nv?: number
    nu?: number
    body_count?: number
    geom_count?: number
    bodies?: unknown[]
    joints?: unknown[]
    actuators?: unknown[]
    [key: string]: unknown
  }
  runtime_identity?: unknown
  geometry?: {
    url?: string
    complete?: boolean
    omitted_geoms?: unknown[]
    sha256?: string
    byte_count?: number
  } | null
  limitations?: string[]
  task_execution: string
  error?: unknown
}
export type VisualBundle = {
  format: 'glb'
  resource?: { content_sha256: string }
  entrypoint: string
  files: { path: string; size_bytes: number; sha256: string; url: string }[]
  limitations?: string[]
  limits?: unknown
}
type PreviewSource = { kind: 'native'; geometry: Geometry } | { kind: 'glb'; bundle: VisualBundle }
type Props = {
  resource: Resource
  busy: boolean
  onBusy: (busy: boolean) => void
  showNotice: (message: string, error?: boolean) => void
}
type ViewOptions = { wireframe: boolean; visual: boolean; collision: boolean; group: string }
type ViewHandle = { fit: () => void; reset: () => void; update: (options: ViewOptions) => void }
const message = (error: unknown) =>
  error instanceof Error ? error.message : typeof error === 'string' ? error : JSON.stringify(error)
const bounded = (value: unknown) => {
  const text = JSON.stringify(value, null, 2) || '无'
  return text.length > 14000 ? `${text.slice(0, 14000)}\n…（显示已截断）` : text
}
const stage = (value?: string) =>
  ({ passed: '通过', completed: '完成', failed: '失败', not_checked: '未检查' })[value || ''] || value || '未检查'
const MAX_VISUAL_BYTES = 64 * 1024 * 1024
const MAX_DRAW_ELEMENTS = 2_000_000
const MAX_NATIVE_DRAWS = 2048

function localURL(raw: string): string {
  const url = new URL(raw, window.location.origin)
  if (
    url.origin !== window.location.origin ||
    !url.pathname.startsWith('/api/') ||
    url.username ||
    url.password ||
    url.hash
  )
    throw new Error('预览仅允许读取本平台 API 提供的文件')
  return url.href
}
export async function readServer(url: string, signal: AbortSignal): Promise<Response> {
  const response = await fetchApi(localURL(url), { signal, redirect: 'error' })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    throw new Error(typeof body?.detail === 'string' ? body.detail : `预览文件读取失败（HTTP ${response.status}）`)
  }
  return response
}

export function disposeObject(root: THREE.Object3D | THREE.Object3D[]) {
  const geometries = new Set<THREE.BufferGeometry>(),
    materials = new Set<THREE.Material>(),
    textures = new Set<THREE.Texture>()
  for (const item of Array.isArray(root) ? root : [root])
    item.traverse((object) => {
      const mesh = object as THREE.Mesh
      if (mesh.geometry) geometries.add(mesh.geometry)
      if (mesh.material)
        for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material]) materials.add(material)
      if ((object as THREE.SkinnedMesh).skeleton) (object as THREE.SkinnedMesh).skeleton.dispose()
    })
  for (const material of materials) {
    for (const value of Object.values(material)) if (value instanceof THREE.Texture) textures.add(value)
    material.dispose()
  }
  for (const texture of textures) {
    const images = Array.isArray(texture.source.data) ? texture.source.data : [texture.source.data]
    for (const image of images) if (typeof ImageBitmap !== 'undefined' && image instanceof ImageBitmap) image.close()
    texture.dispose()
  }
  for (const geometry of geometries) geometry.dispose()
}

// Native mesh buffers are exact float32 vertices and uint32 indices in little-endian order.
const littleEndian = new Uint32Array(new Uint8Array([1, 0, 0, 0]).buffer)[0] === 1
function decodeMeshBuffer(value: unknown, elements: number): ArrayBuffer {
  const expectedBytes = elements * 4
  if (typeof value !== 'string' || value.length !== Math.ceil(expectedBytes / 3) * 4)
    throw new Error('原生网格二进制长度与声明不符')
  const binary = atob(value)
  if (binary.length !== expectedBytes) throw new Error('原生网格二进制解码长度不符')
  const bytes = new Uint8Array(expectedBytes)
  for (let i = 0; i < bytes.length; i++) bytes[i] = binary.charCodeAt(i)
  if (!littleEndian)
    for (let i = 0; i < bytes.length; i += 4) {
      const a = bytes[i],
        b = bytes[i + 1]
      bytes[i] = bytes[i + 3]
      bytes[i + 1] = bytes[i + 2]
      bytes[i + 2] = b
      bytes[i + 3] = a
    }
  return bytes.buffer
}
function meshBuffers(mesh: NativeMesh): { vertices: Float32Array; indices: Uint32Array } {
  let vertices: Float32Array, indices: Uint32Array
  if (mesh.encoding !== undefined) {
    if (mesh.encoding !== 'float32-uint32-le-base64') throw new Error('不支持的原生网格二进制编码')
    const nv = mesh.vertex_count,
      nf = mesh.face_count
    if (
      !Number.isSafeInteger(nv) ||
      !Number.isSafeInteger(nf) ||
      nv! < 0 ||
      nf! < 0 ||
      nv! > 1_000_000 ||
      nf! > 1_000_000
    )
      throw new Error('原生网格顶点或三角形数量超过 100 万上限或无效')
    vertices = new Float32Array(decodeMeshBuffer(mesh.vertices_base64, nv! * 3))
    indices = new Uint32Array(decodeMeshBuffer(mesh.faces_base64, nf! * 3))
  } else {
    // Preserve readback of inspections produced before the compact binary encoding.
    if (
      !Array.isArray(mesh.vertices) ||
      !Array.isArray(mesh.faces) ||
      mesh.vertices.length > 1_000_000 ||
      mesh.faces.length > 1_000_000
    )
      throw new Error('旧版原生网格数组无效或超过数量上限')
    vertices = new Float32Array(mesh.vertices.length * 3)
    indices = new Uint32Array(mesh.faces.length * 3)
    mesh.vertices.forEach((vertex, index) => {
      if (!Array.isArray(vertex) || vertex.length !== 3 || vertex.some((value) => !Number.isFinite(value)))
        throw new Error('原生网格顶点包含无效坐标')
      vertices.set(vertex, index * 3)
    })
    mesh.faces.forEach((face, index) => {
      if (
        !Array.isArray(face) ||
        face.length !== 3 ||
        face.some((value) => !Number.isSafeInteger(value) || value < 0 || value >= vertices.length / 3)
      )
        throw new Error('原生网格三角形索引越界')
      indices.set(face, index * 3)
    })
  }
  if (vertices.some((value) => !Number.isFinite(value))) throw new Error('原生网格顶点包含非有限 float32 坐标')
  if (indices.some((value) => value >= vertices.length / 3)) throw new Error('原生网格三角形索引越界')
  return { vertices, indices }
}

export function nativeObjects(data: Geometry): THREE.Group {
  if (data.schema_version !== 'mujoco-geometry.v1' || data.coordinate_frame !== 'right_handed_z_up')
    throw new Error('不支持此几何数据版本或坐标系')
  if (data.geoms.length > MAX_NATIVE_DRAWS)
    throw new Error(`原生几何超过 ${MAX_NATIVE_DRAWS} 次绘制上限；检查证据仍可查看`)
  let drawElements = 0
  const group = new THREE.Group(),
    meshes = new Map(data.meshes.map((mesh) => [mesh.id, mesh])),
    meshGeometry = new Map<number, THREE.BufferGeometry>()
  try {
    for (const geom of data.geoms) {
      const [x, y, z] = geom.size
      let shape: THREE.BufferGeometry
      switch (geom.type) {
        case 'plane':
          shape = new THREE.PlaneGeometry(x > 0 ? x * 2 : 4, y > 0 ? y * 2 : 4)
          break
        case 'sphere':
          shape = new THREE.SphereGeometry(x, 24, 16)
          break
        case 'box':
          shape = new THREE.BoxGeometry(x * 2, y * 2, z * 2)
          break
        case 'ellipsoid':
          shape = new THREE.SphereGeometry(1, 24, 16)
          shape.scale(x, y, z)
          break
        case 'capsule':
          shape = new THREE.CapsuleGeometry(x, y * 2, 8, 20)
          shape.rotateX(Math.PI / 2)
          break
        case 'cylinder':
          shape = new THREE.CylinderGeometry(x, x, y * 2, 24)
          shape.rotateX(Math.PI / 2)
          break
        case 'mesh': {
          const mesh = meshes.get(geom.mesh_id ?? -1)
          if (!mesh) throw new Error(`几何 ${geom.name || geom.id} 缺少网格数据`)
          const cached = meshGeometry.get(mesh.id)
          if (cached) {
            shape = cached
            break
          }
          shape = new THREE.BufferGeometry()
          // MuJoCo exports compiled mesh vertices; geom_size must not scale them again.
          const { vertices, indices } = meshBuffers(mesh)
          shape.setAttribute('position', new THREE.BufferAttribute(vertices, 3))
          shape.setIndex(new THREE.BufferAttribute(indices, 1))
          shape.computeVertexNormals()
          meshGeometry.set(mesh.id, shape)
          break
        }
        default:
          throw new Error(`不支持的几何类型：${geom.type}`)
      }
      drawElements += shape.index?.count ?? shape.getAttribute('position').count
      if (drawElements > MAX_DRAW_ELEMENTS) {
        shape.dispose()
        throw new Error('原生几何实际绘制元素超过 200 万上限；检查证据仍可查看')
      }
      const alpha = geom.rgba[3] ?? 1
      const material = new THREE.MeshStandardMaterial({
        color: new THREE.Color(geom.rgba[0], geom.rgba[1], geom.rgba[2]),
        opacity: alpha,
        transparent: alpha < 1,
        roughness: 0.7,
        metalness: 0,
        side: THREE.DoubleSide,
      })
      const object = new THREE.Mesh(shape, material),
        r = geom.rotation,
        p = geom.position
      object.name = geom.name || `geom_${geom.id}`
      object.matrixAutoUpdate = false
      // Matrix4.set accepts row-major input, while Matrix4.fromArray does not.
      object.matrix.set(r[0], r[1], r[2], p[0], r[3], r[4], r[5], p[1], r[6], r[7], r[8], p[2], 0, 0, 0, 1)
      object.userData = {
        nativeGeom: true,
        bodyId: geom.body_id,
        collision: Boolean(geom.contype || geom.conaffinity),
        group: geom.group,
        plane: geom.type === 'plane',
      }
      group.add(object)
    }
    return group
  } catch (error) {
    disposeObject(group)
    for (const shape of meshGeometry.values()) shape.dispose()
    throw error
  }
}

function validateGLB(buffer: ArrayBuffer) {
  const data = new DataView(buffer)
  if (
    data.byteLength < 20 ||
    data.getUint32(0, true) !== 0x46546c67 ||
    data.getUint32(4, true) !== 2 ||
    data.getUint32(12, true) + 20 > data.byteLength ||
    data.getUint32(16, true) !== 0x4e4f534a
  )
    throw new Error('入口不是有效的 GLB 2.0 文件')
  const json = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 20, data.getUint32(12, true)))) as {
    buffers?: { uri?: string }[]
    images?: { uri?: string }[]
  }
  for (const item of [...(json.buffers || []), ...(json.images || [])]) {
    // Blob URLs are only accepted when generated internally by GLTFLoader for embedded images.
    if (
      item.uri &&
      (/^[a-z][a-z\d+.-]*:/i.test(item.uri) ||
        item.uri.startsWith('/') ||
        item.uri.includes('\\') ||
        item.uri.includes('?') ||
        item.uri.includes('#'))
    )
      throw new Error('GLB 外部 URI 不受支持；请使用包内相对路径或内嵌数据')
  }
}

export async function loadGLB(
  bundle: VisualBundle,
  signal: AbortSignal,
  manager: THREE.LoadingManager,
  objectURLs: string[],
): Promise<{ root: THREE.Group; scenes: THREE.Group[] }> {
  if (
    bundle.format !== 'glb' ||
    !bundle.files.length ||
    bundle.files.length > 512 ||
    bundle.files.some((file) => file.size_bytes < 0 || file.size_bytes > MAX_VISUAL_BYTES) ||
    bundle.files.reduce((sum, file) => sum + file.size_bytes, 0) > MAX_VISUAL_BYTES
  )
    throw new Error('可视化文件包超过 64 MiB 或文件数限制')
  const base = new URL('https://asset-preview.invalid/'),
    blobs = new Map<string, string>()
  let entry: ArrayBuffer | undefined,
    total = 0
  for (const file of bundle.files) {
    if (signal.aborted) throw new DOMException('预览已取消', 'AbortError')
    const fileURL = new URL(file.path.split('/').map(encodeURIComponent).join('/'), base)
    const response = await readServer(file.url, signal),
      buffer = await response.arrayBuffer()
    total += buffer.byteLength
    if (buffer.byteLength !== file.size_bytes || total > MAX_VISUAL_BYTES)
      throw new Error(`文件大小与预览清单不符：${file.path}`)
    const digest = await crypto.subtle.digest('SHA-256', buffer)
    if (Array.from(new Uint8Array(digest), (value) => value.toString(16).padStart(2, '0')).join('') !== file.sha256)
      throw new Error(`文件摘要与预览清单不符：${file.path}`)
    if (signal.aborted) throw new DOMException('预览已取消', 'AbortError')
    if (file.path === bundle.entrypoint) entry = buffer
    const blob = URL.createObjectURL(
      new Blob([buffer], { type: response.headers.get('Content-Type') || 'application/octet-stream' }),
    )
    objectURLs.push(blob)
    blobs.set(fileURL.href, blob)
  }
  if (!entry) throw new Error('预览清单中缺少 GLB 入口')
  validateGLB(entry)
  const errors: string[] = []
  manager.onError = (url) => {
    errors.push(`加载依赖失败：${url.startsWith('blob:') ? '包内图像或数据' : url}`)
  }
  manager.setURLModifier((raw) => {
    if (raw.startsWith(`blob:${window.location.origin}/`)) {
      objectURLs.push(raw)
      if (signal.aborted) {
        URL.revokeObjectURL(raw)
        throw new DOMException('预览已取消', 'AbortError')
      }
      return raw
    }
    if (signal.aborted) throw new DOMException('预览已取消', 'AbortError')
    const mapped = blobs.get(new URL(raw, base).href)
    if (!mapped) {
      const error = `已阻止预览包以外的依赖：${raw}`
      errors.push(error)
      throw new Error(error)
    }
    return mapped
  })
  const entryURL = new URL(bundle.entrypoint.split('/').map(encodeURIComponent).join('/'), base)
  const gltf = await new GLTFLoader(manager).parseAsync(entry, new URL('.', entryURL).href)
  // The loader may resolve after a texture error, so surface manager errors as well.
  if (signal.aborted || errors.length) {
    disposeObject(gltf.scenes)
    throw signal.aborted ? new DOMException('预览已取消', 'AbortError') : new Error(errors.join('；'))
  }
  return { root: gltf.scene, scenes: gltf.scenes }
}

export function validateBounds(bounds: THREE.Box3) {
  if (bounds.isEmpty()) return
  const values = [...bounds.min.toArray(), ...bounds.max.toArray()],
    size = bounds.getSize(new THREE.Vector3())
  if (
    values.some((value) => !Number.isFinite(value) || Math.abs(value) > 1_000_000) ||
    size.toArray().some((value) => !Number.isFinite(value) || value > 100_000)
  )
    throw new Error('几何包含无效坐标或超过交互预览范围（坐标绝对值 ≤ 100 万 m，边长 ≤ 10 万 m）；检查证据仍可查看')
}

function initialViewOptions(source: PreviewSource): ViewOptions {
  return {
    wireframe: false,
    visual: true,
    collision: source.kind !== 'native' || !source.geometry.geoms.some((geom) => !geom.contype && !geom.conaffinity),
    group: 'all',
  }
}

function PreviewViewport({ source }: { source: PreviewSource }) {
  const host = useRef<HTMLDivElement>(null),
    handle = useRef<ViewHandle | null>(null)
  const [options, setOptions] = useState<ViewOptions>(() => initialViewOptions(source))
  const currentOptions = useRef(options)
  currentOptions.current = options
  const [loading, setLoading] = useState(true),
    [error, setError] = useState(''),
    [count, setCount] = useState(0)
  const groups =
    source.kind === 'native' ? [...new Set(source.geometry.geoms.map((geom) => geom.group))].sort((a, b) => a - b) : []
  useEffect(() => {
    handle.current?.update(options)
  }, [options])
  useEffect(() => {
    const element = host.current
    if (!element) return
    const abort = new AbortController(),
      manager = new THREE.LoadingManager(),
      objectURLs: string[] = []
    let renderer: THREE.WebGLRenderer | undefined,
      controls: OrbitControls | undefined,
      observer: ResizeObserver | undefined
    let scene: THREE.Scene | undefined,
      content: THREE.Group | undefined,
      ownedScenes: THREE.Group[] = [],
      disposed = false
    const teardown = () => {
      if (disposed) return
      disposed = true
      handle.current = null
      abort.abort()
      manager.abort()
      observer?.disconnect()
      controls?.dispose()
      if (scene) disposeObject([scene, ...ownedScenes, ...(content ? [content] : [])])
      renderer?.dispose()
      renderer?.forceContextLoss()
      renderer?.domElement.remove()
      for (const url of objectURLs) URL.revokeObjectURL(url)
    }
    const initialOptions = initialViewOptions(source)
    currentOptions.current = initialOptions
    setOptions(initialOptions)
    setLoading(true)
    setError('')
    setCount(0)
    void (async () => {
      try {
        if (source.kind === 'native' && !source.geometry.geoms.length)
          throw new Error(
            source.geometry.complete
              ? '当前资产没有可预览几何'
              : '本次检查无可预览几何：原生几何已全部省略；请查看下方限制说明',
          )
        renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false })
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
        renderer.setClearColor(0xf0f0f3) // Radix slate-3
        renderer.outputColorSpace = THREE.SRGBColorSpace
        renderer.domElement.setAttribute('aria-label', '资产三维画布')
        renderer.domElement.setAttribute('role', 'img')
        renderer.domElement.tabIndex = 0
        element.appendChild(renderer.domElement)
        scene = new THREE.Scene()
        const camera = new THREE.PerspectiveCamera(40, 1, 0.001, 10000)
        camera.up.set(0, source.kind === 'native' ? 0 : 1, source.kind === 'native' ? 1 : 0)
        controls = new OrbitControls(camera, renderer.domElement)
        controls.enableDamping = false
        controls.screenSpacePanning = true
        // Radix slate-11 ground light.
        scene.add(new THREE.HemisphereLight(0xffffff, 0x60646c, 2.4))
        const keyLight = new THREE.DirectionalLight(0xffffff, 3)
        keyLight.position.set(5, 4, 8)
        scene.add(keyLight)
        const fill = new THREE.DirectionalLight(0xffffff, 1.2)
        fill.position.set(-4, -2, 3)
        scene.add(fill)
        if (source.kind === 'native') content = nativeObjects(source.geometry)
        else {
          const loaded = await loadGLB(source.bundle, abort.signal, manager, objectURLs)
          content = loaded.root
          ownedScenes = loaded.scenes
        }
        if (disposed) {
          disposeObject([content, ...ownedScenes])
          for (const url of objectURLs) URL.revokeObjectURL(url)
          return
        }
        // Decoding is complete: keep GPU/bitmap resources, release all temporary URL handles.
        for (const url of objectURLs) URL.revokeObjectURL(url)
        content.updateWorldMatrix(true, true)
        validateBounds(new THREE.Box3().setFromObject(content))
        scene.add(content)
        let meshes = 0
        content.traverse((object) => {
          if ((object as THREE.Mesh).isMesh) meshes++
        })
        setCount(meshes)
        const render = () => {
          if (!disposed && renderer && scene) renderer.render(scene, camera)
        }
        const fit = (reset = false) => {
          if (!content || !controls) return
          content.updateWorldMatrix(true, true)
          const bounds = new THREE.Box3()
          content.traverse((object) => {
            const mesh = object as THREE.Mesh
            if (mesh.isMesh && mesh.visible && !(source.kind === 'native' && mesh.userData.plane))
              bounds.union(new THREE.Box3().setFromObject(mesh))
          })
          if (bounds.isEmpty()) bounds.setFromObject(content)
          validateBounds(bounds)
          if (bounds.isEmpty()) bounds.set(new THREE.Vector3(-0.5, -0.5, -0.5), new THREE.Vector3(0.5, 0.5, 0.5))
          const center = bounds.getCenter(new THREE.Vector3()),
            radius = Math.max(bounds.getSize(new THREE.Vector3()).length() / 2, 0.01)
          const direction = reset
            ? source.kind === 'native'
              ? new THREE.Vector3(1.4, -1.8, 1.2)
              : new THREE.Vector3(1.4, 1.2, 1.8)
            : camera.position.clone().sub(controls.target)
          if (direction.lengthSq() < 0.001) direction.set(1.4, -1.8, 1.2)
          const fov = Math.min(
            THREE.MathUtils.degToRad(camera.fov),
            2 * Math.atan(Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * camera.aspect),
          )
          const distance = (radius / Math.sin(fov / 2)) * 1.15
          controls.target.copy(center)
          camera.position.copy(center).add(direction.normalize().multiplyScalar(distance))
          camera.near = Math.max(radius / 1000, 0.00001)
          camera.far = Math.max(radius * 1000, 100)
          controls.minDistance = radius * 0.03
          controls.maxDistance = radius * 100
          camera.updateProjectionMatrix()
          controls.update()
          render()
        }
        const update = (next: ViewOptions) => {
          content?.traverse((object) => {
            const mesh = object as THREE.Mesh
            if (!mesh.isMesh) return
            if (source.kind === 'native' && mesh.userData.nativeGeom)
              mesh.visible =
                (mesh.userData.collision ? next.collision : next.visual) &&
                (next.group === 'all' || String(mesh.userData.group) === next.group)
            for (const material of Array.isArray(mesh.material) ? mesh.material : [mesh.material])
              if ('wireframe' in material) material.wireframe = next.wireframe
          })
          render()
        }
        const resize = () => {
          if (!renderer) return
          const width = Math.max(element.clientWidth, 1),
            height = Math.max(element.clientHeight, 1)
          camera.aspect = width / height
          camera.updateProjectionMatrix()
          renderer.setSize(width, height)
          render()
        }
        controls.addEventListener('change', render)
        observer = new ResizeObserver(resize)
        observer.observe(element)
        resize()
        handle.current = { fit: () => fit(), reset: () => fit(true), update }
        update(currentOptions.current)
        fit(true)
        setLoading(false)
      } catch (cause) {
        for (const url of objectURLs) URL.revokeObjectURL(url)
        if (!abort.signal.aborted) {
          setError(message(cause))
          setLoading(false)
          teardown()
        }
      }
    })()
    return teardown
  }, [source])
  return (
    <div className="asset-viewer">
      <div className="asset-viewer-toolbar">
        <button
          className="button secondary"
          aria-label="重置资产视角"
          disabled={loading || !!error}
          onClick={() => handle.current?.reset()}
        >
          <RotateCcw size={14} />
          重置视角
        </button>
        <button
          className="button secondary"
          aria-label="适配资产视野"
          disabled={loading || !!error}
          onClick={() => handle.current?.fit()}
        >
          <Expand size={14} />
          适配视野
        </button>
        <label>
          <input
            type="checkbox"
            aria-label="资产线框显示"
            checked={options.wireframe}
            onChange={(event) => setOptions((previous) => ({ ...previous, wireframe: event.target.checked }))}
          />
          线框
        </label>
        {source.kind === 'native' && (
          <>
            <label>
              <input
                type="checkbox"
                aria-label="显示视觉几何"
                checked={options.visual}
                onChange={(event) => setOptions((previous) => ({ ...previous, visual: event.target.checked }))}
              />
              视觉
            </label>
            <label>
              <input
                type="checkbox"
                aria-label="显示碰撞几何"
                checked={options.collision}
                onChange={(event) => setOptions((previous) => ({ ...previous, collision: event.target.checked }))}
              />
              碰撞
            </label>
            <label>
              组
              <select
                aria-label="资产几何组"
                value={options.group}
                onChange={(event) => setOptions((previous) => ({ ...previous, group: event.target.value }))}
              >
                <option value="all">全部</option>
                {groups.map((group) => (
                  <option key={group} value={group}>
                    {group}
                  </option>
                ))}
              </select>
            </label>
          </>
        )}
      </div>
      <div className="asset-viewer-stage">
        <div ref={host} className="asset-viewer-canvas" />
        {loading && (
          <p className="asset-viewer-overlay" role="status">
            <LoaderCircle size={16} className="spin" />
            正在加载三维预览…
          </p>
        )}
        {error && (
          <p className="asset-viewer-overlay registry-error" role="alert">
            三维加载失败：{error}
          </p>
        )}
      </div>
      <p className="asset-viewer-help">
        拖动旋转，滚轮 / 双指缩放，右键 / 双指拖动平移。
        {source.kind === 'native'
          ? '右手 Z 向上；碰撞几何按 contype / conaffinity 区分。显示编译初态，不播放物理步进。无限平面以 4 m 方片示意。'
          : 'glTF 右手 Y 向上；显示默认场景与材质，不执行动画或物理。'}
        {!loading && !error && <span role="status"> 已加载 {count} 个网格。</span>}
      </p>
    </div>
  )
}

export default function AssetPreview({ resource, busy, onBusy, showNotice }: Props) {
  const [reports, setReports] = useState<Inspection[]>([]),
    [selectedId, setSelectedId] = useState('')
  const [historyError, setHistoryError] = useState(''),
    [historyLoading, setHistoryLoading] = useState(false),
    [error, setError] = useState(''),
    [operation, setOperation] = useState('')
  const [source, setSource] = useState<PreviewSource | null>(null),
    [geometryLoading, setGeometryLoading] = useState(false)
  const mounted = useRef(true),
    request = useRef<AbortController | null>(null)
  const base = `/asset-inspections/${encodeURIComponent(resource.resource_id)}/versions/${encodeURIComponent(resource.version_id)}`
  const format = String(resource.data.format || ''),
    entrypoint = String(resource.data.entrypoint || '')
  const native =
    resource.kind === 'asset'
      ? ['mjcf', 'urdf'].includes(format)
      : resource.data.engine === 'mujoco' && /\.(xml|urdf)$/i.test(entrypoint)
  const visual = resource.kind === 'asset' ? format === 'glb' : /\.glb$/i.test(entrypoint)
  const selected = reports.find((report) => report.id === selectedId)
  const pendingId = reports.find(
    (report) => report.id.startsWith('inspection-') && ['queued', 'running'].includes(report.status),
  )?.id
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      request.current?.abort()
    }
  }, [])
  useEffect(() => {
    if (!native) return
    const controller = new AbortController()
    setHistoryLoading(true)
    void api<{ items: Inspection[] }>(base, { signal: controller.signal })
      .then((result) => {
        if (!controller.signal.aborted) {
          setReports(result.items)
          setSelectedId(result.items[0]?.id || '')
        }
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setHistoryError(message(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setHistoryLoading(false)
      })
    return () => controller.abort()
  }, [base, native])
  const cancelInspection = async () => {
    if (!pendingId) return
    try {
      const result = await api<Inspection>(`${base}/requests/${encodeURIComponent(pendingId)}/cancel`, {
        method: 'POST',
      })
      setReports((items) => items.map((item) => (item.id === result.id ? result : item)))
    } catch (error) {
      setHistoryError(message(error))
    }
  }
  useEffect(() => {
    if (!pendingId) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const refresh = async () => {
      try {
        const value = await api<Inspection>(`${base}/requests/${encodeURIComponent(pendingId)}`, {
          signal: controller.signal,
        })
        if (controller.signal.aborted) return
        setReports((previous) => previous.map((item) => (item.id === value.id ? value : item)))
        setHistoryError('')
        if (['queued', 'running'].includes(value.status)) timer = setTimeout(refresh, 700)
      } catch (cause) {
        if (controller.signal.aborted) return
        setHistoryError(message(cause))
        timer = setTimeout(refresh, 2500)
      }
    }
    void refresh()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [base, pendingId])
  useEffect(() => {
    if (!native) return
    setSource(null)
    setError('')
    if (!selected?.geometry?.url) {
      setGeometryLoading(false)
      return
    }
    const controller = new AbortController()
    setGeometryLoading(true)
    void readServer(selected.geometry.url, controller.signal)
      .then((response) => response.json())
      .then((geometry: Geometry) => {
        if (!controller.signal.aborted) setSource({ kind: 'native', geometry })
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setError(message(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setGeometryLoading(false)
      })
    return () => controller.abort()
  }, [selected, native])
  const run = async () => {
    if (busy || operation || historyLoading || pendingId) return
    const controller = new AbortController()
    request.current = controller
    onBusy(true)
    setError('')
    setOperation(native ? '正在加载引擎并检查 10 步物理' : '正在核对 GLB 文件并准备预览')
    try {
      if (native) {
        const report = await api<Inspection>(base, {
          method: 'POST',
          headers: { Prefer: 'respond-async' },
          persistSubmission: true,
          body: JSON.stringify({ steps: 10 }),
          signal: controller.signal,
        })
        if (!mounted.current) return
        setReports((previous) => [report, ...previous.filter((item) => item.id !== report.id)].slice(0, 10))
        setSelectedId(report.id)
        setHistoryError('')
        showNotice(
          ['queued', 'running'].includes(report.status)
            ? '检查已提交，可离开后从本版本重新打开。'
            : '资产原生检查已完成',
        )
      } else {
        setSource(null)
        const bundle = await api<VisualBundle>(`${base}/visual-bundle`, { signal: controller.signal })
        if (mounted.current) setSource({ kind: 'glb', bundle })
      }
    } catch (cause) {
      if (!controller.signal.aborted && mounted.current) setError(message(cause))
    } finally {
      onBusy(false)
      if (mounted.current) setOperation('')
      if (request.current === controller) request.current = null
    }
  }
  return (
    <section className="asset-preview" aria-label="资产交互预览与原生检查">
      <div className="asset-preview-heading">
        <h4>
          <Box size={16} />
          资产预览与原生检查
        </h4>
        <span className="registry-chip">{native ? 'MuJoCo' : visual ? 'GLB 可视化' : '支持范围'}</span>
      </div>
      {native || visual ? (
        <>
          <p className="registry-section-note">
            {native
              ? '对当前固定版本执行引擎加载和 10 步有限值检查，读取编译后的初态几何。此检查不授予任务执行资格。'
              : '从当前固定版本的完整文件包读取 GLB 网格与材质。可视化加载不验证质量、碰撞或任务执行。'}
          </p>
          <button
            className="button primary"
            aria-label={native ? '加载资产并检查10步物理' : '加载GLB交互预览'}
            disabled={busy || !!operation || historyLoading || !!pendingId}
            onClick={() => void run()}
          >
            {operation ? (
              <LoaderCircle size={16} className="spin" />
            ) : native ? (
              <FlaskConical size={16} />
            ) : (
              <Box size={16} />
            )}{' '}
            {native ? '加载资产并检查 10 步物理' : '加载 GLB 交互预览'}
          </button>
          {pendingId && (
            <button className="text-button" onClick={() => void cancelInspection()}>
              取消原生检查
            </button>
          )}
          {operation && (
            <p className="native-pending" role="status">
              {operation}…
            </p>
          )}
          {error && (
            <p className="registry-error" role="alert">
              {error}
            </p>
          )}
          {historyLoading && <p role="status">正在读取此版本的检查历史…</p>}
          {historyError && (
            <p className="registry-error" role="alert">
              检查历史读取失败：{historyError}
            </p>
          )}
          {native && reports.length > 0 && (
            <label>
              本版本检查历史（最近 10 次）
              <select
                aria-label="资产检查历史"
                disabled={busy}
                value={selectedId}
                onChange={(event) => setSelectedId(event.target.value)}
              >
                {reports.map((report) => (
                  <option key={report.id} value={report.id}>
                    {new Date(report.created_at).toLocaleString('zh-CN', { hour12: false })}，加载
                    {stage(report.engine_load.status)}，物理{stage(report.physics.status)}
                  </option>
                ))}
              </select>
            </label>
          )}
          {selected && (
            <>
              {selected.status === 'cancelled' && <p role="status">本次原生检查已取消。</p>}
              {selected.archived && <p role="status">这次检查已归档。可查看原编号和检查结果，几何预览保留最近十次。</p>}
              {['queued', 'running'].includes(selected.status) && (
                <p role="status">
                  {selected.status === 'queued' ? '排队等待检查' : '正在核验文件并执行原生检查'} · {selected.id}
                  {selected.dispatch?.queue_deadline_at &&
                    ` · 排队截止 ${new Date(selected.dispatch.queue_deadline_at).toLocaleTimeString('zh-CN')}`}
                </p>
              )}
              <div className="asset-inspection-stages" aria-label="资产检查阶段">
                <div>
                  <span>引擎加载</span>
                  <strong className={`asset-stage-${selected.engine_load.status}`}>
                    {stage(selected.engine_load.status)}
                  </strong>
                </div>
                <div>
                  <span>短步物理</span>
                  <strong className={`asset-stage-${selected.physics.status}`}>{stage(selected.physics.status)}</strong>
                  <small>
                    {selected.physics.completed_steps ?? 0} / {selected.physics.requested_steps ?? 10} 步，有限值{' '}
                    {selected.physics.finite === true ? '是' : selected.physics.finite === false ? '否' : '未检查'}
                  </small>
                </div>
                <div>
                  <span>任务执行</span>
                  <strong>未检查</strong>
                  <small>不代表任务可运行或成功</small>
                </div>
              </div>
              {selected.error != null && (
                <p className="registry-error" role="alert">
                  {message(selected.error)}
                </p>
              )}
              {selected.engine_load.diagnosis && (
                <p className="registry-error" role="alert">
                  引擎加载诊断：{selected.engine_load.diagnosis}
                </p>
              )}
              {selected.physics.diagnosis && (
                <p className="registry-error" role="alert">
                  物理检查诊断：{selected.physics.diagnosis}
                </p>
              )}
              {selected.model && (
                <dl className="asset-model-facts">
                  <dt>引擎</dt>
                  <dd>
                    {selected.model.engine || 'MuJoCo'} {selected.model.engine_version}
                  </dd>
                  <dt>自由度</dt>
                  <dd>
                    nq {selected.model.nq ?? '—'} / nv {selected.model.nv ?? '—'} / nu {selected.model.nu ?? '—'}
                  </dd>
                  <dt>刚体 / 几何</dt>
                  <dd>
                    {selected.model.body_count ?? '—'} / {selected.model.geom_count ?? '—'}
                  </dd>
                  <dt>仿真时间</dt>
                  <dd>{selected.physics.simulation_seconds ?? '—'} 秒</dd>
                  <dt>接触数</dt>
                  <dd>
                    {selected.physics.contacts_initial?.count ?? '—'} → {selected.physics.contacts_final?.count ?? '—'}
                  </dd>
                  <dt>最小接触距离</dt>
                  <dd>
                    {selected.physics.contacts_initial?.min_distance ?? '—'} →{' '}
                    {selected.physics.contacts_final?.min_distance ?? '—'} m（带符号）
                  </dd>
                </dl>
              )}
              {!!selected.physics.warnings?.length && (
                <div className="asset-preview-warning">
                  <strong>物理警告</strong>
                  <pre>{bounded(selected.physics.warnings)}</pre>
                </div>
              )}
              {selected.geometry?.complete === false && (
                <div className="asset-preview-warning" role="status">
                  几何预览不完整；省略项：<pre>{bounded(selected.geometry.omitted_geoms)}</pre>
                </div>
              )}
              {!!selected.limitations?.length && (
                <ul className="asset-preview-limits">
                  {selected.limitations.map((item, index) => (
                    <li key={index}>{item}</li>
                  ))}
                </ul>
              )}
              <details>
                <summary>检查身份与模型属性</summary>
                <p>
                  检查 ID：<code>{selected.id}</code>；下列属性按服务端上限返回，长文本显示会截断。
                </p>
                <pre>
                  {bounded({
                    runtime_identity: selected.runtime_identity,
                    model: selected.model,
                    geometry: selected.geometry,
                  })}
                </pre>
              </details>
            </>
          )}
          {visual && (
            <div className="asset-inspection-stages">
              <div>
                <span>引擎加载</span>
                <strong>未检查</strong>
              </div>
              <div>
                <span>物理</span>
                <strong>未检查</strong>
              </div>
              <div>
                <span>任务执行</span>
                <strong>未检查</strong>
              </div>
            </div>
          )}
          {geometryLoading && <p role="status">正在读取初态几何…</p>}
          {source && (
            <>
              <PreviewViewport source={source} />
              {source.kind === 'native' &&
                source.geometry.complete === false &&
                selected?.geometry?.complete !== false && (
                  <p className="asset-preview-warning">几何预览不完整：{bounded(source.geometry.omitted_geoms)}</p>
                )}
              {source.kind === 'native' && source.geometry.omitted_geom_count !== undefined && (
                <p className="asset-preview-warning">省略几何总数：{source.geometry.omitted_geom_count}</p>
              )}
              {source.kind === 'native' && !!source.geometry.limitations?.length && (
                <ul className="asset-preview-limits">
                  {source.geometry.limitations.map((item, index) => (
                    <li key={index}>{item}</li>
                  ))}
                </ul>
              )}
              {source.kind === 'glb' && !!source.bundle.limitations?.length && (
                <ul className="asset-preview-limits">
                  {source.bundle.limitations.map((item, index) => (
                    <li key={index}>{item}</li>
                  ))}
                </ul>
              )}
            </>
          )}
        </>
      ) : (
        <p className="registry-section-note">
          {format === 'primitive'
            ? '无文件 primitive 请使用上方 Panda 原生工作台创建模板、采样并试运行。'
            : '当前支持 MJCF / URDF 资产、具有 XML / URDF 入口的 MuJoCo 适配，以及 GLB 资产 / 适配版本可视化。此格式尚无交互预览。'}
        </p>
      )}
    </section>
  )
}
