import { useEffect, useRef, useState } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js'
import { loadBenchmarkVisual } from './benchmark-visuals'
import type { BenchmarkVisualBundle } from './benchmark-visuals'
import { disposeObject, validateBounds } from './AssetPreview'

export default function BenchmarkPreview({ bundle }: { bundle: BenchmarkVisualBundle }) {
  const host = useRef<HTMLDivElement>(null),
    reset = useRef<() => void>(() => {})
  const [status, setStatus] = useState('正在读取实际模型文件…'),
    [error, setError] = useState('')
  useEffect(() => {
    const element = host.current
    if (!element) return
    const abort = new AbortController(),
      urls: string[] = []
    let renderer: THREE.WebGLRenderer | undefined,
      controls: OrbitControls | undefined,
      observer: ResizeObserver | undefined,
      object: THREE.Object3D | undefined,
      environment: THREE.WebGLRenderTarget | undefined
    setError('')
    setStatus('正在读取实际模型文件…')
    void (async () => {
      try {
        let lastUpdate = -Infinity
        const loaded = await loadBenchmarkVisual(bundle, abort.signal, urls, (received, total) => {
          if (abort.signal.aborted) return
          const now = performance.now()
          if (received !== total && now - lastUpdate < 200) return
          lastUpdate = now
          setStatus(
            received === total
              ? '文件已接收，正在校验并解析模型…'
              : `正在下载模型 · ${(received / 1024 ** 2).toFixed(1)} / ${(total / 1024 ** 2).toFixed(1)} MiB`,
          )
        })
        object = loaded.object
        if (abort.signal.aborted) {
          disposeObject(object)
          urls.forEach((url) => URL.revokeObjectURL(url))
          return
        }
        const bounds = new THREE.Box3().setFromObject(object)
        validateBounds(bounds)
        const center = bounds.getCenter(new THREE.Vector3()),
          extent = bounds.getSize(new THREE.Vector3()).length()
        if (!extent) throw new Error('模型包围盒为空')
        renderer = new THREE.WebGLRenderer({ antialias: true })
        renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
        renderer.setClearColor(0xf0f3f7)
        renderer.domElement.setAttribute('aria-label', 'Benchmark 真实资产三维预览')
        renderer.domElement.setAttribute('role', 'img')
        element.appendChild(renderer.domElement)
        const scene = new THREE.Scene(),
          camera = new THREE.PerspectiveCamera(40, 1, extent / 10000, extent * 100)
        const room = new RoomEnvironment(),
          lighting = new THREE.PMREMGenerator(renderer)
        environment = lighting.fromScene(room, 0.04)
        scene.environment = environment.texture
        room.dispose()
        lighting.dispose()
        camera.up.set(0, loaded.up === 'y' ? 1 : 0, loaded.up === 'z' ? 1 : 0)
        scene.add(object, new THREE.HemisphereLight(0xffffff, 0x687080, 2.6))
        const light = new THREE.DirectionalLight(0xffffff, 3)
        light.position.copy(center).add(new THREE.Vector3(extent, extent, extent))
        scene.add(light)
        controls = new OrbitControls(camera, renderer.domElement)
        const draw = () => renderer?.render(scene, camera)
        reset.current = () => {
          camera.position
            .copy(center)
            .add(
              loaded.up === 'y'
                ? new THREE.Vector3(extent, extent * 0.65, extent)
                : new THREE.Vector3(extent, -extent, extent * 0.65),
            )
          controls!.target.copy(center)
          controls!.update()
          draw()
        }
        reset.current()
        controls.addEventListener('change', draw)
        observer = new ResizeObserver(() => {
          const width = Math.max(1, element.clientWidth),
            height = Math.max(1, element.clientHeight)
          camera.aspect = width / height
          camera.updateProjectionMatrix()
          renderer?.setSize(width, height, false)
          draw()
        })
        observer.observe(element)
        setStatus(`已加载真实几何 · ${loaded.meshes} 个网格 · ${loaded.vertices.toLocaleString()} 个顶点`)
      } catch (cause) {
        if (!abort.signal.aborted) {
          setError(cause instanceof Error ? cause.message : '模型加载失败')
          setStatus('')
        }
      }
    })()
    return () => {
      abort.abort()
      observer?.disconnect()
      controls?.dispose()
      renderer?.setAnimationLoop(null)
      if (object) disposeObject(object)
      environment?.dispose()
      renderer?.dispose()
      renderer?.forceContextLoss()
      renderer?.domElement.remove()
      urls.forEach((url) => URL.revokeObjectURL(url))
      reset.current = () => {}
    }
  }, [bundle])
  return (
    <div className="benchmark-preview">
      <div className="benchmark-preview-toolbar">
        <span role="status">{status}</span>
        <button className="button secondary" onClick={() => reset.current()}>
          重置视角
        </button>
      </div>
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      <div className="benchmark-preview-canvas" ref={host} />
      <p className="registry-section-note">拖动旋转 · 滚轮缩放 · 右键平移。{bundle.limitations.join('；')}</p>
    </div>
  )
}
