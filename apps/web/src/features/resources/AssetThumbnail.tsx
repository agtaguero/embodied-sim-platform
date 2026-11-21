import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import { disposeObject, loadGLB, nativeObjects, readServer, validateBounds } from './AssetPreview'
import type { Geometry, VisualBundle } from './AssetPreview'
import './AssetThumbnail.css'

export type AssetThumbnailPreview =
  | { kind: 'native'; url: string; sha256: string; report_id: string; historical: true }
  | { kind: 'glb'; url: string; resource_sha256: string }
  | null
type Preview = NonNullable<AssetThumbnailPreview>
type Thumbnail = { image: string; partial: boolean } | { error: string }
type Listener = (result: Thumbnail) => void
type Job = { key: string; preview: Preview; listeners: Set<Listener>; controller: AbortController; started: boolean }
type Props = { name: string; preview: AssetThumbnailPreview; reason?: string }

const MAX_CONCURRENT = 2,
  MAX_CACHE = 48,
  WIDTH = 480,
  HEIGHT = 300
// Cache only PNG strings, never scenes, GPU resources or object URLs.
// Identity includes the immutable resource version URL and geometry/report digest.
const cache = new Map<string, Thumbnail>(),
  jobs = new Map<string, Job>(),
  queue: Job[] = []
let running = 0
const previewKey = (preview: Preview) =>
  preview.kind === 'native'
    ? `native:${preview.url}:${preview.report_id}:${preview.sha256}`
    : `glb:${preview.url}:${preview.resource_sha256}`
const aborted = () => new DOMException('缩略图已取消', 'AbortError')
const checkAbort = (signal: AbortSignal) => {
  if (signal.aborted) throw aborted()
}
const failure = (cause: unknown) => (cause instanceof Error ? cause.message : '无法读取资产几何').slice(0, 300)

