import { useEffect, useMemo, useRef, useState } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { clone as cloneModel } from 'three/addons/utils/SkeletonUtils.js'
import { TransformControls } from 'three/addons/controls/TransformControls.js'
import {
  ArrowLeft,
  Box,
  Camera as CameraIcon,
  ChevronRight,
  Copy,
  Expand,
  Focus,
  Undo2,
  FlaskConical,
  Lightbulb,
  LoaderCircle,
  Move,
  Plus,
  RotateCw,
  Save,
  Settings2,
  Trash2,
  X,
} from 'lucide-react'
import { api } from '../../shared/api'
import { disposeObject, nativeObjects } from './AssetPreview'
import type { Geometry } from './AssetPreview'
import { SceneCheckResults, requestIssue } from './SceneCheckResults'
import type { SceneIssue, SceneReport as Report } from './SceneCheckResults'
import type { Reference, Resource } from './ResourceCenter'
import './SceneEditor.css'
import { ResourceReferenceLink } from './ResourceRelations'
import BenchmarkAssetPicker from './BenchmarkAssetPicker'
import SceneAssetPicker from './SceneAssetPicker'
import { sameReference } from '../generation/generation-navigation'
import { workspaceHref } from '../../shared/workspace-navigation'
import { useDraftModels, draftModelKey } from './scene-draft-models'
import { jointValues, withJointValues, nodeRig, poseArticulation } from './scene-articulation'
import type { Rig, Joint, JointFrame, JointValues } from './scene-articulation'
import type { DraftModel } from './scene-draft-models'

type EditMode = 'translate' | 'rotate' | 'joint'
type Pose = { position: number[]; quaternion: number[] }
type Node = Pose & {
  node_id: string
  asset: Reference
  adaptation: Reference | null
  roles: string[]
  parameters: Record<string, unknown>
}
type Camera = { name: string; position: number[]; target: number[]; fov_deg: number }
type Light = { name: string; position: number[]; color: number[]; intensity: number }
type Draft = {
  objects: Node[]
  cameras: Camera[]
  lights: Light[]
  physics: Record<string, unknown>
  randomization: { node_id: string; parameter: string; minimum: number; maximum: number }[]
  constraints: { kind: string; nodes: string[]; value: number }[]
}
type Preview = { geometry: Geometry; nodes: Node[]; reportId: string }
type Props = {
  onOpenReference?: (reference: Reference) => void
  onDirtyChange?: (dirty: boolean) => void
  resource: Resource | null
  initialAsset?: Reference
  onBack: () => void
  onDetails?: () => void
  onTask?: () => void
  rejection?: SceneIssue
  onCheckIssue: (resource: Resource, issue?: SceneIssue) => void
  expectedVersionId: string
  busy: boolean
  onBusy: (value: boolean) => void
  onSaved: (resource: Resource) => void
  showNotice: (message: string, error?: boolean) => void
}
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const signature = (value: unknown) => JSON.stringify(value)
const refOf = (resource: Resource): Reference => ({
  kind: resource.kind,
  resource_id: resource.resource_id,
  version_id: resource.version_id,
  content_sha256: resource.content_sha256,
})
const message = (error: unknown) =>
  error instanceof Error ? error.message : typeof error === 'string' ? error : pretty(error)
const sameRef = (a: Reference | null | undefined, b: Reference | null | undefined) =>
  a && b ? sameReference(a, b) : !a && !b
const endpoint = (resource: Resource) =>
  `/scene-compositions/${encodeURIComponent(resource.resource_id)}/versions/${encodeURIComponent(resource.version_id)}`
const clone = <T,>(value: T): T => structuredClone(value)
const vector3 = (value: unknown): value is number[] =>
  Array.isArray(value) &&
  value.length === 3 &&
  value.every((number) => typeof number === 'number' && Number.isFinite(number))
const MAX_COORDINATE = 1_000_000
function validateCoordinates(nodes: Node[], cameras: Camera[], lights: Light[]) {
  const bounded = (value: unknown) => vector3(value) && value.every((number) => Math.abs(number) <= MAX_COORDINATE)
  if (
    nodes.some((node) => !bounded(node?.position)) ||
    cameras.some((camera) => !bounded(camera?.position) || !bounded(camera?.target)) ||
    lights.some((light) => !bounded(light?.position))
  )
    throw new Error('节点、相机、灯光的位置与目标必须是有限数值，绝对坐标不得超过 1,000,000 m')
}
const poseMatrix = (pose: Pose) =>
  new THREE.Matrix4().compose(
    new THREE.Vector3(...pose.position),
    new THREE.Quaternion(pose.quaternion[1], pose.quaternion[2], pose.quaternion[3], pose.quaternion[0]),
    new THREE.Vector3(1, 1, 1),
  )
const stage = (value: string) =>
  ({ passed: '通过', completed: '完成', failed: '失败', not_checked: '未检查' })[value] || value

async function catalog(kind: string, signal: AbortSignal) {
  const items: Resource[] = []
  for (let page = 1; ; page++) {
    const result = await api<{ items: Resource[]; total_pages: number }>(
      `/resources?kind=${kind}&page_size=100&page=${page}`,
      { signal },
    )
    items.push(...result.items)
    if (page >= result.total_pages) return items
  }
}

function NumberField({
  label,
  displayLabel,
  value,
  onChange,
  disabled,
  min,
  max,
  step = 'any',
}: {
  label: string
  displayLabel?: string
  value: number
  onChange: (value: number) => void
  disabled?: boolean
  min?: number
  max?: number
  step?: string
}) {
  const formatted = String(Number(value.toFixed(8)))
  const [raw, setRaw] = useState<string | null>(null)
  return (
    <label>
      {displayLabel || label}
      <input
        aria-label={label}
        type="number"
        step={step}
        min={min}
        max={max}
        value={raw ?? formatted}
        onFocus={() => setRaw(formatted)}
        disabled={disabled}
        onChange={(event) => {
          setRaw(event.target.value)
          const next = Number(event.target.value)
          if (
            event.target.value.trim() &&
            Number.isFinite(next) &&
            (min === undefined || next >= min) &&
            (max === undefined || next <= max)
          )
            onChange(next)
        }}
        onBlur={() => setRaw(null)}
      />
    </label>
  )
}
function VectorFields({
  label,
  value,
  onChange,
  disabled,
  min = -MAX_COORDINATE,
  max = MAX_COORDINATE,
}: {
  label: string
  value: number[]
  onChange: (value: number[]) => void
  disabled?: boolean
  min?: number
  max?: number
}) {
  return (
    <div className="scene-vector" role="group" aria-label={label}>
      <span className="scene-vector-title">{label}</span>
      {['X', 'Y', 'Z'].map((axis, index) => (
        <NumberField
          key={axis}
          displayLabel={axis}
          label={`${label} ${axis}`}
          value={value[index]}
          min={min}
          max={max}
          disabled={disabled}
          onChange={(next) => onChange(value.map((old, i) => (i === index ? next : old)))}
        />
      ))}
    </div>
  )
}
function RolesField({ value, onChange }: { value: string[]; onChange: (roles: string[]) => void }) {
  const [raw, setRaw] = useState(value.join(', '))
  const committed = value.join(', ')
  useEffect(() => setRaw(committed), [committed])
  return (
    <label>
      角色（逗号分隔）
      <input
        aria-label="节点角色"
        value={raw}
        onChange={(event) => setRaw(event.target.value)}
        onBlur={() =>
          onChange([
            ...new Set(
              raw
                .split(/[,，]/)
                .map((role) => role.trim())
                .filter(Boolean),
            ),
          ])
        }
      />
      <small>离开输入框后应用；角色保留为配置，不自动产生任务语义。</small>
    </label>
  )
}
function OptionalNumber({
  label,
  value,
  onChange,
  disabled,
  min,
  max,
}: {
  label: string
  value: unknown
  onChange: (value: number | undefined) => void
  disabled: boolean
  min?: number
  max?: number
}) {
  const enabled = typeof value === 'number'
  return (
    <div className="scene-optional">
      <label className="scene-check">
        <input
          type="checkbox"
          aria-label={`设置${label}`}
          checked={enabled}
          disabled={disabled}
          onChange={(event) => onChange(event.target.checked ? Math.max(min ?? 0, 0.1) : undefined)}
        />
        设置{label}
      </label>
      {enabled && (
        <NumberField label={label} value={value} onChange={onChange} disabled={disabled} min={min} max={max} />
      )}
    </div>
  )
}

