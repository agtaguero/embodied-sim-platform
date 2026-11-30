import * as THREE from 'three'
import { OBJLoader } from 'three/addons/loaders/OBJLoader.js'
import { MTLLoader } from 'three/addons/loaders/MTLLoader.js'
import { STLLoader } from 'three/addons/loaders/STLLoader.js'
import { PLYLoader } from 'three/addons/loaders/PLYLoader.js'
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js'
import { USDLoader } from 'three/addons/loaders/USDLoader.js'
import { ColladaLoader } from 'three/addons/loaders/ColladaLoader.js'
import { disposeObject } from './AssetPreview'
import { fetchApi, readJsonResponse } from '../../shared/api'

export type VisualFile = { path: string; size_bytes: number; sha256: string; url: string }
export type BenchmarkVisualBundle = {
  entrypoint: string
  format: string
  files: VisualFile[]
  total_bytes: number
  limitations: string[]
  texture_aliases?: Record<string, string>
}
const base = 'https://benchmark-assets.invalid/'
const child = (element: Element, tag: string) => Array.from(element.children).find((item) => item.tagName === tag)
const numbers = (text: string | null | undefined, fallback: number[]) => {
  if (!text) return fallback
  const values = text.trim().split(/\s+/).map(Number)
  if (values.some((value) => !Number.isFinite(value))) throw new Error('模型变换包含无效数值')
  return values
}
const xyz = (values: number[]): [number, number, number] => {
  if (values.length !== 3) throw new Error('模型向量必须为三个分量')
  return values as [number, number, number]
}
const material = () => new THREE.MeshStandardMaterial({ color: 0xaab9cf, roughness: 0.65, metalness: 0.08 })
const mime = (path: string) =>
  /\.png$/i.test(path)
    ? 'image/png'
    : /\.jpe?g$/i.test(path)
      ? 'image/jpeg'
      : /\.webp$/i.test(path)
        ? 'image/webp'
        : 'application/octet-stream'