async function readBounded(response: Response, limit: number, signal: AbortSignal): Promise<ArrayBuffer> {
  if (Number(response.headers.get('content-length')) > limit) throw new Error('预览数据超过大小上限')
  if (!response.body) throw new Error('预览响应没有内容')
  const reader = response.body.getReader(),
    chunks: Uint8Array[] = []
  let length = 0,
    complete = false
  try {
    for (;;) {
      checkAbort(signal)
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

async function renderThumbnail(preview: Preview, signal: AbortSignal): Promise<Thumbnail> {
  const manager = new THREE.LoadingManager(),
    objectURLs: string[] = []
  const scene = new THREE.Scene()
  let content: THREE.Group | undefined,
    scenes: THREE.Group[] = [],
    renderer: THREE.WebGLRenderer | undefined,
    partial = false
  const cancel = () => manager.abort()
  signal.addEventListener('abort', cancel, { once: true })
  try {
    checkAbort(signal)
    const response = await readServer(preview.url, signal)
    const bytes = await readBounded(response, preview.kind === 'native' ? 16 * 1024 * 1024 : 1024 * 1024, signal)
    checkAbort(signal)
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
      // Match the detailed viewer: show visual geoms when present, otherwise collision geoms.
      const hasVisual = geometry.geoms.some((geom) => !geom.contype && !geom.conaffinity)
      if (hasVisual)
        content.traverse((object) => {
          if (object.userData.nativeGeom && object.userData.collision) object.visible = false
        })
    } else {
      // This fixed-version endpoint performs the existing GLB extension / size preflight.
      const bundle = JSON.parse(new TextDecoder().decode(bytes)) as VisualBundle
      if (bundle.resource?.content_sha256 !== preview.resource_sha256)
        throw new Error('GLB 文件包与当前固定版本摘要不符')
      const loaded = await loadGLB(bundle, signal, manager, objectURLs)
      content = loaded.root
      scenes = loaded.scenes
    }
    checkAbort(signal)
    content.updateWorldMatrix(true, true)
    validateBounds(new THREE.Box3().setFromObject(content))
    const bounds = new THREE.Box3(),
      allBounds = new THREE.Box3()
    let drawable = 0
    content.traverseVisible((object) => {
      const mesh = object as THREE.Mesh
      if (!('geometry' in object) || !(mesh.geometry?.index?.count ?? mesh.geometry?.getAttribute('position')?.count))
        return
      const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material]
      if (!materials.some((material) => material.visible && (!material.transparent || material.opacity > 0))) return
      const meshBounds = new THREE.Box3().setFromObject(mesh)
      allBounds.union(meshBounds)
      drawable++
      if (!(preview.kind === 'native' && mesh.userData.plane)) bounds.union(meshBounds)
    })
    if (!drawable || allBounds.isEmpty() || allBounds.getSize(new THREE.Vector3()).lengthSq() === 0)
      throw new Error('此版本没有可绘制的可见网格')
    if (bounds.isEmpty()) bounds.copy(allBounds)
    validateBounds(bounds)
    scene.add(content)
    // Radix slate-11 ground light.
    scene.add(new THREE.HemisphereLight(0xffffff, 0x60646c, 2.4))
    const keyLight = new THREE.DirectionalLight(0xffffff, 3)
    keyLight.position.set(5, 4, 8)
    scene.add(keyLight)
    const fill = new THREE.DirectionalLight(0xffffff, 1.2)
    fill.position.set(-4, -2, 3)
    scene.add(fill)
    const camera = new THREE.PerspectiveCamera(40, WIDTH / HEIGHT, 0.001, 10000)
    camera.up.set(0, preview.kind === 'native' ? 0 : 1, preview.kind === 'native' ? 1 : 0)
    const center = bounds.getCenter(new THREE.Vector3()),
      radius = Math.max(bounds.getSize(new THREE.Vector3()).length() / 2, 0.01)
    const direction = preview.kind === 'native' ? new THREE.Vector3(1.4, -1.8, 1.2) : new THREE.Vector3(1.4, 1.2, 1.8)
    const distance = (radius / Math.sin(THREE.MathUtils.degToRad(camera.fov / 2))) * 1.15
    camera.position.copy(center).add(direction.normalize().multiplyScalar(distance))
    camera.lookAt(center)
    camera.near = Math.max(radius / 1000, 0.00001)
    camera.far = Math.max(radius * 1000, 100)
    camera.updateProjectionMatrix()
    checkAbort(signal)
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true })
    } catch {
      throw new Error('当前浏览器无法创建 WebGL 三维画布')
    }
    renderer.setPixelRatio(1)
    renderer.setSize(WIDTH, HEIGHT)
    renderer.setClearColor(0xf0f0f3) // Radix slate-3
    renderer.outputColorSpace = THREE.SRGBColorSpace
    renderer.render(scene, camera)
    if (renderer.getContext().isContextLost()) throw new Error('WebGL 上下文已丢失，无法生成缩略图')
    const image = renderer.domElement.toDataURL('image/png')
    if (!image.startsWith('data:image/png')) throw new Error('浏览器未能导出缩略图')
    return { image, partial }
  } finally {
    signal.removeEventListener('abort', cancel)
    manager.abort()
    disposeObject([scene, ...scenes, ...(content ? [content] : [])])
    renderer?.dispose()
    renderer?.forceContextLoss()
    renderer?.domElement.remove()
    for (const url of objectURLs) URL.revokeObjectURL(url)
  }
}

function remember(key: string, result: Thumbnail) {
  cache.delete(key)
  cache.set(key, result)
  while (cache.size > MAX_CACHE) cache.delete(cache.keys().next().value!)
}