function SceneViewport({
  nodes,
  cameras,
  lights,
  randomized,
  selectedId,
  focusRequest,
  onSelect,
  onPose,
  onBeginPose,
  joint,
  onJoint,
  onPickJoint,
  rigs,
  models,
  preview,
  mode,
  disabled,
}: {
  nodes: Node[]
  cameras: Camera[]
  lights: Light[]
  randomized: string[]
  selectedId: string
  focusRequest: number
  onSelect: (id: string) => void
  onPose: (id: string, pose: Pose) => void
  onBeginPose: () => void
  joint?: Joint
  onJoint: (id: string, joint: Joint, value: number) => void
  onPickJoint: (id: string, name: string) => void
  rigs: ReadonlyMap<string, Rig>
  models: ReadonlyMap<string, DraftModel>
  preview: Preview | null
  mode: EditMode
  disabled: boolean
}) {
  const host = useRef<HTMLDivElement>(null)
  const latest = useRef({
    nodes,
    cameras,
    lights,
    randomized,
    selectedId,
    onSelect,
    onPose,
    onBeginPose,
    joint,
    onJoint,
    onPickJoint,
    rigs,
    models,
    mode,
    disabled,
  })
  latest.current = {
    nodes,
    cameras,
    lights,
    randomized,
    selectedId,
    onSelect,
    onPose,
    onBeginPose,
    joint,
    onJoint,
    onPickJoint,
    rigs,
    models,
    mode,
    disabled,
  }
  const handle = useRef<{ update: () => void; fit: (selectedOnly?: boolean) => void } | null>(null)
  const [error, setError] = useState('')
  const [collision, setCollision] = useState(false)
  const collisionRef = useRef(collision)
  collisionRef.current = collision
  useEffect(() => {
    handle.current?.update()
  }, [nodes, cameras, lights, randomized, selectedId, mode, disabled, collision, models, joint, rigs])
  useEffect(() => {
    const element = host.current
    if (!element) return
    let renderer: THREE.WebGLRenderer | undefined,
      orbit: OrbitControls | undefined,
      gizmo: TransformControls | undefined,
      observer: ResizeObserver | undefined
    const scene = new THREE.Scene(),
      roots = new THREE.Group(),
      markers = new THREE.Group(),
      groups = new Map<string, THREE.Group>(),
      compiled = new Map<string, THREE.Group>(),
      jointHandle = new THREE.Group()
    let drag:
      | {
          id: string
          joint: Joint
          value: number
          position: THREE.Vector3
          rotation: THREE.Quaternion
          axis: THREE.Vector3
          previousAngle: number
          angle: number
        }
      | undefined
    scene.add(jointHandle)
    const originals = new Map(preview?.nodes.map((node) => [node.node_id, node]) || [])
    let frame = 0,
      active = true,
      applying = false,
      cleaned = false
    // Instances share immutable buffers and materials with their fixed-version model.
    const removeGroup = (id: string, group: THREE.Group) => {
      if (gizmo?.object === group) gizmo.detach()
      roots.remove(group)
      if (group.userData.draftInstance) {
        group.traverse((object) => {
          if ((object as THREE.SkinnedMesh).isSkinnedMesh) (object as THREE.SkinnedMesh).skeleton.dispose()
        })
      } else if (group !== compiled.get(id)) disposeObject(group)
      groups.delete(id)
    }
    const cleanup = () => {
      if (cleaned) return
      cleaned = true
      active = false
      cancelAnimationFrame(frame)
      handle.current = null
      observer?.disconnect()
      orbit?.dispose()
      gizmo?.detach()
      for (const [id, group] of groups) removeGroup(id, group)
      gizmo?.dispose()
      disposeObject([scene, ...compiled.values()])
      renderer?.dispose()
      renderer?.forceContextLoss()
      renderer?.domElement.remove()
    }
    setError('')
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true })
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
      renderer.setClearColor(0xf0f0f3) // Radix slate-3
      renderer.outputColorSpace = THREE.SRGBColorSpace
      renderer.domElement.setAttribute('aria-label', '场景组合三维画布')
      renderer.domElement.setAttribute('role', 'img')
      renderer.domElement.tabIndex = 0
      element.appendChild(renderer.domElement)
      const camera = new THREE.PerspectiveCamera(45, 1, 0.001, 10000)
      camera.up.set(0, 0, 1)
      camera.position.set(2, -2, 1.6)
      orbit = new OrbitControls(camera, renderer.domElement)
      orbit.enableDamping = true
      gizmo = new TransformControls(camera, renderer.domElement)
      gizmo.setSize(0.8)
      gizmo.setSpace('world')
      scene.add(roots, markers, gizmo.getHelper(), new THREE.HemisphereLight(0xffffff, 0x80838d, 2.4)) // Radix slate-10 ground
      const key = new THREE.DirectionalLight(0xffffff, 3)
      key.position.set(3, -3, 5)
      scene.add(key)
      // Radix slate-8 centre line, slate-6 grid.
      const grid = new THREE.GridHelper(4, 40, 0xb9bbc6, 0xd9d9e0)
      grid.rotateX(Math.PI / 2)
      grid.position.z = -0.002
      scene.add(grid)
      if (preview) {
        const loaded = nativeObjects(preview.geometry)
        try {
          for (const [index, child] of [...loaded.children].entries()) {
            const id = preview.geometry.geoms[index].node_id
            if (!id || !originals.has(id)) throw new Error('编译几何缺少可识别 node_id，无法安全映射编辑节点')
            let group = compiled.get(id)
            if (!group) {
              group = new THREE.Group()
              compiled.set(id, group)
            }
            const pose = preview.geometry.node_poses?.[id] || originals.get(id)!
            validateCoordinates([{ ...originals.get(id)!, ...pose }], [], [])
            child.matrix.premultiply(poseMatrix(pose).invert())
            child.userData.nodeId = id
            group.add(child)
          }
        } finally {
          disposeObject(loaded)
        }
      }
      gizmo.addEventListener('dragging-changed', (event) => {
        if (event.value) latest.current.onBeginPose()
        if (orbit) orbit.enabled = !event.value
      })
      gizmo.addEventListener('mouseDown', () => {
        const current = latest.current,
          selected = current.nodes.find((n) => n.node_id === current.selectedId)
        if (gizmo?.object !== jointHandle || !selected || !current.joint) return
        const j = current.joint
        drag = {
          id: selected.node_id,
          joint: j,
          value: jointValues(selected.parameters)[j.name] ?? j.reference,
          position: jointHandle.position.clone(),
          rotation: jointHandle.quaternion.clone(),
          axis: new THREE.Vector3(0, 0, 1).applyQuaternion(jointHandle.quaternion),
          previousAngle: 0,
          angle: 0,
        }
      })
      gizmo.addEventListener('mouseUp', () => {
        drag = undefined
        handle.current?.update()
      })
      gizmo.addEventListener('objectChange', () => {
        if (applying || !gizmo?.object || latest.current.disabled) return
        if (gizmo.object === jointHandle) {
          if (!drag) return
          let value = drag.value
          if (drag.joint.kind === 'slide') value += jointHandle.position.clone().sub(drag.position).dot(drag.axis)
          else {
            const q = drag.rotation.clone().invert().multiply(jointHandle.quaternion)
            const angle = 2 * Math.atan2(q.z, q.w),
              delta = angle - drag.previousAngle
            drag.angle += Math.atan2(Math.sin(delta), Math.cos(delta))
            drag.previousAngle = angle
            value += drag.angle
          }
          latest.current.onJoint(drag.id, drag.joint, value)
          return
        }
        const object = gizmo.object,
          id = object.userData.nodeId as string
        if (!id || latest.current.randomized.includes(id)) return
        const q = object.quaternion.clone().normalize()
        latest.current.onPose(id, { position: object.position.toArray(), quaternion: [q.w, q.x, q.y, q.z] })
      })
      const selectBox = new THREE.BoxHelper(roots, 0x3e63dd) // Radix indigo-9
      selectBox.visible = false
      scene.add(selectBox)
      const update = () => {
        if (!active || !gizmo) return
        applying = true
        try {
          const current = latest.current
          validateCoordinates(current.nodes, current.cameras, current.lights)
          roots.visible = true
          markers.visible = true
          setError('')
          for (const [id, group] of groups)
            if (!current.nodes.some((node) => node.node_id === id)) removeGroup(id, group)
          let selectedFrame: JointFrame | undefined
          for (const node of current.nodes) {
            const original = originals.get(node.node_id)
            const matches =
              original && sameRef(original.asset, node.asset) && sameRef(original.adaptation, node.adaptation)
            const assetModel = current.models.get(draftModelKey(node))?.model
            const legacyRig = !preview?.geometry.articulation && Boolean(assetModel?.articulation?.joints.length)
            const native = matches && !legacyRig ? compiled.get(node.node_id) : undefined
            const template = native ? undefined : current.models.get(draftModelKey(node))?.model?.root
            const source = native?.uuid || template?.uuid || ''
            let group = groups.get(node.node_id)
            if (group && group.userData.source !== source) {
              removeGroup(node.node_id, group)
              group = undefined
            }
            if (!group) {
              group = native || new THREE.Group()
              group.userData = { nodeId: node.node_id, source, draftInstance: Boolean(template) }
              if (template) group.add(cloneModel(template))
              else if (!native) {
                const axes = new THREE.AxesHelper(0.13)
                const marker = new THREE.Mesh(
                  new THREE.OctahedronGeometry(0.035),
                  new THREE.MeshBasicMaterial({ color: 0xf76b15, wireframe: true }), // Radix orange-9
                )
                group.add(axes, marker)
              }
              group.traverse((object) => {
                object.userData.nodeId = node.node_id
              })
              groups.set(node.node_id, group)
              roots.add(group)
            }
            const actual = preview?.geometry.node_poses?.[node.node_id]
            // Native vertices already contain placement and internal asset transforms. First
            // remove only the compiled placement, then apply the draft delta to its sampled pose.
            const target =
              native && original && actual
                ? poseMatrix(node).multiply(poseMatrix(original).invert()).multiply(poseMatrix(actual))
                : poseMatrix(node)
            target.decompose(group.position, group.quaternion, group.scale)
            validateCoordinates([{ ...node, position: group.position.toArray() }], [], [])
            const rig = current.rigs.get(node.node_id)
            if (rig?.joints.length) {
              const frames = poseArticulation(group, rig, jointValues(node.parameters))
              if (current.selectedId === node.node_id && current.joint) selectedFrame = frames.get(current.joint.name)
            }
            let hasVisual = false
            group.traverse((object) => {
              if (object.userData.nativeGeom && !object.userData.collision) hasVisual = true
            })
            group.traverse((object) => {
              if (object.userData.nativeGeom)
                object.visible = collisionRef.current || !hasVisual || !object.userData.collision
            })
          }
          disposeObject(markers)
          markers.clear()
          for (const value of current.cameras) {
            const view = new THREE.PerspectiveCamera(value.fov_deg, 4 / 3, 0.02, 0.2)
            view.up.set(0, 0, 1)
            view.position.fromArray(value.position)
            view.lookAt(new THREE.Vector3(...value.target))
            view.updateMatrixWorld()
            markers.add(new THREE.CameraHelper(view))
          }
          for (const value of current.lights) {
            const light = new THREE.PointLight(new THREE.Color(...value.color), 0)
            light.position.fromArray(value.position)
            markers.add(new THREE.PointLightHelper(light, 0.04))
          }
          const selected = groups.get(current.selectedId)
          const editingJoint = current.mode === 'joint'
          gizmo.showX = gizmo.showY = !editingJoint
          gizmo.showZ = true
          gizmo.setSpace(editingJoint ? 'local' : 'world')
          gizmo.setMode(
            editingJoint
              ? current.joint?.kind === 'slide'
                ? 'translate'
                : 'rotate'
              : current.mode === 'rotate'
                ? 'rotate'
                : 'translate',
          )
          if (selected && editingJoint && selectedFrame && !current.disabled) {
            if (!drag) {
              selected.updateWorldMatrix(true, false)
              jointHandle.position.copy(selectedFrame.anchor).applyMatrix4(selected.matrixWorld)
              jointHandle.quaternion.setFromUnitVectors(
                new THREE.Vector3(0, 0, 1),
                selectedFrame.axis.clone().transformDirection(selected.matrixWorld),
              )
              jointHandle.updateMatrixWorld()
            }
            gizmo.attach(jointHandle)
          } else if (selected && !editingJoint && !current.disabled && !current.randomized.includes(current.selectedId))
            gizmo.attach(selected)
          else gizmo.detach()
          if (selected) {
            selected.updateWorldMatrix(true, true)
            selectBox.setFromObject(selected)
            selectBox.visible = true
          } else selectBox.visible = false
        } catch (cause) {
          roots.visible = false
          markers.visible = false
          selectBox.visible = false
          gizmo.detach()
          setError(message(cause))
        } finally {
          applying = false
        }
      }
      const fit = (selectedOnly = false) => {
        const target = selectedOnly ? groups.get(latest.current.selectedId) : roots
        if (!target) return
        target.updateWorldMatrix(true, true)
        const bounds = new THREE.Box3()
        target.traverseVisible((object) => {
          if ((object as THREE.Mesh).isMesh && (selectedOnly || !object.userData.plane))
            bounds.union(new THREE.Box3().setFromObject(object))
        })
        if (bounds.isEmpty()) bounds.set(new THREE.Vector3(-0.5, -0.5, 0), new THREE.Vector3(0.5, 0.5, 1))
        const radius = Math.max(bounds.getSize(new THREE.Vector3()).length() / 2, selectedOnly ? 0.015 : 0.25),
          center = bounds.getCenter(new THREE.Vector3())
        if (![radius, ...center.toArray()].every(Number.isFinite) || radius > 100000 || center.length() > 1000000)
          throw new Error('场景范围超出交互预览上限')
        const direction = camera.position.clone().sub(orbit!.target).normalize()
        orbit!.target.copy(center)
        camera.position.copy(center).addScaledVector(direction, (radius * 3.1) / Math.min(camera.aspect, 1))
        camera.near = Math.max(radius / 1000, 0.00001)
        camera.far = Math.max(radius * 1000, 100)
        camera.updateProjectionMatrix()
        orbit!.update()
      }
      handle.current = {
        update,
        fit: (selectedOnly) => {
          try {
            fit(selectedOnly)
          } catch (cause) {
            setError(message(cause))
          }
        },
      }
      update()
      fit()
      observer = new ResizeObserver(() => {
        const width = element.clientWidth,
          height = element.clientHeight
        if (width && height) {
          renderer!.setSize(width, height)
          camera.aspect = width / height
          camera.updateProjectionMatrix()
        }
      })
      observer.observe(element)
      let start = [0, 0],
        wasGizmo = false
      renderer.domElement.addEventListener('pointerdown', (event) => {
        start = [event.clientX, event.clientY]
        wasGizmo = Boolean(gizmo?.axis)
      })
      renderer.domElement.addEventListener('pointerup', (event) => {
        if (
          wasGizmo ||
          gizmo?.dragging ||
          latest.current.disabled ||
          Math.hypot(event.clientX - start[0], event.clientY - start[1]) > 4
        )
          return
        const rect = renderer!.domElement.getBoundingClientRect(),
          ray = new THREE.Raycaster()
        ray.setFromCamera(
          new THREE.Vector2(
            ((event.clientX - rect.left) / rect.width) * 2 - 1,
            (-(event.clientY - rect.top) / rect.height) * 2 + 1,
          ),
          camera,
        )
        const hit = ray.intersectObject(roots, true).find((item) => item.object.visible && item.object.userData.nodeId)
        if (hit) {
          const id = hit.object.userData.nodeId as string
          latest.current.onSelect(id)
          const rig = latest.current.rigs.get(id)
          if (latest.current.mode === 'joint' && rig) {
            let body = hit.object.userData.bodyId
            while (Number.isInteger(body) && body > 0) {
              const j = [...rig.joints].reverse().find((joint) => joint.body === body)
              if (j) {
                latest.current.onPickJoint(id, j.coupling?.driver || j.name)
                break
              }
              body = rig.parents[body]
            }
          }
        }
      })
      const animate = () => {
        if (!active) return
        orbit!.update()
        if (selectBox.visible && groups.get(latest.current.selectedId)) selectBox.update()
        renderer!.render(scene, camera)
        frame = requestAnimationFrame(animate)
      }
      animate()
    } catch (cause) {
      setError(message(cause))
      cleanup()
    }
    return cleanup
  }, [preview])
  useEffect(() => {
    if (!focusRequest) return
    handle.current?.fit(true)
    host.current?.scrollIntoView({ block: 'nearest' })
    host.current?.querySelector('canvas')?.focus({ preventScroll: true })
  }, [focusRequest])
  return (
    <div className="scene-viewport">
      <div className="scene-view-tools">
        <button
          type="button"
          className="button secondary"
          aria-label="适配场景视野"
          onClick={() => handle.current?.fit()}
        >
          <Expand size={14} />
          适配视野
        </button>
        <button
          type="button"
          className="button secondary"
          aria-label="聚焦选中对象"
          disabled={!selectedId}
          onClick={() => handle.current?.fit(true)}
        >
          <Focus size={14} />
          聚焦选中
        </button>
        <label className="scene-check">
          <input type="checkbox" checked={collision} onChange={(event) => setCollision(event.target.checked)} />
          显示碰撞几何
        </label>
      </div>
      <div className="scene-canvas-wrap">
        <div className="scene-canvas" ref={host} />
        {error && (
          <p className="scene-canvas-error registry-error" role="alert">
            {error}
          </p>
        )}
      </div>
      <p className="registry-section-note">
        米制 · Z 向上。拖动空白旋转视图，右键平移，滚轮缩放。橙色标记表示节点原点。
      </p>
    </div>
  )
}