export async function loadBenchmarkVisual(bundle: BenchmarkVisualBundle, signal: AbortSignal, urls: string[]) {
  const bytes = new Map<string, ArrayBuffer>()
  const blobs = new Map<string, string>()
  // Resolve every request from the verified closure. Loaders cannot fetch an
  // arbitrary network URL or silently substitute a different local file.
  const manager = new THREE.LoadingManager()
  const owned = new Set<THREE.Object3D>()
  const textureErrors: string[] = []
  let pendingTextures = 0,
    finishTextures: (() => void) | undefined
  const start = manager.itemStart.bind(manager),
    end = manager.itemEnd.bind(manager)
  manager.itemStart = (url) => {
    pendingTextures++
    start(url)
  }
  manager.itemEnd = (url) => {
    end(url)
    pendingTextures--
    if (!pendingTextures) finishTextures?.()
  }
  manager.onError = () => {
    textureErrors.push('实际模型的纹理或依赖文件无法解码')
  }
  try {
    manager.setURLModifier((url) => {
      if (url.startsWith('blob:')) return url // USDZ's own in-memory archive images.
      const parsed = new URL(url, base)
      if (parsed.origin !== new URL(base).origin) throw new Error('模型引用了未登记的外部资源')
      const path = decodeURIComponent(parsed.pathname.slice(1))
      const objectURL = blobs.get(path)
      if (!objectURL) throw new Error('视觉依赖未包含：' + path)
      return objectURL
    })
    let cursor = 0
    await Promise.all(
      Array.from({ length: Math.min(4, bundle.files.length) }, async () => {
        while (cursor < bundle.files.length) {
          const file = bundle.files[cursor++]
          signal.throwIfAborted()
          const response = await fetchApi(file.url, { signal, credentials: 'same-origin', redirect: 'error' })
          if (!response.ok) await readJsonResponse(response)
          const data = await response.arrayBuffer()
          if (data.byteLength !== file.size_bytes) throw new Error('模型文件长度已变化：' + file.path)
          const digest = Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', data)), (v) =>
            v.toString(16).padStart(2, '0'),
          ).join('')
          if (digest !== file.sha256) throw new Error('模型文件摘要不符：' + file.path)
          signal.throwIfAborted()
          bytes.set(file.path, data)
          const url = URL.createObjectURL(new Blob([data], { type: mime(file.path) }))
          blobs.set(file.path, url)
          urls.push(url)
        }
      }),
    )
    const relative = (entry: string, value: string) => {
      if (value.startsWith('package://')) {
        const [name, ...tail] = value.slice(10).split('/')
        const parents = entry.split('/').slice(0, -1),
          index = parents.lastIndexOf(name)
        if (index < 0) throw new Error('无法解析 URDF package：' + name)
        return [...parents.slice(0, index + 1), ...tail].join('/')
      }
      const url = new URL(value, new URL(entry, base))
      if (url.origin !== new URL(base).origin) throw new Error('模型含外部文件引用')
      return decodeURIComponent(url.pathname.slice(1)).split('/').filter(Boolean).join('/')
    }
    const raw = (path: string) => {
      const data = bytes.get(path)
      if (!data) throw new Error('模型依赖缺失：' + path)
      return data
    }
    const text = (path: string) => new TextDecoder().decode(raw(path))
    const xml = (path: string) => {
      const doc = new DOMParser().parseFromString(text(path), 'application/xml')
      if (doc.querySelector('parsererror')) throw new Error('模型 XML 无法解析')
      return doc.documentElement
    }
    const parseMeshData = async (path: string): Promise<THREE.Object3D> => {
      signal.throwIfAborted()
      const ext = path.split('.').pop()?.toLowerCase()
      const data = raw(path)
      if (ext === 'glb') {
        const gltf = await new GLTFLoader(manager).parseAsync(data, new URL('.', new URL(path, base)).href)
        if (gltf.animations.length) throw new Error('静态预览不播放动画')
        return gltf.scene
      }
      if (['usd', 'usda', 'usdc', 'usdz'].includes(ext || ''))
        return new Promise((resolve, reject) =>
          new USDLoader(manager).parse(data, new URL('.', new URL(path, base)).href, resolve, reject),
        )
      if (ext === 'obj') {
        const source = text(path),
          loader = new OBJLoader(manager)
        const match = /^mtllib\s+(.+)$/m.exec(source)
        if (match) {
          const mtl = relative(path, match[1].trim())
          const materials = new MTLLoader(manager).parse(text(mtl), new URL('.', new URL(mtl, base)).href)
          loader.setMaterials(materials)
        }
        return loader.parse(source)
      }
      if (ext === 'dae') {
        const model = new ColladaLoader(manager).parse(text(path), new URL('.', new URL(path, base)).href)
        if (!model) throw new Error('Collada 模型无法解析')
        return model.scene
      }
      let geometry: THREE.BufferGeometry
      if (ext === 'stl') geometry = new STLLoader().parse(data)
      else if (ext === 'ply') geometry = new PLYLoader().parse(data)
      else if (ext === 'msh') {
        const view = new DataView(data)
        if (data.byteLength < 16) throw new Error('MuJoCo mesh 文件头不完整')
        const [vertices, normals, uv, faces] = [0, 4, 8, 12].map((offset) => view.getInt32(offset, true))
        if (
          [vertices, normals, uv, faces].some((v) => v < 0 || v > 2000000) ||
          16 + 12 * vertices + 12 * normals + 8 * uv + 12 * faces !== data.byteLength
        )
          throw new Error('MuJoCo mesh 尺寸无效')
        geometry = new THREE.BufferGeometry()
        geometry.setAttribute(
          'position',
          new THREE.BufferAttribute(new Float32Array(data.slice(16, 16 + vertices * 12)), 3),
        )
        const faceOffset = 16 + vertices * 12 + normals * 12 + uv * 8
        const indices = new Uint32Array(data.slice(faceOffset))
        if (indices.some((index) => index >= vertices)) throw new Error('MuJoCo mesh 三角面索引越界')
        geometry.setIndex(new THREE.BufferAttribute(indices, 1))
        if (uv === vertices)
          geometry.setAttribute(
            'uv',
            new THREE.BufferAttribute(new Float32Array(data.slice(16 + vertices * 12 + normals * 12, faceOffset)), 2),
          )
      } else throw new Error('尚未支持此几何格式：' + ext)
      geometry.computeVertexNormals()
      return new THREE.Mesh(geometry, material())
    }
    const parseMesh = async (path: string) => {
      const object = await parseMeshData(path)
      owned.add(object)
      return object
    }
    const transform = (group: THREE.Object3D, attributes: Record<string, string>, angle = 1) => {
      group.position.fromArray(xyz(numbers(attributes.pos || attributes.xyz, [0, 0, 0])))
      if (attributes.quat) {
        const q = numbers(attributes.quat, [])
        if (q.length !== 4 || Math.hypot(...q) < 1e-12) throw new Error('无效的四元数')
        group.quaternion.set(q[1], q[2], q[3], q[0]).normalize()
      } else if (attributes.axisangle) {
        const a = numbers(attributes.axisangle, [])
        if (a.length !== 4) throw new Error('无效的轴角')
        group.quaternion.setFromAxisAngle(new THREE.Vector3(a[0], a[1], a[2]).normalize(), a[3] * angle)
      } else if (attributes.rpy || attributes.euler) {
        const a = xyz(numbers(attributes.rpy || attributes.euler, [0, 0, 0])).map((v) => v * angle)
        group.rotation.set(a[0], a[1], a[2], attributes.rpy ? 'ZYX' : 'XYZ')
      } else if (attributes.xyaxes || attributes.zaxis) throw new Error('此模型的坐标轴姿态暂不支持文件预览')
    }
    const attrs = (element: Element | undefined): Record<string, string> =>
      element ? Object.fromEntries(Array.from(element.attributes, (a) => [a.name, a.value])) : {}
    const decorate = (object: THREE.Object3D, color: string | undefined, texturePath?: string) => {
      if (!color && !texturePath) return
      const rgba = numbers(color, [0.68, 0.73, 0.8, 1])
      const mat = new THREE.MeshStandardMaterial({
        color: new THREE.Color(rgba[0], rgba[1], rgba[2]),
        roughness: 0.65,
        opacity: rgba[3] ?? 1,
        transparent: (rgba[3] ?? 1) < 1,
      })
      if (texturePath) {
        mat.map = new THREE.TextureLoader(manager).load(new URL(texturePath, base).href)
        mat.map.colorSpace = THREE.SRGBColorSpace
      }
      const replaced = new Set<THREE.Material>()
      object.traverse((node) => {
        if (node instanceof THREE.Mesh) {
          for (const old of Array.isArray(node.material) ? node.material : [node.material]) replaced.add(old)
          node.material = mat
        }
      })
      replaced.forEach((old) => {
        for (const value of Object.values(old)) if (value instanceof THREE.Texture) value.dispose()
        old.dispose()
      })
    }
    const primitive = (type: string, size: number[]) => {
      if (size.some((v) => !Number.isFinite(v) || v < 0)) throw new Error('几何尺寸无效')
      if (type === 'box') return new THREE.BoxGeometry(...(xyz(size).map((v) => v * 2) as [number, number, number]))
      if (type === 'sphere') return new THREE.SphereGeometry(size[0], 24, 16)
      if (type === 'cylinder') return new THREE.CylinderGeometry(size[0], size[0], size[1] * 2, 24).rotateX(Math.PI / 2)
      if (type === 'capsule') return new THREE.CapsuleGeometry(size[0], size[1] * 2, 8, 20).rotateX(Math.PI / 2)
      if (type === 'ellipsoid') return new THREE.SphereGeometry(1, 24, 16).scale(...xyz(size))
      if (type === 'plane') return new THREE.PlaneGeometry((size[0] || 1) * 2, (size[1] || 1) * 2)
      throw new Error('尚未支持此视觉几何：' + type)
    }
    const mujoco = async (path: string) => {
      const document = xml(path)
      if (document.querySelector('include')) throw new Error('此 MJCF 使用 include；请在任务原生预览中查看完整场景')
      if (document.querySelector('flex,flexcomp,skin,hfield')) throw new Error('此 MJCF 含尚未支持的柔体或高度场')
      const compiler = attrs(child(document, 'compiler'))
      if (compiler.coordinate === 'global' || (compiler.eulerseq && compiler.eulerseq !== 'xyz'))
        throw new Error('此 MJCF 坐标约定暂不支持静态预览')
      const angle = compiler.angle === 'radian' ? 1 : Math.PI / 180
      const meshes = new Map<string, Element>(),
        materials = new Map<string, Element>(),
        textures = new Map<string, Element>()
      for (const element of Array.from(child(document, 'asset')?.children || [])) {
        const name = element.getAttribute('name') || ''
        if (element.tagName === 'mesh') meshes.set(name, element)
        if (element.tagName === 'material') materials.set(name, element)
        if (element.tagName === 'texture') textures.set(name, element)
      }
      const defaults = new Map<string, Record<string, string>>()
      const readDefaults = (element: Element, inherited: Record<string, string>) => {
        const value = { ...inherited, ...attrs(child(element, 'geom')) }
        defaults.set(element.getAttribute('class') || '', value)
        for (const nested of Array.from(element.children).filter((v) => v.tagName === 'default'))
          readDefaults(nested, value)
      }
      for (const d of Array.from(document.children).filter((v) => v.tagName === 'default')) readDefaults(d, {})
      const group = new THREE.Group()
      owned.add(group)
      // robosuite / LIBERO use group 0 for contact hulls and group 1 for visuals.
      const separateVisuals = !!document.querySelector('geom[group="1"][contype="0"]')
      const body = async (bodyElement: Element, parent: THREE.Object3D, inherited = '') => {
        const own = new THREE.Group(),
          settings = attrs(bodyElement)
        transform(own, settings, angle)
        own.name = settings.name || bodyElement.tagName
        parent.add(own)
        const className = settings.childclass || inherited
        for (const element of Array.from(bodyElement.children)) {
          if (element.tagName === 'body') await body(element, own, className)
          if (element.tagName !== 'geom') continue
          const ownAttrs = attrs(element),
            g = { ...defaults.get(''), ...defaults.get(ownAttrs.class || className), ...ownAttrs }
          if (g.group === '0' && (separateVisuals || g.class === 'collision' || g.name?.includes('collision'))) continue
          if (g.class === 'collision' || g.rgba?.trim().endsWith(' 0')) continue
          const holder = new THREE.Group()
          transform(holder, g, angle)
          let geometry: THREE.Object3D
          if (g.mesh) {
            const mesh = meshes.get(g.mesh)
            if (!mesh) throw new Error('MJCF mesh 未声明：' + g.mesh)
            const m = attrs(mesh)
            const refpos = xyz(numbers(m.refpos, [0, 0, 0]))
            const refquat = numbers(m.refquat, [1, 0, 0, 0])
            if (
              refpos.some((v) => v !== 0) ||
              refquat.length !== 4 ||
              Math.abs(refquat[0]) !== 1 ||
              refquat.slice(1).some((v) => v !== 0)
            )
              throw new Error('此 mesh 使用尚未支持的参考姿态')
            geometry = await parseMesh(relative(path, [compiler.meshdir, m.file].filter(Boolean).join('/')))
            geometry.scale.fromArray(xyz(numbers(m.scale, [1, 1, 1])))
          } else {
            const size = numbers(g.size, [0.01, 0.01, 0.01])
            if (g.fromto) {
              const points = numbers(g.fromto, [])
              if (points.length !== 6) throw new Error('fromto 需要六个分量')
              const start = new THREE.Vector3(...xyz(points.slice(0, 3))),
                end = new THREE.Vector3(...xyz(points.slice(3)))
              const direction = end.clone().sub(start)
              size[1] = direction.length() / 2
              holder.position.copy(start.add(end).multiplyScalar(0.5))
              holder.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), direction.normalize())
            }
            geometry = new THREE.Mesh(primitive(g.type || 'sphere', size), material())
          }
          const mat = attrs(materials.get(g.material)),
            texture = attrs(textures.get(mat.texture))
          decorate(
            geometry,
            g.rgba || mat.rgba,
            texture.file
              ? (bundle.texture_aliases?.[texture.file] ??
                  relative(path, [compiler.texturedir, texture.file].filter(Boolean).join('/')))
              : undefined,
          )
          holder.name = g.name || g.mesh || g.type || 'geom'
          holder.add(geometry)
          own.add(holder)
        }
      }
      const world = child(document, 'worldbody')
      if (!world) throw new Error('MJCF 没有 worldbody')
      await body(world, group)
      return group
    }
    const urdf = async (path: string) => {
      const document = xml(path),
        links = new Map<string, THREE.Group>(),
        parentLinks = new Set<string>()
      for (const element of Array.from(document.children).filter((e) => e.tagName === 'link')) {
        const group = new THREE.Group()
        owned.add(group)
        group.name = element.getAttribute('name') || ''
        links.set(group.name, group)
        for (const visual of Array.from(element.children).filter((e) => e.tagName === 'visual')) {
          const geometry = child(visual, 'geometry')?.firstElementChild
          if (!geometry) continue
          const holder = new THREE.Group()
          transform(holder, attrs(child(visual, 'origin')))
          const a = attrs(geometry)
          let object: THREE.Object3D
          if (geometry.tagName === 'mesh') {
            object = await parseMesh(relative(path, a.filename))
            object.scale.fromArray(xyz(numbers(a.scale, [1, 1, 1])))
          } else {
            const size =
              geometry.tagName === 'box'
                ? numbers(a.size, []).map((v) => v / 2)
                : [Number(a.radius), Number(a.length || 0) / 2]
            object = new THREE.Mesh(primitive(geometry.tagName, size), material())
          }
          const localMaterial = child(visual, 'material')
          const declared = localMaterial?.children.length
            ? localMaterial
            : Array.from(document.children).find(
                (e) => e.tagName === 'material' && e.getAttribute('name') === localMaterial?.getAttribute('name'),
              )
          const color = declared ? child(declared, 'color')?.getAttribute('rgba') : undefined
          const texture = declared ? child(declared, 'texture')?.getAttribute('filename') : undefined
          decorate(object, color || undefined, texture ? relative(path, texture) : undefined)
          holder.add(object)
          group.add(holder)
        }
      }
      for (const joint of Array.from(document.children).filter((e) => e.tagName === 'joint')) {
        const parentName = child(joint, 'parent')?.getAttribute('link') || '',
          childName = child(joint, 'child')?.getAttribute('link') || ''
        const parent = links.get(parentName),
          next = links.get(childName)
        if (!parent || !next || parentLinks.has(childName)) throw new Error('URDF 关节树无效')
        let ancestor: THREE.Object3D | null = parent
        while (ancestor) {
          if (ancestor === next) throw new Error('URDF 关节包含循环')
          ancestor = ancestor.parent
        }
        transform(next, attrs(child(joint, 'origin')))
        parent.add(next)
        parentLinks.add(childName)
      }
      const result = new THREE.Group()
      for (const [name, link] of links) if (!parentLinks.has(name)) result.add(link)
      return result
    }
    const object =
      bundle.format === 'xml'
        ? await mujoco(bundle.entrypoint)
        : bundle.format === 'urdf'
          ? await urdf(bundle.entrypoint)
          : await parseMesh(bundle.entrypoint)
    if (pendingTextures)
      await new Promise<void>((resolve, reject) => {
        const cancel = () => {
          clearTimeout(timer)
          reject(signal.reason)
        }
        const timer = setTimeout(() => {
          signal.removeEventListener('abort', cancel)
          reject(new Error('模型纹理解码超时'))
        }, 15000)
        finishTextures = () => {
          clearTimeout(timer)
          signal.removeEventListener('abort', cancel)
          resolve()
        }
        signal.addEventListener('abort', cancel, { once: true })
        if (signal.aborted) cancel()
      })
    if (textureErrors.length) throw new Error(textureErrors[0])
    let vertices = 0,
      meshes = 0
    object.traverse((node) => {
      if (node instanceof THREE.Mesh) {
        meshes++
        const positions = node.geometry.getAttribute('position')
        vertices += positions?.count || 0
        if (vertices > 2000000 || meshes > 8192) throw new Error('实际模型超过浏览器几何预算')
        if (positions)
          for (let i = 0; i < positions.array.length; i++)
            if (!Number.isFinite(positions.array[i])) throw new Error('模型顶点无效')
      }
    })
    if (!meshes) throw new Error('此文件没有可显示的实际网格')
    signal.throwIfAborted()
    return { object, vertices, meshes, up: ['xml', 'urdf', 'obj', 'stl', 'msh'].includes(bundle.format) ? 'z' : 'y' }
  } catch (error) {
    owned.forEach(disposeObject)
    urls.forEach((url) => URL.revokeObjectURL(url))
    throw error
  }
}