function pump() {
  while (running < MAX_CONCURRENT && queue.length) {
    const job = queue.shift()!
    if (!job.listeners.size || job.controller.signal.aborted) continue
    job.started = true
    running++
    let timedOut = false
    const timer = window.setTimeout(() => {
      timedOut = true
      job.controller.abort()
    }, 30_000)
    void renderThumbnail(job.preview, job.controller.signal)
      .catch((cause: unknown): Thumbnail => ({
        error: timedOut ? '缩略图读取超时，请重新打开列表重试' : failure(cause),
      }))
      .then((result) => {
        if (!job.listeners.size || (job.controller.signal.aborted && !timedOut)) return
        // Transient failures are not cached; revisiting a card can retry a missing file or context.
        if ('image' in result) remember(job.key, result)
        for (const notify of job.listeners) notify(result)
      })
      .finally(() => {
        window.clearTimeout(timer)
        running--
        if (jobs.get(job.key) === job) jobs.delete(job.key)
        pump()
      })
  }
}

function subscribe(preview: Preview, notify: Listener) {
  const key = previewKey(preview),
    cached = cache.get(key)
  if (cached) {
    remember(key, cached)
    notify(cached)
    return () => undefined
  }
  let job = jobs.get(key)
  if (!job) {
    job = { key, preview, listeners: new Set(), controller: new AbortController(), started: false }
    jobs.set(key, job)
    queue.push(job)
  }
  job.listeners.add(notify)
  pump()
  const subscribed = job
  return () => {
    subscribed.listeners.delete(notify)
    if (subscribed.listeners.size) return
    subscribed.controller.abort()
    if (jobs.get(key) === subscribed) jobs.delete(key)
    if (!subscribed.started) {
      const index = queue.indexOf(subscribed)
      if (index >= 0) queue.splice(index, 1)
    }
  }
}

export default function AssetThumbnail({ name, preview, reason }: Props) {
  const host = useRef<HTMLSpanElement>(null),
    key = preview ? previewKey(preview) : ''
  const currentPreview = useRef(preview)
  currentPreview.current = preview
  const [visibility, setVisibility] = useState({ key: '', visible: false })
  const [state, setState] = useState<{ key: string; result: Thumbnail } | null>(null)
  const visible = visibility.key === key && visibility.visible,
    result = state?.key === key ? state.result : null
  useEffect(() => {
    if (!host.current || !key) return
    if (typeof IntersectionObserver === 'undefined') {
      setVisibility({ key, visible: true })
      return
    }
    const observer = new IntersectionObserver((entries) =>
      setVisibility({ key, visible: entries.some((entry) => entry.isIntersecting) }),
    )
    observer.observe(host.current)
    return () => observer.disconnect()
  }, [key])
  useEffect(() => {
    const source = currentPreview.current
    if (!visible || !source) return
    setState(null)
    return subscribe(source, (result) => setState({ key, result }))
  }, [key, visible])
  const caption = preview?.kind === 'native' ? '历史检查几何' : '固定版本 GLB'
  const detail = !preview
    ? reason || '此版本尚无可预览记录'
    : result && 'error' in result
      ? result.error
      : preview.kind === 'native'
        ? '读取历史检查几何，不启动原生检查'
        : '读取固定版本网格与材质'
  return (
    <span ref={host} className="asset-thumbnail" aria-label={`${name}的静态缩略图`}>
      {result && 'image' in result ? (
        <>
          <img src={result.image} width={WIDTH} height={HEIGHT} alt={`${name} / ${caption}静态预览`} decoding="async" />
          <span
            className="asset-thumbnail-caption"
            title="仅展示可视几何；不代表引擎加载、物理或任务验证通过。原生无限平面沿详细预览约定以有限方片显示。"
          >
            {caption}
            {result.partial ? '，几何不完整' : ''}
          </span>
        </>
      ) : (
        <span className="asset-thumbnail-placeholder" role="status" title={detail}>
          <strong>
            {!preview
              ? '暂无缩略图'
              : result && 'error' in result
                ? '缩略图不可用'
                : visible
                  ? '正在读取真实几何…'
                  : '等待进入可见区域'}
          </strong>
          {result && 'error' in result && <span>{detail}</span>}
        </span>
      )}
    </span>
  )
}