function validateDraft(value: unknown): Draft {
  const draft = value as Draft
  if (
    !draft ||
    !Array.isArray(draft.objects) ||
    !draft.objects.length ||
    !Array.isArray(draft.cameras) ||
    !Array.isArray(draft.lights) ||
    !Array.isArray(draft.randomization) ||
    !Array.isArray(draft.constraints) ||
    !draft.physics ||
    typeof draft.physics !== 'object' ||
    Array.isArray(draft.physics)
  )
    throw new Error('场景必须包含非空 objects 数组及 cameras、lights、physics、randomization、constraints')
  validateCoordinates(draft.objects, draft.cameras, draft.lights)
  const finiteVector = (value: unknown, length: number) =>
    Array.isArray(value) &&
    value.length === length &&
    value.every((item) => typeof item === 'number' && Number.isFinite(item))
  const ids = new Set<string>()
  for (const node of draft.objects) {
    if (
      !node ||
      !/^[A-Za-z][A-Za-z0-9_.-]{0,127}$/.test(node.node_id) ||
      ids.has(node.node_id) ||
      !node.asset?.version_id ||
      !node.asset.content_sha256 ||
      !finiteVector(node.position, 3) ||
      !finiteVector(node.quaternion, 4) ||
      !Array.isArray(node.roles) ||
      !node.roles.every((role) => typeof role === 'string') ||
      !node.parameters ||
      typeof node.parameters !== 'object'
    )
      throw new Error('对象节点 ID、固定资产引用、姿态、角色或参数无效')
    if (Math.abs(node.quaternion.reduce((sum, value) => sum + value * value, 0) - 1) > 1e-6)
      throw new Error(`${node.node_id} 四元数必须为单位 wxyz 四元数`)
    ids.add(node.node_id)
  }
  for (const camera of draft.cameras)
    if (
      !camera ||
      typeof camera.name !== 'string' ||
      !finiteVector(camera.position, 3) ||
      !finiteVector(camera.target, 3) ||
      !Number.isFinite(camera.fov_deg) ||
      camera.fov_deg <= 0 ||
      camera.fov_deg >= 180
    )
      throw new Error('相机名称、位置、目标或视角无效')
  for (const light of draft.lights)
    if (
      !light ||
      typeof light.name !== 'string' ||
      !finiteVector(light.position, 3) ||
      !finiteVector(light.color, 3) ||
      light.color.some((number) => number < 0 || number > 1) ||
      !Number.isFinite(light.intensity) ||
      light.intensity < 0
    )
      throw new Error('灯光配置无效')
  if (
    draft.randomization.some((rule) => !rule || !ids.has(rule.node_id)) ||
    draft.constraints.some((rule) => !rule || !Array.isArray(rule.nodes) || rule.nodes.some((id) => !ids.has(id)))
  )
    throw new Error('随机化或约束引用了不存在的节点')
  return draft
}

const emptyScene: Draft = {
  objects: [],
  cameras: [],
  lights: [],
  randomization: [],
  constraints: [],
  physics: { engine: 'mujoco', gravity_m_s2: [0, 0, -9.81], timestep_seconds: 0.002 },
}
function sceneNode(id: string, asset: Reference): Node {
  return {
    node_id: id,
    asset,
    adaptation: null,
    position: [0, 0, 0],
    quaternion: [1, 0, 0, 0],
    roles: [],
    parameters: {},
  }
}
function nextNodeName(nodes: Node[]) {
  let index = 1
  while (nodes.some((node) => node.node_id === 'object_' + index)) index++
  return 'object_' + index
}
type Inspector = { kind: 'node' | 'physics' } | { kind: 'camera' | 'light'; index: number }

export default function SceneEditor({
  resource,
  initialAsset,
  onBack,
  onDetails,
  onTask,
  rejection,
  onCheckIssue,
  expectedVersionId,
  busy,
  onBusy,
  onSaved,
  showNotice,
  onDirtyChange,
  onOpenReference,
}: Props) {
  const base = resource ? (resource.data as Draft) : emptyScene
  const [draft, setDraft] = useState<Draft>(() => {
    const next = clone(base)
    if (initialAsset) next.objects.push(sceneNode(nextNodeName(next.objects), initialAsset))
    return next
  })
  const [name, setName] = useState(resource?.name || '')
  const [selectedId, setSelectedId] = useState((initialAsset ? draft.objects.at(-1) : draft.objects[0])?.node_id || '')
  const [inspector, setInspector] = useState<Inspector>({ kind: draft.objects.length ? 'node' : 'physics' })
  const [picker, setPicker] = useState<'project' | 'benchmark' | null>(null)
  const [focusRequest, setFocusRequest] = useState(0)
  const tree = useRef<HTMLDivElement>(null)
  const properties = useRef<HTMLElement>(null)
  useEffect(() => {
    if (!focusRequest) return
    const list = tree.current
    const row = list?.querySelector('[aria-pressed="true"]')
    if (list && row) {
      const bounds = list.getBoundingClientRect()
      const selected = row.getBoundingClientRect()
      if (selected.top < bounds.top) list.scrollTop += selected.top - bounds.top
      else if (selected.bottom > bounds.bottom) list.scrollTop += selected.bottom - bounds.bottom
    }
    if (properties.current) properties.current.scrollTop = 0
  }, [focusRequest])
  const selectNode = (id: string) => {
    setSelectedId(id)
    setInspector({ kind: 'node' })
  }
  const [assets, setAssets] = useState<Resource[]>([]),
    [adaptations, setAdaptations] = useState<Resource[]>([])
  const [loadingCatalog, setLoadingCatalog] = useState(true)
  const [mode, setMode] = useState<EditMode>('translate')
  const [jointChoice, setJointChoice] = useState({ id: '', name: '' })
  const [undo, setUndo] = useState<({ id: string; pose: Pose } | { id: string; joints: JointValues })[]>([])
  const recordedPose = useRef(false)
  const adaptationField = useRef<HTMLSelectElement>(null)
  const [error, setError] = useState(''),
    [notice, setNotice] = useState(''),
    [operation, setOperation] = useState('')
  const [reports, setReports] = useState<Report[]>([]),
    [reportId, setReportId] = useState(''),
    [preview, setPreview] = useState<Preview | null>(null)
  const [historyLoading, setHistoryLoading] = useState(true),
    [geometryLoading, setGeometryLoading] = useState(false),
    [seed, setSeed] = useState('42')
  const [capabilities, setCapabilities] = useState<unknown>(null),
    [capabilityError, setCapabilityError] = useState('')
  const [advanced, setAdvanced] = useState(pretty(draft)),
    [advancedDirty, setAdvancedDirty] = useState(false)
  const alive = useRef(true),
    pending = useRef(false)
  const dirty = signature(draft) !== signature(base) || advancedDirty || name !== (resource?.name || '')
  useEffect(() => {
    onDirtyChange?.(dirty)
    return () => onDirtyChange?.(false)
  }, [dirty, onDirtyChange])
  useEffect(() => {
    if (!dirty) return
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  const selected = draft.objects.find((node) => node.node_id === selectedId)
  const report = reports.find((item) => item.id === reportId)
  const pendingId = reports.find(
    (item) => item.id.startsWith('scene-inspection-') && ['queued', 'running'].includes(item.status),
  )?.id
  const randomized = draft.randomization.map((rule) => rule.node_id)
  const locked = busy || !!operation
  useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])
  useEffect(() => {
    if (!advancedDirty) setAdvanced(pretty(draft))
  }, [draft, advancedDirty])
  useEffect(() => {
    const abort = new AbortController()
    void Promise.all([catalog('asset', abort.signal), catalog('adaptation', abort.signal)])
      .then(async ([assetItems, adaptationItems]) => {
        if (abort.signal.aborted) return
        setAssets(assetItems)
        const versions: Resource[] = []
        for (let start = 0; start < adaptationItems.length; start += 4) {
          const groups = await Promise.all(
            adaptationItems.slice(start, start + 4).map((item) =>
              api<{ items: Resource[] }>(`/resources/${encodeURIComponent(item.resource_id)}/versions`, {
                signal: abort.signal,
              }),
            ),
          )
          for (const group of groups) versions.push(...group.items)
        }
        if (!abort.signal.aborted) setAdaptations(versions)
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setError(`资产库读取失败：${message(cause)}`)
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoadingCatalog(false)
      })
    void api<unknown>('/scene-compositions/capabilities', { signal: abort.signal })
      .then(setCapabilities)
      .catch((cause) => {
        if (!abort.signal.aborted) setCapabilityError(message(cause))
      })
    return () => abort.abort()
  }, [])
  useEffect(() => {
    if (!resource) {
      setHistoryLoading(false)
      return
    }
    const abort = new AbortController()
    void api<{ items: Report[] }>(endpoint(resource), { signal: abort.signal })
      .then((value) => {
        if (!abort.signal.aborted) {
          setReports(value.items)
          setReportId(value.items[0]?.id || '')
        }
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setError(`组合历史读取失败：${message(cause)}`)
      })
      .finally(() => {
        if (!abort.signal.aborted) setHistoryLoading(false)
      })
    return () => abort.abort()
  }, [resource])
  const cancelInspection = async () => {
    if (!resource || !pendingId) return
    try {
      const result = await api<Report>(`${endpoint(resource)}/requests/${encodeURIComponent(pendingId)}/cancel`, {
        method: 'POST',
      })
      setReports((items) => items.map((item) => (item.id === result.id ? result : item)))
    } catch (error) {
      setError(message(error))
    }
  }
  useEffect(() => {
    if (!resource || !pendingId) return
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const result = await api<Report>(`${endpoint(resource)}/requests/${encodeURIComponent(pendingId)}`, {
          signal: abort.signal,
        })
        if (abort.signal.aborted) return
        setError((previous) => (previous.startsWith('组合检查进度读取失败') ? '' : previous))
        setReports((items) => items.map((item) => (item.id === pendingId ? result : item)))
        if (['queued', 'running'].includes(result.status)) timer = setTimeout(poll, 750)
      } catch (cause) {
        if (!abort.signal.aborted) {
          setError('组合检查进度读取失败：' + message(cause))
          timer = setTimeout(poll, 2500)
        }
      }
    }
    void poll()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [pendingId, resource])
  useEffect(() => {
    setPreview(null)
    setGeometryLoading(false)
    if (!resource || !report?.geometry || report.archived) return
    const abort = new AbortController()
    setGeometryLoading(true)
    void api<Geometry>(`/scene-compositions/reports/${encodeURIComponent(report.report_id || report.id)}/geometry`, {
      signal: abort.signal,
    })
      .then((geometry) => {
        if (!abort.signal.aborted)
          setPreview({ geometry, nodes: clone((resource.data as Draft).objects), reportId: report.id })
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setError(`组合几何读取失败：${message(cause)}`)
      })
      .finally(() => {
        if (!abort.signal.aborted) setGeometryLoading(false)
      })
    return () => abort.abort()
  }, [report, resource])
  const change = (next: Draft) => {
    setDraft(next)
    setNotice('')
    setError('')
  }
  const changeNode = (id: string, patch: Partial<Node>) =>
    setDraft((previous) => ({
      ...previous,
      objects: previous.objects.map((node) => (node.node_id === id ? { ...node, ...patch } : node)),
    }))
  const updateParameter = (key: string, value: number | undefined) => {
    if (!selected) return
    const parameters = { ...selected.parameters }
    if (value === undefined) delete parameters[key]
    else parameters[key] = value
    changeNode(selected.node_id, { parameters })
  }
  const updatePhysics = (key: string, value: unknown) => {
    const physics = { ...draft.physics }
    if (value === undefined) delete physics[key]
    else physics[key] = value
    change({ ...draft, physics })
  }
  const uniqueName = (prefix: string, names = draft.objects.map((node) => node.node_id)) => {
    let index = 1
    while (names.includes(`${prefix}_${index}`)) index++
    return `${prefix}_${index}`
  }
  const beginPose = () => {
    recordedPose.current = false
  }
  const changePose = (id: string, patch: Partial<Pose>) => {
    const node = draft.objects.find((item) => item.node_id === id)
    if (
      !node ||
      ((patch.position || node.position).every((v, i) => v === node.position[i]) &&
        (patch.quaternion || node.quaternion).every((v, i) => v === node.quaternion[i]))
    )
      return
    if (!recordedPose.current) {
      setUndo((items) => [
        ...items.slice(-49),
        { id, pose: { position: [...node.position], quaternion: [...node.quaternion] } },
      ])
      recordedPose.current = true
    }
    changeNode(id, patch)
  }
  const changeJoint = (id: string, joint: Joint, value: number | null) => {
    const node = draft.objects.find((n) => n.node_id === id)
    if (!node || joint.coupling || (value !== null && !Number.isFinite(value))) return
    const before = jointValues(node.parameters),
      after = { ...before }
    if (value === null) delete after[joint.name]
    else after[joint.name] = joint.range ? THREE.MathUtils.clamp(value, ...joint.range) : value
    if (after[joint.name] === before[joint.name]) return
    if (!recordedPose.current) {
      setUndo((items) => [...items.slice(-49), { id, joints: { ...before } }])
      recordedPose.current = true
    }
    changeNode(id, { parameters: withJointValues(node.parameters, after) })
  }
  const undoPose = () => {
    const last = undo.at(-1)
    if (!last) return
    if ('pose' in last) changeNode(last.id, last.pose)
    else {
      const node = draft.objects.find((n) => n.node_id === last.id)
      if (node) changeNode(last.id, { parameters: withJointValues(node.parameters, last.joints) })
    }
    selectNode(last.id)
    setUndo((items) => items.slice(0, -1))
    beginPose()
  }
  const addNode = (asset: Resource, id = nextNodeName(draft.objects)) => {
    if (!/^[A-Za-z][A-Za-z0-9_.-]{0,127}$/.test(id) || draft.objects.some((node) => node.node_id === id)) {
      setError('节点 ID 需唯一且以字母开头，使用字母、数字、下划线、点或短横线')
      return false
    }
    change({ ...draft, objects: [...draft.objects, sceneNode(id, refOf(asset))] })
    selectNode(id)
    return true
  }
  const removeNode = () => {
    if (!selected) return
    const rules = draft.randomization.filter((rule) => rule.node_id !== selectedId),
      constraints = draft.constraints.filter((rule) => !rule.nodes.includes(selectedId)),
      objects = draft.objects.filter((node) => node.node_id !== selectedId)
    setUndo((items) => items.filter((entry) => entry.id !== selectedId))
    change({ ...draft, objects, randomization: rules, constraints })
    setSelectedId(objects[0]?.node_id || '')
    setNotice(
      `已移除 ${selectedId}，同步移除 ${draft.randomization.length - rules.length} 项随机化与 ${draft.constraints.length - constraints.length} 项相关约束。保存新版本后生效。`,
    )
  }
  const saveOrPreview = async (save: boolean, run: boolean) => {
    if (locked || pending.current) return
    pending.current = true
    let saved: Resource | null = null
    let checking: Resource | null = null
    onBusy(true)
    setError('')
    setNotice('')
    setOperation(save ? '正在保存不可变场景版本' : '正在编译并执行 10 步原生物理')
    try {
      if (advancedDirty) throw new Error('请先应用高级 JSON，或放弃尚未应用的 JSON 修改')
      const data = validateDraft(draft)
      if (run && (!/^\d+$/.test(seed) || BigInt(seed) > 9223372036854775807n))
        throw new Error('seed 需为 0–9223372036854775807 的整数')
      if (save) {
        if (!name.trim()) throw new Error('请填写场景名称')
        const content = {
          kind: 'scene',
          name: name.trim(),
          description: resource?.description || '',
          tags: resource?.tags || [],
          source: resource?.source || { origin: 'custom' },
          derived_from: resource?.derived_from || null,
          data,
        }
        saved = await api<Resource>(
          resource ? '/resources/' + encodeURIComponent(resource.resource_id) + '/versions' : '/resources',
          {
            method: 'POST',
            body: pretty(resource ? { expected_version_id: expectedVersionId, content } : content),
          },
        )
      }
      if (run) {
        setOperation('正在编译并执行 10 步原生物理')
        // Keep the integer literal exact even beyond JavaScript's safe integer range.
        const fixed = saved || resource
        if (!fixed) throw new Error('请先保存场景版本')
        checking = fixed
        onCheckIssue(fixed)
        const result = await api<Report>(endpoint(fixed), {
          method: 'POST',
          headers: { Prefer: 'respond-async' },
          persistSubmission: true,
          body: `{"steps":10,"seed":${BigInt(seed).toString()}}`,
        })
        if (alive.current && !saved) {
          setReports((previous) => [result, ...previous.filter((item) => item.id !== result.id)])
          setReportId(result.id)
        }
        showNotice(
          ['queued', 'running'].includes(result.status)
            ? (saved ? '已保存 v' + saved.revision + '。' : '') + '原生物理检查已提交，可在此版本查看进度。'
            : `${saved ? `已保存 v${saved.revision}；` : ''}组合检查返回：引擎${stage(result.engine_load.status)}，物理${stage(result.physics.status)}。任务未检查。`,
          result.status === 'failed',
        )
      } else showNotice(`已保存场景 v${saved!.revision}；尚未原生验证`)
    } catch (cause) {
      if (checking && alive.current) onCheckIssue(checking, requestIssue(cause))
      const text = `${saved ? `v${saved.revision} 已保存，原生预览未完成；可对该版本重试。` : ''}${message(cause)}`
      if (alive.current) setError(text)
      showNotice(text, true)
    } finally {
      // Finish the compile request and record its result before parent selection unmounts us.
      pending.current = false
      onBusy(false)
      if (alive.current) {
        setOperation('')
        if (saved) onSaved(saved)
      }
    }
  }
  const matching = selected
    ? adaptations.filter(
        (item) => item.data.engine === 'mujoco' && sameRef(item.data.asset as Reference, selected.asset),
      )
    : []
  const selectedEuler = selected
    ? new THREE.Euler()
        .setFromQuaternion(
          new THREE.Quaternion(
            selected.quaternion[1],
            selected.quaternion[2],
            selected.quaternion[3],
            selected.quaternion[0],
          ),
          'XYZ',
        )
        .toArray()
        .slice(0, 3)
        .map((value) => THREE.MathUtils.radToDeg(Number(value)))
    : [0, 0, 0]
  const checked = new Set<string>()
  const originals = new Map(preview?.nodes.map((node) => [node.node_id, node]))
  const withGeometry = new Set(preview?.geometry.geoms.map((geom) => geom.node_id))
  for (const node of draft.objects) {
    const original = originals.get(node.node_id)
    if (
      original &&
      withGeometry.has(node.node_id) &&
      sameRef(original.asset, node.asset) &&
      sameRef(original.adaptation, node.adaptation)
    )
      checked.add(node.node_id)
  }
  const { models, refresh } = useDraftModels(
    draft.objects.filter((n) => !checked.has(n.node_id) || !preview?.geometry.articulation),
  )
  const compiledRigs = useMemo(() => {
    const rigs = new Map<string, Rig>()
    if (preview?.geometry.articulation)
      for (const n of preview.nodes) {
        const rig = nodeRig(
          preview.geometry.articulation,
          n.node_id,
          poseMatrix(preview.geometry.node_poses?.[n.node_id] || n).invert(),
        )
        if (rig) rigs.set(n.node_id, rig)
      }
    return rigs
  }, [preview])
  const rigs = new Map<string, Rig>()
  for (const n of draft.objects) {
    const source = models.get(draftModelKey(n))?.model?.articulation
    if (checked.has(n.node_id) && !preview?.geometry.articulation && source?.joints.length) checked.delete(n.node_id)
    const rig = checked.has(n.node_id) ? compiledRigs.get(n.node_id) : source
    if (rig) rigs.set(n.node_id, rig)
  }
  const rig = selected && rigs.get(selected.node_id)
  const editable = rig?.joints.filter((j) => !j.coupling) || []
  const joint = editable.find((j) => jointChoice.id === selectedId && jointChoice.name === j.name) || editable[0]
  const value = joint && selected ? (jointValues(selected.parameters)[joint.name] ?? joint.reference) : 0
  const factor = joint?.kind === 'hinge' ? 180 / Math.PI : 1,
    unit = joint?.kind === 'hinge' ? '°' : 'm'
  const jointMode = mode === 'joint' && !joint ? 'translate' : mode
  const modelFor = (node: Node): DraftModel =>
    checked.has(node.node_id)
      ? { label: '场景检查几何' }
      : models.get(draftModelKey(node)) || { label: '正在读取模型…' }
  const nameFor = (node: Node) =>
    assets.find((asset) => sameReference(asset, node.asset))?.name ||
    models.get(draftModelKey(node))?.assetName ||
    node.node_id
  const selectedModel = selected && modelFor(selected)
  const fixed = selected?.adaptation || selected?.asset
  return (
    <section className="registry-center registry-panel scene-editor" aria-label="场景组合编辑器">
      <header className="scene-command-bar">
        <div className="scene-breadcrumb">
          <button className="text-button" onClick={onBack} disabled={locked}>
            <ArrowLeft size={15} />
            场景库
          </button>
          <ChevronRight size={14} />
          {resource ? (
            <h1>{resource.name}</h1>
          ) : (
            <input
              aria-label="场景名称"
              placeholder="输入新场景名称"
              maxLength={200}
              value={name}
              disabled={locked}
              onChange={(event) => setName(event.target.value)}
            />
          )}
          <small role="status">
            {resource
              ? dirty
                ? '基于 v' + resource.revision + ' 的草稿'
                : '已保存 v' + resource.revision
              : '新建草稿'}
          </small>
        </div>
        <div className="scene-save-bar">
          <label>
            采样 seed
            <input
              aria-label="场景采样seed"
              inputMode="numeric"
              pattern="[0-9]+"
              value={seed}
              disabled={locked}
              onChange={(event) => setSeed(event.target.value)}
            />
          </label>
          <button
            className="button secondary"
            aria-label="保存场景新版本"
            disabled={locked || !dirty || advancedDirty || !name.trim() || !draft.objects.length}
            onClick={() => void saveOrPreview(true, false)}
          >
            <Save size={16} />
            仅保存
          </button>
          {dirty || !resource ? (
            <button
              className="button primary"
              aria-label="保存场景并原生预览"
              disabled={locked || !dirty || advancedDirty || !name.trim() || !draft.objects.length}
              onClick={() => void saveOrPreview(true, true)}
            >
              <FlaskConical size={16} />
              保存并检查
            </button>
          ) : (
            <button
              className="button primary"
              aria-label="原生预览当前场景版本"
              disabled={locked || dirty || historyLoading || Boolean(pendingId)}
              onClick={() => void saveOrPreview(false, true)}
            >
              <FlaskConical size={16} />
              运行物理检查
            </button>
          )}
          {pendingId && (
            <button className="text-button" onClick={() => void cancelInspection()}>
              取消原生检查
            </button>
          )}
        </div>
      </header>
      <div className="registry-panel-body">
        {resource?.source.origin === 'official' && (
          <p className="registry-notice">修改官方来源场景将保存为独立自定义派生资源，原版本保留。</p>
        )}
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="registry-notice" role="status">
            {notice}
          </p>
        )}

        <div className="scene-edit-layout">
          <aside className="scene-library" aria-label="场景对象与资产">
            {picker ? (
              <section className="scene-picker" aria-label="选择要加入场景的资产">
                <header>
                  <h2>添加资产</h2>
                  <button
                    className="icon-button"
                    aria-label="收起资产选择"
                    title="返回场景对象"
                    disabled={locked}
                    onClick={() => setPicker(null)}
                  >
                    <X size={16} />
                  </button>
                </header>
                <nav className="resource-detail-tabs" aria-label="资产选择来源">
                  <button
                    aria-current={picker === 'project' ? 'page' : undefined}
                    disabled={locked}
                    onClick={() => setPicker('project')}
                  >
                    项目资产
                  </button>
                  <button
                    aria-current={picker === 'benchmark' ? 'page' : undefined}
                    disabled={locked}
                    onClick={() => setPicker('benchmark')}
                  >
                    Benchmark 目录
                  </button>
                </nav>
                {picker === 'benchmark' ? (
                  <BenchmarkAssetPicker
                    disabled={locked || advancedDirty}
                    onBusy={onBusy}
                    onReferenced={(result) => {
                      if (!result.can_add_to_scene) return
                      const nodeId = uniqueName('benchmark_object')
                      const object = result.asset.data.asset_type === 'object'
                      setAssets((items) =>
                        items.some((item) => item.resource_id === result.asset.resource_id)
                          ? items
                          : [...items, result.asset],
                      )
                      change({
                        ...draft,
                        objects: [
                          ...draft.objects,
                          {
                            node_id: nodeId,
                            asset: refOf(result.asset),
                            adaptation: null,
                            position: [0.4, 0, object ? result.placement_height_m + 0.001 : 0],
                            quaternion: [1, 0, 0, 0],
                            roles: object ? ['object'] : [],
                            parameters: {},
                          },
                        ],
                      })
                      selectNode(nodeId)
                      setNotice('已加入 ' + result.asset.name + ' v' + result.asset.revision)
                    }}
                  />
                ) : (
                  <SceneAssetPicker
                    assets={assets}
                    loading={loadingCatalog}
                    disabled={locked || advancedDirty}
                    nextId={nextNodeName(draft.objects)}
                    selectedId={selected?.node_id}
                    onAdd={addNode}
                    onReplace={(asset) => {
                      if (!selected) return
                      changeNode(selected.node_id, {
                        asset: refOf(asset),
                        adaptation: null,
                        parameters: withJointValues(selected.parameters, {}),
                      })
                      setUndo((items) => items.filter((entry) => entry.id !== selected.node_id))
                      setNotice('已替换选中节点的资产版本，保留位姿和物理属性。')
                    }}
                  />
                )}
              </section>
            ) : (
              <>
                <header>
                  <h2>场景对象</h2>
                  <small>{draft.objects.length}</small>
                </header>
                <button
                  className="button secondary"
                  disabled={locked || advancedDirty}
                  aria-expanded={!!picker}
                  onClick={() => setPicker('project')}
                >
                  <Plus size={14} />
                  添加资产
                </button>
                <div ref={tree} className="scene-node-list" aria-label="场景节点树">
                  {draft.objects.map((node) => {
                    const name = nameFor(node)
                    return (
                      <button
                        key={node.node_id}
                        title={name}
                        aria-pressed={inspector.kind === 'node' && selectedId === node.node_id}
                        aria-label={'选择节点 ' + node.node_id}
                        disabled={locked}
                        onClick={() => selectNode(node.node_id)}
                      >
                        <Box size={15} />
                        <span>
                          <strong>{name}</strong>
                          <small>
                            {node.node_id}
                            {' · ' + modelFor(node).label}
                          </small>
                        </span>
                      </button>
                    )
                  })}
                  {draft.cameras.map((item, index) => (
                    <button
                      key={index}
                      aria-pressed={inspector.kind === 'camera' && inspector.index === index}
                      disabled={locked}
                      onClick={() => setInspector({ kind: 'camera', index })}
                    >
                      <CameraIcon size={15} />
                      {item.name}
                    </button>
                  ))}
                  {draft.lights.map((item, index) => (
                    <button
                      key={index}
                      aria-pressed={inspector.kind === 'light' && inspector.index === index}
                      disabled={locked}
                      onClick={() => setInspector({ kind: 'light', index })}
                    >
                      <Lightbulb size={15} />
                      {item.name}
                    </button>
                  ))}
                  <button
                    aria-pressed={inspector.kind === 'physics'}
                    disabled={locked}
                    onClick={() => setInspector({ kind: 'physics' })}
                  >
                    <Settings2 size={15} />
                    场景物理
                  </button>
                </div>
                <details>
                  <summary>添加相机或灯光</summary>
                  <div className="registry-actions">
                    <button
                      className="button secondary"
                      aria-label="添加场景相机"
                      disabled={locked || advancedDirty}
                      onClick={() => {
                        setInspector({ kind: 'camera', index: draft.cameras.length })
                        change({
                          ...draft,
                          cameras: [
                            ...draft.cameras,
                            {
                              name: uniqueName(
                                'camera',
                                draft.cameras.map((item) => item.name),
                              ),
                              position: [1.5, -1.5, 1.2],
                              target: [0, 0, 0.3],
                              fov_deg: 50,
                            },
                          ],
                        })
                      }}
                    >
                      <Plus size={14} />
                      添加相机
                    </button>

                    <button
                      className="button secondary"
                      aria-label="添加场景灯光"
                      disabled={locked || advancedDirty}
                      onClick={() => {
                        setInspector({ kind: 'light', index: draft.lights.length })
                        change({
                          ...draft,
                          lights: [
                            ...draft.lights,
                            {
                              name: uniqueName(
                                'light',
                                draft.lights.map((item) => item.name),
                              ),
                              position: [0, 0, 3],
                              color: [1, 1, 1],
                              intensity: 1,
                            },
                          ],
                        })
                      }}
                    >
                      <Plus size={14} />
                      添加灯光
                    </button>
                  </div>
                </details>
              </>
            )}
          </aside>
          <div className="scene-workspace">
            <div className="registry-actions">
              <button
                className="button secondary"
                aria-label="平移场景节点"
                aria-pressed={mode === 'translate'}
                onClick={() => setMode('translate')}
                disabled={locked}
              >
                <Move size={14} />
                平移
              </button>
              <button
                className="button secondary"
                aria-label="旋转场景节点"
                aria-pressed={mode === 'rotate'}
                onClick={() => setMode('rotate')}
                disabled={locked}
              >
                <RotateCw size={14} />
                旋转
              </button>
              {joint && (
                <button
                  className="button secondary"
                  aria-pressed={mode === 'joint'}
                  disabled={locked || advancedDirty}
                  onClick={() => setMode('joint')}
                >
                  关节
                </button>
              )}
              <button
                className="button secondary"
                aria-label="撤销位姿"
                title={undo.length ? '撤销 ' + undo.at(-1)!.id + ' 的上一次位姿修改' : '撤销上一次平移或旋转'}
                disabled={locked || advancedDirty || !undo.length}
                onClick={undoPose}
              >
                <Undo2 size={14} />
                撤销位姿
              </button>
            </div>
            <SceneViewport
              nodes={draft.objects}
              cameras={draft.cameras}
              lights={draft.lights}
              randomized={randomized}
              selectedId={inspector.kind === 'node' ? selectedId : ''}
              onSelect={selectNode}
              focusRequest={focusRequest}
              onPose={changePose}
              onBeginPose={beginPose}
              models={models}
              preview={preview}
              mode={jointMode}
              joint={joint}
              rigs={rigs}
              onJoint={changeJoint}
              onPickJoint={(id, name) => setJointChoice({ id, name })}
              disabled={locked || advancedDirty}
            />
            {dirty && preview && (
              <small className="registry-section-note">
                草稿使用已选版本的几何。保存并检查后可查看新布局的物理结果。
              </small>
            )}
            {geometryLoading && <p role="status">正在读取真实编译几何…</p>}
            {resource && (
              <SceneCheckResults
                resource={resource}
                report={report}
                rejection={rejection}
                loading={historyLoading}
                pending={!!pendingId}
                dirty={dirty}
                busy={locked}
                canLocate={(id) => {
                  const original = base.objects.find((node) => node.node_id === id)
                  const current = draft.objects.find((node) => node.node_id === id)
                  return (
                    !!original &&
                    !!current &&
                    sameRef(original.asset, current.asset) &&
                    sameRef(original.adaptation, current.adaptation)
                  )
                }}
                onLocate={(id) => {
                  setPicker(null)
                  selectNode(id)
                  setFocusRequest((request) => request + 1)
                }}
                onTask={onTask}
              />
            )}
          </div>
          <aside ref={properties} className="scene-inspector" aria-label="属性面板">
            <h2>对象属性</h2>
            {inspector.kind === 'node' && selected && (
              <>
                <fieldset className="scene-properties" disabled={locked || advancedDirty}>
                  <legend>节点属性，{selected.node_id}</legend>
                  {selectedModel && (
                    <div className="scene-node-model" role="status">
                      <strong>{nameFor(selected)}</strong>
                      <small>{selectedModel.label}</small>
                      {selectedModel.detail && <p>{selectedModel.detail}</p>}
                      {selectedModel.detail && fixed && (
                        <div>
                          <a
                            target="_blank"
                            rel="noreferrer"
                            href={workspaceHref('resources', fixed.kind === 'adaptation' ? 'adaptations' : 'assets', {
                              resource: fixed.resource_id,
                              version: fixed.version_id,
                              digest: fixed.content_sha256,
                              panel: 'preview',
                            })}
                          >
                            打开固定版本预览 ↗
                          </a>
                          {selectedModel.needsAdaptation && (
                            <button className="text-button" onClick={() => adaptationField.current?.focus()}>
                              选择引擎适配
                            </button>
                          )}
                          <button className="text-button" onClick={() => refresh(selected)}>
                            重新读取模型
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                  {joint && selected && (
                    <section className="scene-joints" aria-label="关节姿态">
                      <label>
                        关节
                        <select
                          aria-label="选择关节"
                          value={joint.name}
                          onChange={(e) => {
                            setJointChoice({ id: selectedId, name: e.target.value })
                            setMode('joint')
                          }}
                        >
                          {editable.map((j) => (
                            <option key={j.name} value={j.name}>
                              {j.name} · {j.kind === 'hinge' ? '旋转' : '滑动'}
                            </option>
                          ))}
                        </select>
                      </label>
                      <div className="scene-joint-input" onFocusCapture={beginPose}>
                        <input
                          type="range"
                          aria-label={'拖动关节 ' + joint.name}
                          min={
                            joint.range
                              ? joint.range[0] * factor
                              : Math.min(joint.kind === 'hinge' ? -180 : -1, value * factor - 1)
                          }
                          max={
                            joint.range
                              ? joint.range[1] * factor
                              : Math.max(joint.kind === 'hinge' ? 180 : 1, value * factor + 1)
                          }
                          step="any"
                          value={value * factor}
                          onPointerDown={() => {
                            beginPose()
                            setMode('joint')
                          }}
                          onKeyDown={(e) => {
                            if (!e.repeat) beginPose()
                          }}
                          onChange={(e) => {
                            setMode('joint')
                            changeJoint(selectedId, joint, Number(e.target.value) / factor)
                          }}
                        />
                        <NumberField
                          label={'关节值 ' + unit}
                          value={value * factor}
                          min={joint.range ? joint.range[0] * factor : undefined}
                          max={joint.range ? joint.range[1] * factor : undefined}
                          onChange={(number) => {
                            setMode('joint')
                            changeJoint(selectedId, joint, number / factor)
                          }}
                        />
                      </div>
                      <small>
                        {joint.range
                          ? joint.range.map((n) => Number((n * factor).toFixed(3))).join(' 至 ') + ' ' + unit
                          : '连续关节'}{' '}
                        · {joint.kind === 'hinge' ? '拖动视口圆环旋转' : '拖动视口箭头平移'}
                      </small>
                      {rig?.joints.some((j) => j.coupling?.driver === joint.name) && (
                        <small>
                          联动关节{' '}
                          {rig.joints
                            .filter((j) => j.coupling?.driver === joint.name)
                            .map((j) => j.name)
                            .join('、')}
                        </small>
                      )}
                      <button
                        className="text-button"
                        disabled={!Object.hasOwn(jointValues(selected.parameters), joint.name)}
                        onClick={() => {
                          beginPose()
                          changeJoint(selectedId, joint, null)
                        }}
                      >
                        恢复此关节默认值
                      </button>
                    </section>
                  )}
                  {!rig &&
                    fixed &&
                    (selected.adaptation ||
                      ['mjcf', 'urdf'].includes(
                        String(assets.find((a) => a.resource_id === selected.asset.resource_id)?.data.format),
                      )) && (
                      <div className="scene-joints">
                        <small>关节编辑需要此版本的原生关节结构。</small>
                        <a
                          href={workspaceHref('resources', fixed.kind === 'adaptation' ? 'adaptations' : 'assets', {
                            resource: fixed.resource_id,
                            version: fixed.version_id,
                            digest: fixed.content_sha256,
                            panel: 'preview',
                          })}
                          target="_blank"
                          rel="noreferrer"
                        >
                          打开资产预览并运行原生检查 ↗
                        </a>
                        <button className="text-button" onClick={() => refresh(selected)}>
                          读取更新后的关节结构
                        </button>
                      </div>
                    )}
                  <div className="scene-pose-fields" onFocusCapture={beginPose}>
                    <VectorFields
                      label="节点位置 (m)"
                      value={selected.position}
                      onChange={(position) => changePose(selected.node_id, { position })}
                    />
                    <VectorFields
                      label="节点旋转 XYZ (度)"
                      value={selectedEuler}
                      onChange={(values) => {
                        const q = new THREE.Quaternion()
                          .setFromEuler(
                            new THREE.Euler(
                              ...(values.map(THREE.MathUtils.degToRad) as [number, number, number]),
                              'XYZ',
                            ),
                          )
                          .normalize()
                        changePose(selected.node_id, { quaternion: [q.w, q.x, q.y, q.z] })
                      }}
                    />
                  </div>
                  <small aria-label="节点四元数wxyz">
                    保存姿态 [w,x,y,z]：[{selected.quaternion.map((value) => Number(value.toFixed(6))).join(', ')}]
                  </small>
                  {randomized.includes(selectedId) && (
                    <p className="registry-notice">
                      此节点有随机化规则，拖拽已停用。位置数值是模板基值，采样会覆盖对应轴；请在高级 JSON
                      移除相关随机化规则后拖拽摆放。
                    </p>
                  )}
                  <details>
                    <summary>固定版本引用</summary>{' '}
                    {onOpenReference && (
                      <>
                        <ResourceReferenceLink
                          reference={selected.asset}
                          label="使用的固定资产"
                          busy={locked}
                          onOpen={onOpenReference}
                        />
                        {selected.adaptation && (
                          <ResourceReferenceLink
                            reference={selected.adaptation}
                            label="使用的引擎适配"
                            busy={locked}
                            onOpen={onOpenReference}
                          />
                        )}
                      </>
                    )}
                    <small>节点位姿控制资产基座。关节初始值随场景版本保存。</small>
                  </details>
                  <RolesField
                    key={selectedId}
                    value={selected.roles}
                    onChange={(roles) => changeNode(selectedId, { roles })}
                  />
                  <label>
                    匹配的 MuJoCo 适配版本
                    <select
                      ref={adaptationField}
                      aria-label="节点引擎适配"
                      value={selected.adaptation?.version_id || ''}
                      onChange={(event) => {
                        setUndo((items) => items.filter((entry) => entry.id !== selectedId || 'pose' in entry))
                        changeNode(selectedId, {
                          parameters: withJointValues(selected.parameters, {}),
                          adaptation: adaptations.find((item) => item.version_id === event.target.value)
                            ? refOf(adaptations.find((item) => item.version_id === event.target.value)!)
                            : null,
                        })
                      }}
                    >
                      <option value="">直接使用资产原生格式</option>
                      {selected.adaptation &&
                        !matching.some((item) => item.version_id === selected.adaptation?.version_id) && (
                          <option value={selected.adaptation.version_id}>
                            原引用：{selected.adaptation.version_id}
                          </option>
                        )}
                      {matching.map((item) => (
                        <option key={item.version_id} value={item.version_id}>
                          {item.name} / v{item.revision}
                        </option>
                      ))}
                    </select>
                  </label>
                  <div className="scene-vector scene-two">
                    <OptionalNumber
                      label="节点质量 (kg)"
                      value={selected.parameters.mass_kg}
                      disabled={locked}
                      min={0.000001}
                      onChange={(value) => updateParameter('mass_kg', value)}
                    />
                    <OptionalNumber
                      label="节点摩擦"
                      value={selected.parameters.friction}
                      disabled={locked}
                      min={0}
                      max={10}
                      onChange={(value) => updateParameter('friction', value)}
                    />
                  </div>
                  <small>质量/摩擦是原生编译覆写；不兼容的多刚体资产或参数会显示引擎诊断。</small>
                </fieldset>

                <div className="registry-actions">
                  <button
                    className="button secondary"
                    aria-label="复制场景节点"
                    disabled={locked || advancedDirty || !selected}
                    onClick={() => {
                      if (selected) {
                        const node_id = uniqueName(selected.node_id)
                        change({ ...draft, objects: [...draft.objects, { ...clone(selected), node_id }] })
                        selectNode(node_id)
                        setNotice('已复制节点姿态和属性；随机化与约束未复制。新节点需重新编译。')
                      }
                    }}
                  >
                    <Copy size={14} />
                    复制
                  </button>
                  <button
                    className="button danger"
                    aria-label="删除场景节点"
                    title="场景至少保留一个节点"
                    disabled={locked || advancedDirty || !selected || draft.objects.length === 1}
                    onClick={removeNode}
                  >
                    <Trash2 size={14} />
                    删除
                  </button>
                </div>
              </>
            )}
            {inspector.kind === 'camera' && (
              <fieldset disabled={locked || advancedDirty}>
                <legend>相机</legend>
                {draft.cameras.map(
                  (camera, index) =>
                    index === inspector.index && (
                      <div className="scene-setting-item" key={index}>
                        <label>
                          相机名称
                          <input
                            aria-label={`相机${index + 1}名称`}
                            value={camera.name}
                            onChange={(event) =>
                              change({
                                ...draft,
                                cameras: draft.cameras.map((old, i) =>
                                  i === index ? { ...old, name: event.target.value } : old,
                                ),
                              })
                            }
                          />
                        </label>
                        <VectorFields
                          label={`相机${index + 1}位置`}
                          value={camera.position}
                          onChange={(position) =>
                            change({
                              ...draft,
                              cameras: draft.cameras.map((old, i) => (i === index ? { ...old, position } : old)),
                            })
                          }
                        />
                        <VectorFields
                          label={`相机${index + 1}目标`}
                          value={camera.target}
                          onChange={(target) =>
                            change({
                              ...draft,
                              cameras: draft.cameras.map((old, i) => (i === index ? { ...old, target } : old)),
                            })
                          }
                        />
                        <NumberField
                          label={`相机${index + 1}视角 (度)`}
                          value={camera.fov_deg}
                          min={0.01}
                          max={179.99}
                          onChange={(fov_deg) =>
                            change({
                              ...draft,
                              cameras: draft.cameras.map((old, i) => (i === index ? { ...old, fov_deg } : old)),
                            })
                          }
                        />
                        <button
                          className="button secondary"
                          aria-label={`删除相机 ${camera.name}`}
                          onClick={() => {
                            change({ ...draft, cameras: draft.cameras.filter((_, i) => i !== index) })
                            setInspector({ kind: 'physics' })
                          }}
                        >
                          <Trash2 size={14} />
                          删除相机
                        </button>
                      </div>
                    ),
                )}
              </fieldset>
            )}
            {inspector.kind === 'light' && (
              <fieldset disabled={locked || advancedDirty}>
                <legend>灯光</legend>
                {draft.lights.map(
                  (light, index) =>
                    index === inspector.index && (
                      <div className="scene-setting-item" key={index}>
                        <label>
                          灯光名称
                          <input
                            aria-label={`灯光${index + 1}名称`}
                            value={light.name}
                            onChange={(event) =>
                              change({
                                ...draft,
                                lights: draft.lights.map((old, i) =>
                                  i === index ? { ...old, name: event.target.value } : old,
                                ),
                              })
                            }
                          />
                        </label>
                        <VectorFields
                          label={`灯光${index + 1}位置`}
                          value={light.position}
                          onChange={(position) =>
                            change({
                              ...draft,
                              lights: draft.lights.map((old, i) => (i === index ? { ...old, position } : old)),
                            })
                          }
                        />
                        <VectorFields
                          label={`灯光${index + 1}颜色 RGB`}
                          value={light.color}
                          min={0}
                          max={1}
                          onChange={(color) =>
                            change({
                              ...draft,
                              lights: draft.lights.map((old, i) => (i === index ? { ...old, color } : old)),
                            })
                          }
                        />
                        <NumberField
                          label={`灯光${index + 1}强度`}
                          value={light.intensity}
                          min={0}
                          max={100000}
                          onChange={(intensity) =>
                            change({
                              ...draft,
                              lights: draft.lights.map((old, i) => (i === index ? { ...old, intensity } : old)),
                            })
                          }
                        />
                        <button
                          className="button secondary"
                          aria-label={`删除灯光 ${light.name}`}
                          onClick={() => {
                            change({ ...draft, lights: draft.lights.filter((_, i) => i !== index) })
                            setInspector({ kind: 'physics' })
                          }}
                        >
                          <Trash2 size={14} />
                          删除灯光
                        </button>
                      </div>
                    ),
                )}
              </fieldset>
            )}
            {inspector.kind === 'physics' && (
              <fieldset disabled={locked || advancedDirty}>
                <legend>场景物理</legend>
                <label>
                  引擎
                  <select
                    aria-label="场景物理引擎"
                    value={String(draft.physics.engine || '')}
                    onChange={(event) => updatePhysics('engine', event.target.value)}
                  >
                    <option value="">未设置</option>
                    <option value="mujoco">MuJoCo</option>
                    {draft.physics.engine !== undefined && draft.physics.engine !== 'mujoco' && (
                      <option value={String(draft.physics.engine)}>
                        {String(draft.physics.engine)}（当前组合器不支持）
                      </option>
                    )}
                  </select>
                </label>
                {vector3(draft.physics.gravity_m_s2) ? (
                  <VectorFields
                    label="重力 (m/s²)"
                    value={draft.physics.gravity_m_s2 as number[]}
                    min={-10000}
                    max={10000}
                    onChange={(value) => updatePhysics('gravity_m_s2', value)}
                  />
                ) : (
                  <p className="registry-section-note">重力尚未设置或格式无效；需使用三个有限数值。</p>
                )}
                <OptionalNumber
                  label="物理时间步 (s)"
                  value={draft.physics.timestep_seconds}
                  disabled={locked}
                  min={0.000001}
                  max={0.1}
                  onChange={(value) => updatePhysics('timestep_seconds', value)}
                />
                <OptionalNumber
                  label="全局摩擦"
                  value={draft.physics.friction}
                  disabled={locked}
                  min={0}
                  max={10}
                  onChange={(value) => updatePhysics('friction', value)}
                />
                <button
                  className="button secondary"
                  aria-label="填写MuJoCo默认物理"
                  onClick={() =>
                    change({
                      ...draft,
                      physics: {
                        engine: 'mujoco',
                        gravity_m_s2: [0, 0, -9.81],
                        timestep_seconds: 0.002,
                        ...draft.physics,
                      },
                    })
                  }
                >
                  填写缺失的 MuJoCo 默认物理
                </button>
                <small>原生组合需要 engine、重力与时间步；摩擦可选。随机化与约束保留于高级 JSON。</small>
              </fieldset>
            )}
          </aside>
        </div>
        {operation && (
          <p role="status">
            <LoaderCircle size={14} className="spin" /> {operation}…
          </p>
        )}
        {resource && (
          <details
            className="scene-report-drawer"
            key={report?.id + '/' + report?.status}
            open={report?.status === 'failed' || !!pendingId}
          >
            <summary>
              检查记录 · v{resource.revision}{' '}
              <span>{report ? '物理' + stage(report.physics.status) : historyLoading ? '读取中…' : '尚无记录'}</span>
            </summary>
            {historyLoading && <p role="status">正在读取场景组合检查历史…</p>}
            {reports.length > 0 && (
              <label>
                当前版本原生检查历史
                <select
                  aria-label="场景组合检查历史"
                  value={reportId}
                  disabled={locked}
                  onChange={(event) => setReportId(event.target.value)}
                >
                  {reports.map((item) => (
                    <option key={item.id} value={item.id}>
                      {new Date(item.created_at).toLocaleString('zh-CN')}，加载{stage(item.engine_load.status)}，物理
                      {stage(item.physics.status)} / {item.id}
                    </option>
                  ))}
                </select>
              </label>
            )}
            {report && (
              <div className="scene-evidence" aria-label="场景原生检查结果">
                <p>
                  <strong>
                    {dirty
                      ? '以下证据仅属于已保存版本，当前草稿未验证。'
                      : `证据属于已保存版本 v${resource.revision}。`}
                  </strong>
                  检查 ID：<code>{report.id}</code>
                </p>
                <p>
                  本次 seed：
                  {report.settings?.seed_text ??
                    (Number.isSafeInteger(report.settings?.seed)
                      ? String(report.settings?.seed)
                      : report.settings?.seed === undefined
                        ? '见原生采样报告'
                        : '超过浏览器安全整数范围，数值显示可能舍入')}
                </p>
                {report.status === 'cancelled' && <p role="status">本次原生检查已取消。</p>}
                {['queued', 'running'].includes(report.status) && (
                  <p role="status">{report.status === 'queued' ? '原生检查正在排队' : '原生检查正在运行'}</p>
                )}
                <div className="asset-inspection-stages">
                  <div>
                    <span>引擎加载</span>
                    <strong>{stage(report.engine_load.status)}</strong>
                  </div>
                  <div>
                    <span>短步物理</span>
                    <strong>{stage(report.physics.status)}</strong>
                    <small>
                      {report.physics.completed_steps ?? 0} / {report.physics.requested_steps ?? 10} 步，有限值{' '}
                      {report.physics.finite === true ? '是' : report.physics.finite === false ? '否' : '未检查'}
                    </small>
                  </div>
                  <div>
                    <span>任务执行</span>
                    <strong>未检查</strong>
                  </div>
                </div>
                {report.error != null && (
                  <p className="registry-error" role="alert">
                    {message(report.error)}
                  </p>
                )}
                {report.engine_load.diagnosis && <p className="registry-error">{report.engine_load.diagnosis}</p>}
                {report.physics.diagnosis && <p className="registry-error">{report.physics.diagnosis}</p>}
                {report.geometry?.complete === false && (
                  <p className="registry-notice">几何导出不完整：{pretty(report.geometry.omitted_geoms)}</p>
                )}
                {!!report.physics.warnings?.length && <pre>{pretty(report.physics.warnings)}</pre>}
                {!!report.limitations?.length && (
                  <ul>
                    {report.limitations.map((item, index) => (
                      <li key={index}>{item}</li>
                    ))}
                  </ul>
                )}
                <details>
                  <summary>原生模型、采样位姿、seed 与检查身份</summary>
                  <pre>{pretty(report)}</pre>
                </details>
              </div>
            )}
          </details>
        )}
        {resource && (
          <div className="registry-actions">
            <button className="button secondary" onClick={onDetails} disabled={locked}>
              版本详情与引用
            </button>
          </div>
        )}
        <details className="scene-advanced">
          <summary>高级场景 JSON：随机化、约束及完整配置</summary>
          <p>
            JSON 与可视化表单共享同一份草稿。编辑后请应用；删除节点时表单会同步删除关联随机化/约束，手动 JSON
            不允许悬挂引用。
          </p>
          <textarea
            aria-label="场景高级JSON"
            rows={16}
            value={advanced}
            disabled={locked}
            onChange={(event) => {
              setAdvanced(event.target.value)
              setAdvancedDirty(true)
            }}
          />
          <div className="registry-actions">
            <button
              className="button secondary"
              aria-label="应用场景JSON"
              disabled={locked || !advancedDirty}
              onClick={() => {
                try {
                  const next = validateDraft(JSON.parse(advanced))
                  setUndo([])
                  change(clone(next))
                  setAdvancedDirty(false)
                  if (!next.objects.some((node) => node.node_id === selectedId))
                    setSelectedId(next.objects[0]?.node_id || '')
                } catch (cause) {
                  setError(message(cause))
                }
              }}
            >
              应用 JSON 到草稿
            </button>
            <button
              className="button secondary"
              disabled={locked || !advancedDirty}
              onClick={() => {
                setAdvanced(pretty(draft))
                setAdvancedDirty(false)
              }}
            >
              放弃未应用 JSON
            </button>
          </div>
        </details>

        <details>
          <summary>当前组合引擎支持范围</summary>
          {capabilityError ? (
            <p className="registry-error">支持范围读取失败：{capabilityError}</p>
          ) : (
            <pre>{pretty(capabilities)}</pre>
          )}
        </details>
      </div>
    </section>
  )
}
