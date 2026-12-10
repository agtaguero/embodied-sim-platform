import type { SceneIssue } from './SceneCheckResults'
import { lazy, Suspense, useCallback, useEffect, useEffectEvent, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Box, Copy, Download, GitCompareArrows, LoaderCircle, Plus, RefreshCw, Trash2, Upload, X } from 'lucide-react'
import { api } from '../../shared/api'
import '../../shared/registry.css'
import './ResourceWorkspace.css'
import ResourceRelations from './ResourceRelations'
import AssetDrawer from './AssetDrawer'
import SceneLibrary from './SceneLibrary'
import {
  isSceneEditorRoute,
  navigateWorkspace,
  registerWorkspaceGuard,
  useWorkspaceRoute,
} from '../../shared/workspace-navigation'
import { NativeResourceWorkbench, NativeResourceHistory } from './NativeResourceWorkbench'
import ComposedTaskPanel from './ComposedTaskPanel'
import { sameReference } from '../generation/generation-navigation'
import ResourceEvaluationPanel from './ResourceEvaluationPanel'
import { ResourceFiles, ResourceFileInputs, readResourceFiles, uploadResourceFiles } from './ResourceFiles'
import { ResourcePackageExport, ResourcePackageImport } from './ResourcePackages'
import { ResourceByteGC } from './ResourceByteGC'
import type { FileDeclaration, PendingFile } from './ResourceFiles'
import AssetCapabilityCard, { AssetCapabilityDetails } from './AssetCapabilityCard'
import { assetTypes, capabilityKey } from './asset-capabilities'
import type { AssetCapabilityPage, AssetCapabilitySummary, AssetType } from './asset-capabilities'
import { loadAllResourcePages } from './resource-pages'
import type { ResourcePageResult } from './resource-pages'

const AssetPreview = lazy(() => import('./AssetPreview'))
const CaptureCenter = lazy(() => import('../generation/CaptureCenter'))
const SceneEditor = lazy(() => import('./SceneEditor'))
const BenchmarkResourceBrowser = lazy(() => import('./BenchmarkResourceBrowser'))

export type Kind = 'asset' | 'adaptation' | 'scene' | 'task' | 'instance'
export type Reference = { kind: Kind; resource_id: string; version_id: string; content_sha256: string }
type Source = {
  origin: 'custom' | 'official'
  uri: string | null
  upstream_version: string | null
  license: string | null
}
type Content = {
  kind: Kind
  name: string
  description: string
  tags: string[]
  source: Source
  data: Record<string, unknown>
  derived_from: Reference | null
}
export type Resource = Content & {
  resource_id: string
  version_id: string
  revision: number
  content_sha256: string
  created_at: string
  metadata_only: boolean
  executable: boolean
  official_identity: string
  validation: { status: string; reason: string }
}
type ResourcePage = ResourcePageResult<Resource>
type Usage = { source: Reference; path: string }
type ExternalUsage = { owner_kind: string; owner_id: string; version_id: string }
type Change = { path: string; before: unknown; after: unknown }
type Props = {
  showNotice: (message: string, error?: boolean) => void
  refreshToken?: number
  canRegisterResources?: boolean
}
const kinds: { id: Kind; name: string; description: string }[] = [
  { id: 'asset', name: '资产', description: '机器人、物体与环境的来源和文件清单' },
  { id: 'adaptation', name: '引擎适配', description: '资产对应的引擎版本与转换记录' },
  { id: 'scene', name: '场景', description: '对象布局、相机和随机化定义' },
  { id: 'task', name: '任务', description: '指令、控制方式与成功判据' },
  { id: 'instance', name: '实例', description: '固定任务版本、种子与初始状态' },
]
const kindName = (kind: Kind) => kinds.find((item) => item.id === kind)?.name || kind
const message = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const refOf = (item: Resource): Reference => ({
  kind: item.kind,
  resource_id: item.resource_id,
  version_id: item.version_id,
  content_sha256: item.content_sha256,
})
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
const splitTags = (value: string) => [
  ...new Set(
    value
      .split(/[,，]/)
      .map((item) => item.trim())
      .filter(Boolean),
  ),
]

function allResources(kind: Kind, signal: AbortSignal): Promise<Resource[]> {
  return loadAllResourcePages(async (page) => {
    signal.throwIfAborted()
    const result = await api<ResourcePage>(`/resources?kind=${kind}&page_size=100&page=${page}`, { signal })
    signal.throwIfAborted()
    return result
  })
}

function ResourceForm({
  kind,
  base,
  prefill,
  onSave,
  onClose,
  busy: saving,
  refreshToken,
}: {
  kind: Kind
  base: Resource | null
  prefill?: Reference
  onSave: (content: Content, uploads: PendingFile[]) => Promise<void>
  onClose: () => void
  busy: boolean
  refreshToken: number
}) {
  const data: Record<string, unknown> =
    base?.data ||
    (prefill
      ? kind === 'scene'
        ? {
            objects: [
              {
                node_id: 'object_1',
                asset: prefill,
                adaptation: null,
                position: [0, 0, 0],
                quaternion: [1, 0, 0, 0],
                roles: [],
                parameters: {},
              },
            ],
          }
        : { asset: prefill }
      : {})
  const [name, setName] = useState(base?.name || '')
  const [description, setDescription] = useState(base?.description || '')
  const [tags, setTags] = useState(base?.tags.join(', ') || '')
  const [origin, setOrigin] = useState<Source['origin']>(base?.source.origin || 'custom')
  const [uri, setUri] = useState(base?.source.uri || '')
  const [upstream, setUpstream] = useState(base?.source.upstream_version || '')
  const [license, setLicense] = useState(base?.source.license || '')
  const [assetType, setAssetType] = useState(String(data.asset_type || 'object'))
  const [format, setFormat] = useState(String(data.format || 'primitive'))
  const [entrypoint, setEntrypoint] = useState(String(data.entrypoint || ''))
  const [units, setUnits] = useState(String(data.units || 'm'))
  const [frame, setFrame] = useState(String(data.coordinate_frame || 'right_handed_z_up'))
  const [files, setFiles] = useState(pretty(data.files || []))
  const [uploads, setUploads] = useState<PendingFile[]>([])
  const [hashing, setHashing] = useState(false)
  const [fileProgress, setFileProgress] = useState('')
  const busy = saving || hashing
  const [properties, setProperties] = useState(pretty(data.declared_properties || {}))
  const [engine, setEngine] = useState(String(data.engine || 'mujoco'))
  const [engineVersion, setEngineVersion] = useState(String(data.engine_version || ''))
  const [method, setMethod] = useState(String(data.method || 'native'))
  const [limitations, setLimitations] = useState(Array.isArray(data.limitations) ? data.limitations.join('\n') : '')
  const [options, setOptions] = useState<Resource[]>([])
  const [referenceId, setReferenceId] = useState(
    String(
      ((data.asset || data.scene || data.task || {}) &&
        ((data.asset || data.scene || data.task) as Reference | undefined)?.version_id) ||
        '',
    ),
  )
  const [objects, setObjects] = useState(pretty(data.objects || []))
  const [sceneSettings, setSceneSettings] = useState(
    pretty({
      cameras: data.cameras || [],
      lights: data.lights || [],
      physics: data.physics || {},
      randomization: data.randomization || [],
      constraints: data.constraints || [],
    }),
  )
  const [nodeName, setNodeName] = useState('object_1')
  const [instruction, setInstruction] = useState(String(data.instruction || ''))
  const [category, setCategory] = useState(String(data.category || 'manipulation'))
  const [template, setTemplate] = useState(String(data.template_id || ''))
  const [robotNode, setRobotNode] = useState(String(data.robot_node_id || ''))
  const [control, setControl] = useState(String(data.control_mode || 'joint_position'))
  const [observation, setObservation] = useState(String(data.observation_mode || 'state'))
  const [maxSteps, setMaxSteps] = useState(Number(data.max_steps || 120))
  const [rules, setRules] = useState(
    pretty({
      initialization: data.initialization || { mode: 'fixed', parameters: {} },
      success: data.success || { rule: 'task_success', parameters: {} },
      failure: data.failure || null,
      termination: data.termination || { rule: 'time_limit', parameters: {} },
      reward: data.reward || null,
    }),
  )
  const [seed, setSeed] = useState(Number(data.seed ?? 42))
  const [sampling, setSampling] = useState(String(data.sampling_method || 'fixed'))
  const [initialState, setInitialState] = useState(
    pretty(
      data.initial_state || {
        object_poses: { object_1: { position: [0, 0, 0], quaternion: [1, 0, 0, 0] } },
        joint_positions: {},
      },
    ),
  )
  const [instanceOptions, setInstanceOptions] = useState(
    pretty({
      sampled_parameters: data.sampled_parameters || {},
      static_configuration: data.static_configuration || {},
    }),
  )
  const [loading, setLoading] = useState(kind !== 'asset')
  const [optionsError, setOptionsError] = useState('')
  const [optionsRevision, setOptionsRevision] = useState(0)
  const [error, setError] = useState('')
  const requiredKind: Kind = kind === 'task' ? 'scene' : kind === 'instance' ? 'task' : 'asset'
  const hasReference = !!(data.asset || data.scene || data.task)
  const receiveOptions = useEffectEvent((items: Resource[]) => {
    setOptions((previous) => {
      // Listings contain only latest versions. Keep the chosen immutable version;
      // saving still validates its exact identity and existence on the server.
      const selected = previous.find((item) => item.version_id === referenceId)
      return selected && !items.some((item) => item.version_id === selected.version_id) ? [...items, selected] : items
    })
    setReferenceId((current) => current || (!hasReference && items.length ? items[0].version_id : ''))
  })
  useEffect(() => {
    if (kind === 'asset') return
    const controller = new AbortController()
    setLoading(true)
    setOptionsError('')
    void allResources(requiredKind, controller.signal)
      .then((items) => {
        if (!controller.signal.aborted) receiveOptions(items)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setOptionsError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [kind, requiredKind, optionsRevision, refreshToken])
  const reference = (): Reference => {
    const selected = options.find((item) => item.version_id === referenceId)
    if (selected) return refOf(selected)
    const existing = (data.asset || data.scene || data.task) as Reference | undefined
    if (existing?.version_id === referenceId) return existing
    throw new Error(`请先登记并选择${kindName(requiredKind)}版本`)
  }
  const parse = (raw: string, label: string, array = false): Record<string, unknown> | unknown[] => {
    let value: unknown
    try {
      value = JSON.parse(raw)
    } catch {
      throw new Error(`${label}不是有效 JSON，请检查括号和逗号`)
    }
    if (array ? !Array.isArray(value) : !value || typeof value !== 'object' || Array.isArray(value))
      throw new Error(`${label}需要 JSON ${array ? '数组 []' : '对象 {}'}`)
    return value as Record<string, unknown> | unknown[]
  }
  const chooseFiles = async (selectedFiles: File[]) => {
    setHashing(true)
    setError('')
    try {
      const selected = await readResourceFiles(selectedFiles, setFileProgress)
      // Preserve other declarations when replacing only part of an existing version.
      const existing = parse(files, '文件清单', true) as FileDeclaration[]
      if (
        existing.some(
          (item) =>
            !item ||
            typeof item.path !== 'string' ||
            typeof item.sha256 !== 'string' ||
            !Number.isSafeInteger(item.size_bytes) ||
            item.size_bytes < 0,
        )
      )
        throw new Error('请先修正手动文件声明，每项需有 path、size_bytes 和 sha256')
      const replaced = new Set(selected.map((item) => item.path))
      const declarations = [
        ...existing.filter((item) => !replaced.has(item.path)),
        ...selected.map(({ path, size_bytes, sha256 }) => ({ path, size_bytes, sha256 })),
      ]
      if (
        declarations.length > 512 ||
        declarations.reduce((sum, item) => sum + item.size_bytes, 0) > 1024 * 1024 * 1024
      )
        throw new Error('合并后的文件清单不能超过 512 个文件或 1 GiB')
      setFiles(pretty(declarations))
      setUploads((previous) => [...previous.filter((item) => !replaced.has(item.path)), ...selected])
      if (!entrypoint) {
        const likely = selected.find((item) => /\.(urdf|xml|glb)$/i.test(item.path)) || selected[0]
        setEntrypoint(likely.path)
        const extension = likely.path.toLowerCase().split('.').at(-1)
        if (kind === 'asset' && format === 'primitive')
          setFormat(
            extension === 'urdf' ? 'urdf' : extension === 'xml' ? 'mjcf' : extension === 'glb' ? 'glb' : 'other',
          )
      }
    } catch (err) {
      setError(message(err))
    } finally {
      setHashing(false)
      setFileProgress('')
    }
  }
  let declaredFiles: FileDeclaration[] = []
  try {
    const parsed = JSON.parse(files)
    if (Array.isArray(parsed)) declaredFiles = parsed.filter((item) => item && typeof item.path === 'string')
  } catch {
    /* The submit handler reports malformed declarations. */
  }
  const addSceneObject = () => {
    try {
      if (!nodeName.trim()) throw new Error('请填写对象节点 ID')
      const current = parse(objects, '场景对象', true) as { node_id?: string }[]
      if (current.some((item) => item.node_id === nodeName.trim())) throw new Error('节点 ID 已存在，请换一个名称')
      setObjects(
        pretty([
          ...current,
          {
            node_id: nodeName.trim(),
            asset: reference(),
            adaptation: null,
            position: [0, 0, 0],
            quaternion: [1, 0, 0, 0],
            roles: [],
            parameters: {},
          },
        ]),
      )
      setNodeName(`object_${current.length + 2}`)
      setError('')
    } catch (err) {
      setError(message(err))
    }
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    setError('')
    try {
      let next: Record<string, unknown>
      if (kind === 'asset')
        next = {
          asset_type: assetType,
          format,
          entrypoint: entrypoint.trim() || null,
          files: parse(files, '文件清单', true),
          units,
          coordinate_frame: frame,
          declared_properties: parse(properties, '物理属性'),
        }
      else if (kind === 'adaptation')
        next = {
          asset: reference(),
          engine,
          engine_version: engineVersion.trim(),
          method,
          entrypoint: entrypoint.trim() || null,
          files: parse(files, '文件清单', true),
          limitations: limitations
            .split('\n')
            .map((value) => value.trim())
            .filter(Boolean),
        }
      else if (kind === 'scene')
        next = { objects: parse(objects, '场景对象', true), ...parse(sceneSettings, '场景设置') }
      else if (kind === 'task')
        next = {
          scene: reference(),
          instruction: instruction.trim(),
          category,
          template_id: template.trim(),
          robot_node_id: robotNode.trim() || null,
          control_mode: control,
          observation_mode: observation,
          max_steps: maxSteps,
          ...parse(rules, '任务判据'),
        }
      else
        next = {
          task: reference(),
          seed,
          sampling_method: sampling,
          initial_state: parse(initialState, '初始状态'),
          ...parse(instanceOptions, '实例参数'),
        }
      for (const upload of uploads) {
        const declaration = (next.files as FileDeclaration[]).find((item) => item.path === upload.path)
        if (!declaration || declaration.sha256 !== upload.sha256 || declaration.size_bytes !== upload.size_bytes)
          throw new Error(`${upload.path} 的声明已修改，请重新选择实际文件或取消本次上传`)
      }
      await onSave(
        {
          kind,
          name: name.trim(),
          description: description.trim(),
          tags: splitTags(tags),
          source: {
            origin,
            uri: uri.trim() || null,
            upstream_version: upstream.trim() || null,
            license: license.trim() || null,
          },
          data: next,
          derived_from: base?.derived_from || null,
        },
        uploads,
      )
    } catch (err) {
      setError(message(err))
    }
  }
  const refSelect = (
    <label>
      固定引用的{kindName(requiredKind)}版本
      <select
        required
        disabled={loading || busy}
        value={referenceId}
        onChange={(event) => setReferenceId(event.target.value)}
      >
        <option value="">请选择已登记的版本</option>
        {!options.some((item) => item.version_id === referenceId) && referenceId && (
          <option value={referenceId}>原引用版本：{referenceId}</option>
        )}
        {options.map((item) => (
          <option key={item.version_id} value={item.version_id}>
            {item.name} / v{item.revision} / {item.version_id}
          </option>
        ))}
      </select>
      <small>保存后固定版本与摘要；新版资源不会自动替换此引用。</small>
    </label>
  )
  return (
    <section
      className="registry-panel registry-form-card"
      aria-label={`${base ? '登记新版本' : '创建'}${kindName(kind)}`}
    >
      <div className="registry-panel-header">
        <h3>{base ? `登记「${base.name}」的新版本` : `登记${kindName(kind)}`}</h3>
        <button type="button" className="text-button" onClick={onClose} disabled={busy} aria-label="关闭登记表单">
          <X size={16} />
        </button>
      </div>
      <div className="registry-panel-body">
        <p className="registry-section-note">
          保存配置和来源信息。资产与引擎适配可同时上传实际文件，保存后在固定版本详情中检查与读回；上传不会自动执行引擎。
        </p>
        {base?.source.origin === 'official' && (
          <p className="registry-notice">修改官方来源声明会创建独立自定义派生资源，保留原版本。</p>
        )}
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        {optionsError && (
          <div className="registry-error" role="alert">
            <p>引用选项加载失败：{optionsError}</p>
            <button
              type="button"
              className="text-button"
              disabled={busy || loading}
              onClick={() => setOptionsRevision((value) => value + 1)}
            >
              重试加载引用选项
            </button>
          </div>
        )}
        {kind !== 'asset' && loading && <p role="status">正在读取引用选项…</p>}
        <form onSubmit={(event) => void submit(event)} className="registry-form">
          <label>
            名称
            <input
              required
              maxLength={200}
              value={name}
              onChange={(event) => setName(event.target.value)}
              disabled={busy}
            />
          </label>
          <label>
            标签（逗号分隔）
            <input
              value={tags}
              onChange={(event) => setTags(event.target.value)}
              disabled={busy}
              placeholder="例如 桌面, 夹取"
            />
          </label>
          <label className="registry-wide">
            说明
            <textarea value={description} onChange={(event) => setDescription(event.target.value)} disabled={busy} />
          </label>
          <label>
            来源声明
            <select
              value={origin}
              onChange={(event) => setOrigin(event.target.value as Source['origin'])}
              disabled={busy}
            >
              <option value="custom">自定义</option>
              <option value="official">声明官方来源（尚未核实）</option>
            </select>
          </label>
          <label>
            来源 URI
            <input
              value={uri}
              onChange={(event) => setUri(event.target.value)}
              disabled={busy}
              placeholder="https://… 或资产存储 URI"
            />
          </label>
          <label>
            上游版本 / revision
            <input value={upstream} onChange={(event) => setUpstream(event.target.value)} disabled={busy} />
          </label>
          <label>
            许可证
            <input
              value={license}
              onChange={(event) => setLicense(event.target.value)}
              disabled={busy}
              placeholder="例如 Apache-2.0"
            />
          </label>
          {kind === 'asset' && (
            <>
              <label>
                资产类型
                <select value={assetType} onChange={(event) => setAssetType(event.target.value)} disabled={busy}>
                  {Object.entries({
                    robot: '机器人',
                    gripper: '夹爪',
                    object: '物体',
                    furniture: '家具',
                    environment: '环境',
                    material: '材质',
                  }).map(([value, label]) => (
                    <option key={value} value={value}>
                      {label}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                格式
                <select value={format} onChange={(event) => setFormat(event.target.value)} disabled={busy}>
                  {['primitive', 'urdf', 'mjcf', 'glb', 'other'].map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </select>
              </label>
              <label>
                长度单位
                <input required value={units} onChange={(event) => setUnits(event.target.value)} disabled={busy} />
              </label>
              <label>
                坐标约定
                <input required value={frame} onChange={(event) => setFrame(event.target.value)} disabled={busy} />
              </label>
              <label className="registry-wide">
                声明的物理属性（JSON 对象）
                <textarea value={properties} onChange={(event) => setProperties(event.target.value)} disabled={busy} />
                <small>例如质量、碰撞或关节说明；这里只记录声明，不代表物理检查通过。</small>
              </label>
            </>
          )}
          {kind === 'adaptation' && (
            <>
              {refSelect}
              <label>
                引擎
                <select value={engine} onChange={(event) => setEngine(event.target.value)} disabled={busy}>
                  {['mujoco', 'isaacsim', 'sapien', 'other'].map((value) => (
                    <option key={value}>{value}</option>
                  ))}
                </select>
              </label>
              <label>
                引擎版本
                <input
                  required
                  value={engineVersion}
                  onChange={(event) => setEngineVersion(event.target.value)}
                  disabled={busy}
                  placeholder="填写目标引擎准确版本"
                />
              </label>
              <label>
                适配方式
                <select value={method} onChange={(event) => setMethod(event.target.value)} disabled={busy}>
                  <option value="native">原生</option>
                  <option value="converted">格式转换</option>
                </select>
              </label>
              <label className="registry-wide">
                已知限制（每行一项）
                <textarea
                  value={limitations}
                  onChange={(event) => setLimitations(event.target.value)}
                  disabled={busy}
                />
              </label>
            </>
          )}
          {(kind === 'asset' || kind === 'adaptation') && (
            <div className="registry-wide resource-upload-form">
              <h4>实际资源文件（可选）</h4>
              <p>
                选择后计算 SHA-256 并填写文件清单；保存版本后上传。文件夹以所选目录为根保留内部相对路径。单文件 ≤ 256
                MiB，版本总量 ≤ 1 GiB。
              </p>
              <ResourceFileInputs disabled={busy} onSelect={(selected) => void chooseFiles(selected)} />
              {fileProgress && <p role="status">{fileProgress}</p>}
              {uploads.length > 0 && (
                <div className="registry-actions">
                  <span>已选择 {uploads.length} 个待上传文件</span>
                  <button type="button" className="button secondary" disabled={busy} onClick={() => setUploads([])}>
                    取消本次上传选择
                  </button>
                  <small>取消后保留已填写的文件声明。</small>
                </div>
              )}
              <label>
                入口相对路径
                {declaredFiles.length ? (
                  <select
                    value={entrypoint}
                    onChange={(event) => setEntrypoint(event.target.value)}
                    disabled={busy}
                    required
                  >
                    <option value="">请选择入口文件</option>
                    {entrypoint && !declaredFiles.some((item) => item.path === entrypoint) && (
                      <option value={entrypoint}>{entrypoint}（未在清单中）</option>
                    )}
                    {declaredFiles.map((item) => (
                      <option key={item.path} value={item.path}>
                        {item.path}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    value={entrypoint}
                    onChange={(event) => setEntrypoint(event.target.value)}
                    disabled={busy}
                    placeholder="models/robot.xml"
                  />
                )}
                <small>新版本保留原入口；文件声明非空时必须选择清单中的入口。</small>
              </label>
              <details>
                <summary>手动文件声明（JSON，可仅登记元数据）</summary>
                <p>
                  每项包含
                  path、size_bytes、sha256。仅填写声明不会上传文件；已有文件按摘要复用，缺失文件可在保存后补传。
                </p>
                <label>
                  文件清单（JSON 数组）
                  <textarea value={files} onChange={(event) => setFiles(event.target.value)} disabled={busy} />
                </label>
              </details>
            </div>
          )}
          {kind === 'scene' && (
            <>
              {refSelect}
              <label>
                新对象节点 ID
                <input
                  value={nodeName}
                  onChange={(event) => setNodeName(event.target.value)}
                  disabled={busy}
                  placeholder="object_1"
                />
              </label>
              <div className="registry-wide registry-actions">
                <button
                  type="button"
                  className="button secondary"
                  disabled={busy || loading || !referenceId}
                  onClick={addSceneObject}
                >
                  <Plus size={16} />
                  将资产加入对象配置
                </button>
              </div>
              <label className="registry-wide">
                对象布局（JSON 数组）
                <textarea
                  rows={9}
                  value={objects}
                  onChange={(event) => setObjects(event.target.value)}
                  disabled={busy}
                />
                <small>
                  每个对象固定资产引用。position 使用米，quaternion 顺序为
                  [w,x,y,z]；可以修改位置、角色和已登记的适配引用。此处为配置表单。
                </small>
              </label>
              <label className="registry-wide">
                相机、灯光、物理与随机化（JSON 对象）
                <textarea
                  rows={8}
                  value={sceneSettings}
                  onChange={(event) => setSceneSettings(event.target.value)}
                  disabled={busy}
                />
                <small>
                  保留 cameras、lights、physics、randomization、constraints 字段。随机化项示例：
                  {'{"node_id":"object_1","parameter":"position.x","minimum":0,"maximum":0.2}'}。配置尚未在引擎中验证。
                </small>
              </label>
            </>
          )}
          {kind === 'task' && (
            <>
              {refSelect}
              <label>
                任务类别
                <input
                  required
                  value={category}
                  onChange={(event) => setCategory(event.target.value)}
                  disabled={busy}
                />
              </label>
              <label className="registry-wide">
                任务指令
                <textarea
                  required
                  value={instruction}
                  onChange={(event) => setInstruction(event.target.value)}
                  disabled={busy}
                />
              </label>
              <label>
                任务模板 ID
                <input
                  required
                  value={template}
                  onChange={(event) => setTemplate(event.target.value)}
                  disabled={busy}
                  placeholder="例如 portable_panda_push_cube_v1"
                />
                <small>声明模板名不代表模板已经接通执行器。</small>
              </label>
              <label>
                机器人节点 ID（可选）
                <input value={robotNode} onChange={(event) => setRobotNode(event.target.value)} disabled={busy} />
              </label>
              <label>
                控制模式
                <input required value={control} onChange={(event) => setControl(event.target.value)} disabled={busy} />
              </label>
              <label>
                观测模式
                <input
                  required
                  value={observation}
                  onChange={(event) => setObservation(event.target.value)}
                  disabled={busy}
                />
              </label>
              <label>
                最大步数
                <input
                  type="number"
                  min={1}
                  step={1}
                  required
                  value={maxSteps}
                  onChange={(event) => setMaxSteps(Number(event.target.value))}
                  disabled={busy}
                />
              </label>
              <label className="registry-wide">
                初始化、成功与终止判据（JSON 对象）
                <textarea rows={10} value={rules} onChange={(event) => setRules(event.target.value)} disabled={busy} />
                <small>
                  填写 initialization、success、failure、termination、reward。rule 是声明的判据标识，parameters
                  是其参数；保存不会执行判据。
                </small>
              </label>
            </>
          )}
          {kind === 'instance' && (
            <>
              {refSelect}
              <label>
                随机种子
                <input
                  type="number"
                  min={0}
                  max={2147483647}
                  step={1}
                  required
                  value={seed}
                  onChange={(event) => setSeed(Number(event.target.value))}
                  disabled={busy}
                />
              </label>
              <label>
                实例来源
                <select value={sampling} onChange={(event) => setSampling(event.target.value)} disabled={busy}>
                  <option value="fixed">固定配置</option>
                  <option value="seeded">按种子采样的结果</option>
                  <option value="saved_state">保存的初态</option>
                </select>
              </label>
              <label className="registry-wide">
                初始状态（JSON 对象）
                <textarea
                  rows={8}
                  value={initialState}
                  onChange={(event) => setInitialState(event.target.value)}
                  disabled={busy}
                />
                <small>
                  object_poses / joint_positions 至少填写一项。节点 ID
                  应对应所引用任务的场景；示例坐标只用于说明格式，请替换为实际初态。此处不会自动采样。
                </small>
              </label>
              <label className="registry-wide">
                采样参数与静态配置（JSON 对象）
                <textarea
                  rows={4}
                  value={instanceOptions}
                  onChange={(event) => setInstanceOptions(event.target.value)}
                  disabled={busy}
                />
              </label>
            </>
          )}
          {loading && (
            <p className="registry-wide" role="status">
              正在加载可引用版本…
            </p>
          )}
          <div className="registry-actions registry-wide registry-form-actions">
            <button type="submit" className="button primary" disabled={busy || loading}>
              {busy ? <LoaderCircle size={16} className="spin" /> : <Plus size={16} />}保存{base ? '新版本' : '登记'}
            </button>
            <button type="button" className="button secondary" onClick={onClose} disabled={busy}>
              取消
            </button>
          </div>
        </form>
      </div>
    </section>
  )
}

const libraryViews: Record<Kind, string> = {
  asset: 'assets',
  adaptation: 'adaptations',
  scene: 'scenes',
  task: 'tasks',
  instance: 'instances',
}
const viewKinds = Object.fromEntries(Object.entries(libraryViews).map(([kind, view]) => [view, kind])) as Record<
  string,
  Kind
>
const panelNames: Record<string, string> = {
  overview: '概览',
  relations: '关联资源',
  preview: '文件与预览',
  configure: '配置',
  validate: '检查与试运行',
  evaluate: '模型评测',
  versions: '版本与导出',
}
const panels: Record<Kind, string[]> = {
  asset: ['overview', 'relations', 'preview', 'versions'],
  adaptation: ['overview', 'relations', 'preview', 'versions'],
  scene: ['overview', 'relations', 'configure', 'validate', 'versions'],
  task: ['overview', 'relations', 'configure', 'validate', 'versions'],
  instance: ['overview', 'relations', 'validate', 'evaluate', 'versions'],
}
type FormState = {
  id: string
  prefill?: Reference
  kind: Kind
  base: Resource | null
  expected: string
  view: string
  resource?: string
  version?: string
  digest?: string
  panel?: string
}

export default function ResourceCenter({ showNotice, refreshToken = 0, canRegisterResources = true }: Props) {
  const route = useWorkspaceRoute()
  const view = route.section === 'resources' ? route.view : 'assets'
  const kind = viewKinds[view] || 'asset'
  const selectedId = route.params.get('resource') || ''
  const versionId = route.params.get('version') || ''
  const digest = route.params.get('digest') || ''
  const detail = !!viewKinds[view] && !!selectedId
  const newScene = view === 'scenes' && !detail && route.params.get('start') === 'new'
  const listing = !!viewKinds[view] && !detail && !newScene && route.params.get('start') !== 'template'
  const panel = panels[kind].includes(route.params.get('panel') || '') ? route.params.get('panel')! : 'overview'
  const [query, setQuery] = useState(''),
    [tag, setTag] = useState('')
  const [origin, setOrigin] = useState('')
  const [inspectedKey, setInspectedKey] = useState('')
  const cardTrigger = useRef<HTMLElement | null>(null)
  const [assetType, setAssetType] = useState<AssetType | ''>('')
  const [filters, setFilters] = useState({ query: '', tag: '' }),
    [page, setPage] = useState(1)
  const [list, setList] = useState<ResourcePage | null>(null),
    [versions, setVersions] = useState<Resource[]>([])
  const [references, setReferences] = useState<Usage[]>([]),
    [externalReferences, setExternalReferences] = useState<ExternalUsage[]>([])
  const [protectionLoaded, setProtectionLoaded] = useState(false)
  const [loading, setLoading] = useState(false),
    [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState(''),
    [detailError, setDetailError] = useState(''),
    [busy, setBusy] = useState(false)
  const [transferProgress, setTransferProgress] = useState(''),
    [transferNotice, setTransferNotice] = useState('')
  const [revision, setRevision] = useState(0),
    [capabilityRevision, setCapabilityRevision] = useState(0)
  const [capabilityPage, setCapabilityPage] = useState<Record<string, AssetCapabilitySummary>>({})
  const [capabilityLoading, setCapabilityLoading] = useState(false),
    [capabilityError, setCapabilityError] = useState('')
  const [capabilityDetail, setCapabilityDetail] = useState<AssetCapabilitySummary | null>(null)
  const [capabilityDetailLoading, setCapabilityDetailLoading] = useState(false),
    [capabilityDetailError, setCapabilityDetailError] = useState('')
  const [form, setForm] = useState<FormState | null>(null)
  const [copyName, setCopyName] = useState(''),
    [compareId, setCompareId] = useState(''),
    [comparison, setComparison] = useState<Change[] | null>(null),
    [deleteName, setDeleteName] = useState('')
  const [importValue, setImportValue] = useState<unknown>(null),
    [importName, setImportName] = useState('')
  const [executionTask, setExecutionTask] = useState<Resource | null>(null),
    [executionError, setExecutionError] = useState('')
  const [sceneDirty, setSceneDirty] = useState(false)
  const [sceneCheckIssue, setSceneCheckIssue] = useState<{ version: string; issue: SceneIssue } | null>(null)
  const formRef = useRef<HTMLDivElement>(null)
  const approvedNavigation = useRef(false)
  const selected = detail
    ? versions.find(
        (item) =>
          item.resource_id === selectedId &&
          item.version_id === versionId &&
          item.kind === kind &&
          (!digest || item.content_sha256 === digest),
      ) || null
    : null
  const inspected =
    listing && kind === 'asset' ? list?.items.find((item) => capabilityKey(item) === inspectedKey) : null
  const selectedCapabilityKey =
    selected && (selected.kind === 'asset' || selected.kind === 'adaptation') ? capabilityKey(selected) : ''
  const selectedResourceId = selected?.resource_id || '',
    selectedVersionId = selected?.version_id || ''
  const selectedCapability =
    capabilityDetail && selectedCapabilityKey === capabilityKey(capabilityDetail.resource) ? capabilityDetail : null
  const visibleForm =
    !!form &&
    form.view === view &&
    (form.resource || '') === selectedId &&
    (form.version || '') === versionId &&
    (form.panel || 'overview') === panel
  const reload = useCallback(() => setRevision((value) => value + 1), [])
  const reloadCapabilities = useCallback(() => setCapabilityRevision((value) => value + 1), [])
  const onAssetBusy = useCallback(
    (value: boolean) => {
      setBusy(value)
      if (!value) reloadCapabilities()
    },
    [reloadCapabilities],
  )
  const go = (nextView: string, params?: Record<string, string | undefined>) => {
    if (busy) return
    navigateWorkspace('resources', nextView, params)
  }
  const openReference = (reference: Reference, nextPanel = 'overview', extra?: Record<string, string>) =>
    go(libraryViews[reference.kind], {
      resource: reference.resource_id,
      version: reference.version_id,
      digest: reference.content_sha256,
      panel: nextPanel,
      ...extra,
    })
  const choose = (item: Resource) => {
    setComparison(null)
    setCompareId('')
    setDeleteName('')
    setCopyName(`${item.name}，副本`)
    openReference(refOf(item))
  }
  const selectNativeResource = (item: Resource, nextPanel = 'overview') => {
    approvedNavigation.current = true
    setForm(null)
    setSceneDirty(false)
    navigateWorkspace('resources', libraryViews[item.kind], {
      resource: item.resource_id,
      version: item.version_id,
      digest: item.content_sha256,
      panel: nextPanel,
    })
    reload()
  }
  const openTrial = (id: string, composed = false) =>
    go('trials', { trial: id, type: composed ? 'composed' : 'portable' })
  const addAssetToScene = (asset: Resource, scene?: Resource) => {
    const params = { addAsset: asset.resource_id, addVersion: asset.version_id, addDigest: asset.content_sha256 }
    if (scene) openReference(refOf(scene), 'configure', params)
    else go('scenes', { start: 'new', ...params })
  }
  const startAdaptation = (asset: Resource) => {
    if (form && !window.confirm('已有未提交登记表单。新建会丢弃原草稿，是否继续？')) return
    setForm({
      id: crypto.randomUUID(),
      kind: 'adaptation',
      base: null,
      prefill: refOf(asset),
      expected: '',
      view: libraryViews.adaptation,
      panel: 'overview',
    })
    go(libraryViews.adaptation)
  }
  const openForm = (base: Resource | null) => {
    if (form && !window.confirm('已有未提交的登记表单。改为新的表单会丢弃该草稿，是否继续？')) return
    setForm({
      id: crypto.randomUUID(),
      kind,
      base,
      expected: base
        ? versions.reduce((latest, item) => (item.revision > latest.revision ? item : latest), base).version_id
        : '',
      view,
      resource: selectedId || undefined,
      version: versionId || undefined,
      digest: digest || undefined,
      panel,
    })
    window.setTimeout(() => formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 30)
  }
  useEffect(
    () =>
      registerWorkspaceGuard((nextHash) => {
        if (approvedNavigation.current) {
          approvedNavigation.current = false
          return true
        }
        if (busy) return false
        const leavingResources = !nextHash.startsWith('#/resources/')
        if (!sceneDirty && (!form || !leavingResources)) return true
        return window.confirm(
          sceneDirty
            ? '场景或任务配置有未保存修改。离开会放弃这些修改，是否继续？'
            : '登记表单尚未提交。离开资源工作区会放弃草稿，是否继续？',
        )
      }),
    [sceneDirty, form, busy],
  )
  useEffect(() => {
    const unload = (event: BeforeUnloadEvent) => {
      if (sceneDirty || form || busy) {
        event.preventDefault()
        event.returnValue = ''
      }
    }
    window.addEventListener('beforeunload', unload)
    return () => window.removeEventListener('beforeunload', unload)
  }, [sceneDirty, form, busy])
  useEffect(() => {
    setPage(1)
    setQuery('')
    setTag('')
    setAssetType('')
    setOrigin('')
    setInspectedKey('')
    setFilters({ query: '', tag: '' })
  }, [kind])
  useEffect(() => {
    if (!listing) {
      setList(null)
      setLoading(false)
      return
    }
    const controller = new AbortController()
    setLoading(true)
    setError('')
    setList(null)
    const params = new URLSearchParams({
      kind,
      query: filters.query,
      tag: filters.tag,
      page: String(page),
      page_size: '20',
    })
    if (kind === 'asset' && origin) params.set('origin', origin)
    if (kind === 'asset' && assetType) params.set('asset_type', assetType)
    void api<ResourcePage>(`/resources?${params}`, { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return
        if (page > 1 && !value.items.length && value.total_pages < page) {
          setPage(Math.max(1, value.total_pages))
          return
        }
        setList(value)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [listing, kind, assetType, origin, filters, page, revision, refreshToken])
  useEffect(() => {
    const controller = new AbortController()
    setCapabilityPage({})
    setCapabilityError('')
    if (!listing || loading || !list?.items.length || !['asset', 'adaptation'].includes(kind)) {
      setCapabilityLoading(false)
      return
    }
    setCapabilityLoading(true)
    void api<AssetCapabilityPage>('/asset-capabilities/summaries', {
      method: 'POST',
      body: pretty({ references: list.items.map(refOf) }),
      signal: controller.signal,
    })
      .then((result) => {
        if (controller.signal.aborted) return
        const next = Object.fromEntries(result.items.map((item) => [capabilityKey(item.resource), item]))
        if (list.items.some((item) => !next[capabilityKey(item)]))
          throw new Error('能力摘要未返回全部固定版本，请重试本页')
        setCapabilityPage(next)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setCapabilityError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setCapabilityLoading(false)
      })
    return () => controller.abort()
  }, [listing, list, loading, kind, capabilityRevision])
  useEffect(() => {
    const controller = new AbortController()
    setCapabilityDetail(null)
    setCapabilityDetailError('')
    if (!selectedCapabilityKey || panel !== 'overview') {
      setCapabilityDetailLoading(false)
      return
    }
    setCapabilityDetailLoading(true)
    void api<AssetCapabilitySummary>(
      `/asset-capabilities/${encodeURIComponent(selectedResourceId)}/versions/${encodeURIComponent(selectedVersionId)}`,
      { signal: controller.signal },
    )
      .then((result) => {
        if (controller.signal.aborted) return
        if (capabilityKey(result.resource) !== selectedCapabilityKey) throw new Error('能力摘要与所选版本身份不一致')
        setCapabilityDetail(result)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setCapabilityDetailError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setCapabilityDetailLoading(false)
      })
    return () => controller.abort()
  }, [selectedCapabilityKey, selectedResourceId, selectedVersionId, panel, capabilityRevision, revision, refreshToken])
  const pinVersion = useEffectEvent((exact: Resource) =>
    navigateWorkspace(
      'resources',
      view,
      {
        ...Object.fromEntries(route.params),
        resource: exact.resource_id,
        version: exact.version_id,
        digest: exact.content_sha256,
        panel,
      },
      true,
    ),
  )
  useEffect(() => {
    setVersions([])
    setDetailError('')
    setComparison(null)
    setCompareId('')
    setDeleteName('')
    if (!detail) {
      setDetailLoading(false)
      return
    }
    const controller = new AbortController()
    setDetailLoading(true)
    void api<{ items: Resource[] }>(`/resources/${encodeURIComponent(selectedId)}/versions`, {
      signal: controller.signal,
    })
      .then((value) => {
        if (controller.signal.aborted) return
        const exact = versionId ? value.items.find((item) => item.version_id === versionId) : value.items[0]
        if (
          !exact ||
          exact.kind !== kind ||
          exact.resource_id !== selectedId ||
          (digest && exact.content_sha256 !== digest)
        )
          throw new Error('指定资源版本不存在或内容摘要不匹配；未替换为其他版本。')
        setVersions(value.items)
        setCopyName(`${exact.name}，副本`)
        if (!versionId) pinVersion(exact)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setDetailError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setDetailLoading(false)
      })
    return () => controller.abort()
  }, [detail, selectedId, versionId, digest, kind, revision, refreshToken])
  useEffect(() => {
    setProtectionLoaded(false)
    setReferences([])
    setExternalReferences([])
    if (!detail || panel !== 'versions') return
    const controller = new AbortController()
    // Whole-resource deletion must remain protected by references to ALL versions.
    void api<{ items: Usage[]; external_items: ExternalUsage[] }>(
      `/resources/${encodeURIComponent(selectedId)}/references`,
      { signal: controller.signal },
    )
      .then((value) => {
        if (!controller.signal.aborted) {
          setReferences(value.items)
          setExternalReferences(value.external_items || [])
          setProtectionLoaded(true)
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) setDetailError(message(err))
      })
    return () => controller.abort()
  }, [detail, selectedId, panel, revision, refreshToken])
  useEffect(() => {
    setExecutionTask(null)
    setExecutionError('')
    if (!selected || panel !== 'validate') return
    if (selected.kind === 'task') {
      setExecutionTask(selected)
      return
    }
    if (selected.kind !== 'instance') return
    const reference = selected.data.task as Reference
    const controller = new AbortController()
    void api<Resource>(
      `/resources/${encodeURIComponent(reference.resource_id)}/versions/${encodeURIComponent(reference.version_id)}`,
      { signal: controller.signal },
    )
      .then((value) => {
        if (!sameReference(value, reference)) throw new Error('固定任务身份不匹配')
        if (!controller.signal.aborted) setExecutionTask(value)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setExecutionError(message(err))
      })
    return () => controller.abort()
  }, [selected, panel])
  const save = async (content: Content, uploads: PendingFile[]) => {
    if (!form) return
    setBusy(true)
    setTransferNotice('')
    try {
      const result = await api<Resource>(
        form.base ? `/resources/${encodeURIComponent(form.base.resource_id)}/versions` : '/resources',
        { method: 'POST', body: pretty(form.base ? { expected_version_id: form.expected, content } : content) },
      )
      if (uploads.length) {
        const uploaded = await uploadResourceFiles(refOf(result), uploads, setTransferProgress)
        if (uploaded.failures.length) {
          const note = `v${result.revision} 已保存，已上传 ${uploaded.uploaded} 个文件，${uploaded.failures.length} 个失败。可在此版本文件页补传，无需再次登记。${uploaded.failures.join('；')}`
          setTransferNotice(note)
          showNotice(note, true)
        } else showNotice(`已登记 v${result.revision} 并上传 ${uploaded.uploaded} 个文件`)
      } else showNotice('已保存固定资源版本')
      selectNativeResource(result)
    } finally {
      setBusy(false)
      setTransferProgress('')
    }
  }
  const act = async (action: () => Promise<void>) => {
    setBusy(true)
    setDetailError('')
    try {
      await action()
    } catch (err) {
      setDetailError(message(err))
      showNotice(message(err), true)
    } finally {
      setBusy(false)
    }
  }
  const exportBundle = async () => {
    if (!selected) return
    const value = await api<unknown>(
      `/resources/${encodeURIComponent(selected.resource_id)}/export?version_id=${encodeURIComponent(selected.version_id)}`,
    )
    const url = URL.createObjectURL(new Blob([pretty(value)], { type: 'application/json' }))
    const link = document.createElement('a')
    link.href = url
    link.download = `${selected.kind}-${selected.resource_id}-v${selected.revision}.metadata.json`
    link.click()
    window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    showNotice('已导出元数据依赖包，包内不包含资源文件')
  }
  const readImport = async (file?: File) => {
    setImportValue(null)
    setImportName('')
    setError('')
    if (!file) return
    try {
      if (file.size > 2 * 1024 * 1024) throw new Error('元数据包需小于 2 MiB')
      const parsed: unknown = JSON.parse(await file.text())
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('请选择 JSON 元数据包对象')
      setImportValue(parsed)
      setImportName(file.name)
    } catch (err) {
      setError(`导入文件无效：${message(err)}`)
    }
  }
  const nativeProps = {
    busy,
    onBusy: setBusy,
    onCreated: selectNativeResource,
    onTrial: (id: string) => {
      approvedNavigation.current = true
      navigateWorkspace('resources', 'trials', { trial: id, type: 'portable' })
      reload()
    },
    showNotice,
  }
  const composedProps = {
    busy,
    onBusy: setBusy,
    onSaved: selectNativeResource,
    onChanged: reload,
    showNotice,
    revision: revision + refreshToken,
    onTrial: (id: string) => {
      approvedNavigation.current = true
      navigateWorkspace('resources', 'trials', { trial: id, type: 'composed' })
    },
  }
  if (isSceneEditorRoute(route)) {
    const asset = route.params.get('addAsset'),
      version = route.params.get('addVersion'),
      sha = route.params.get('addDigest')
    const initialAsset: Reference | undefined =
      asset && version && sha
        ? { kind: 'asset', resource_id: asset, version_id: version, content_sha256: sha }
        : undefined
    const back = () => go('scenes')
    if ((newScene && !canRegisterResources) || ((asset || version || sha) && !initialAsset) || (!newScene && !selected))
      return (
        <section className="resource-editor-message">
          <button className="text-button" onClick={back}>
            ← 返回场景库
          </button>
          {detailError ? (
            <p role="alert">{detailError}</p>
          ) : newScene && !canRegisterResources ? (
            <p>当前项目未开放新资源登记。</p>
          ) : (asset || version || sha) && !initialAsset ? (
            <p role="alert">资产的固定引用不完整。</p>
          ) : (
            <p role="status">正在读取场景版本…</p>
          )}
        </section>
      )
    return (
      <Suspense fallback={<p role="status">正在准备场景编辑器…</p>}>
        <SceneEditor
          key={[selected?.version_id || 'new', asset, version, sha].join('/')}
          resource={selected}
          initialAsset={initialAsset}
          expectedVersionId={versions[0]?.version_id || ''}
          busy={busy}
          onBusy={setBusy}
          onBack={back}
          onSaved={(item) => selectNativeResource(item, 'configure')}
          rejection={sceneCheckIssue?.version === selected?.version_id ? sceneCheckIssue?.issue : undefined}
          onCheckIssue={(item, issue) => setSceneCheckIssue(issue ? { version: item.version_id, issue } : null)}
          showNotice={showNotice}
          onDirtyChange={setSceneDirty}
          onOpenReference={openReference}
          onDetails={selected ? () => openReference(refOf(selected)) : undefined}
          onTask={selected ? () => openReference(refOf(selected), 'configure', { action: 'create-task' }) : undefined}
        />
      </Suspense>
    )
  }
  if (view === 'benchmarks')
    return (
      <Suspense fallback={<p role="status">正在加载 Benchmark 资源…</p>}>
        <BenchmarkResourceBrowser refreshToken={refreshToken} showNotice={showNotice} />
      </Suspense>
    )
  return (
    <div className="registry-center resource-workspace">
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      {transferNotice && (
        <p className="registry-error" role="alert">
          {transferNotice}
        </p>
      )}
      {transferProgress && <p role="status">{transferProgress}</p>}
      {form && !visibleForm && (
        <p className="registry-notice">
          保留了一份未提交的{kindName(form.kind)}登记表单。
          <button
            className="text-button"
            disabled={busy}
            onClick={() =>
              go(form.view, { resource: form.resource, version: form.version, digest: form.digest, panel: form.panel })
            }
          >
            返回草稿
          </button>
        </p>
      )}
      <div ref={formRef} hidden={!visibleForm}>
        {form && (
          <ResourceForm
            key={form.id}
            kind={form.kind}
            base={form.base}
            prefill={form.prefill}
            busy={busy}
            refreshToken={refreshToken}
            onClose={() => setForm(null)}
            onSave={save}
          />
        )}
      </div>
      {['tasks', 'instances', 'trials'].includes(view) && !detail && (
        <nav className="resource-detail-tabs" aria-label="任务与实例视图">
          {[
            ['tasks', '任务定义'],
            ['instances', '固定实例'],
            ['trials', '试运行记录'],
          ].map(([id, label]) => (
            <button key={id} aria-current={view === id ? 'page' : undefined} onClick={() => go(id)}>
              {label}
            </button>
          ))}
        </nav>
      )}
      {view === 'tasks' && route.params.get('start') === 'template' && (
        <>
          <button className="text-button" disabled={busy} onClick={() => go('tasks')}>
            ← 返回任务库
          </button>
          <NativeResourceWorkbench selected={null} mode="template" {...nativeProps} />
        </>
      )}
      {listing && (
        <>
          <section className="registry-panel" aria-label={`${kindName(kind)}列表`}>
            <h3 className="sr-only">{kindName(kind)}库</h3>
            <div className="registry-panel-header resource-library-header">
              <form
                className="resource-library-filters"
                onSubmit={(event) => {
                  event.preventDefault()
                  if (!busy) {
                    setFilters({ query, tag })
                    setPage(1)
                  }
                }}
              >
                <input
                  aria-label="搜索名称与说明"
                  placeholder="搜索名称与说明"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  disabled={busy}
                />
                <input
                  aria-label="标签"
                  placeholder="标签"
                  value={tag}
                  onChange={(event) => setTag(event.target.value)}
                  disabled={busy}
                />
                {kind === 'asset' && (
                  <>
                    <select
                      aria-label="筛选资产来源"
                      disabled={busy}
                      value={origin}
                      onChange={(event) => {
                        setOrigin(event.target.value)
                        setPage(1)
                      }}
                    >
                      <option value="">全部来源</option>
                      <option value="custom">自定义来源</option>
                      <option value="official">官方来源</option>
                    </select>
                    <select
                      aria-label="筛选资产类型"
                      value={assetType}
                      disabled={busy}
                      onChange={(event) => {
                        setAssetType(event.target.value as AssetType | '')
                        setPage(1)
                      }}
                    >
                      <option value="">全部类型</option>
                      {Object.entries(assetTypes).map(([value, label]) => (
                        <option key={value} value={value}>
                          {label}
                        </option>
                      ))}
                    </select>
                  </>
                )}
                <button className="button secondary" disabled={busy}>
                  查询
                </button>
              </form>
              <div className="registry-actions">
                {kind === 'task' && (
                  <button
                    className="button secondary"
                    disabled={busy}
                    onClick={() => go('tasks', { start: 'template' })}
                  >
                    从模板开始
                  </button>
                )}
                <button
                  className={kind === 'asset' || kind === 'scene' ? 'button primary' : 'button secondary'}
                  disabled={busy || !canRegisterResources}
                  onClick={() => (kind === 'scene' ? go('scenes', { start: 'new' }) : openForm(null))}
                >
                  <Plus size={16} />
                  {kind === 'asset'
                    ? '添加资产'
                    : kind === 'scene'
                      ? '新建场景'
                      : ['task', 'instance'].includes(kind)
                        ? '登记元数据'
                        : `登记${kindName(kind)}`}
                </button>
                {!canRegisterResources && <small>当前受邀项目未开放新资源登记。</small>}
                {kind === 'task' && (
                  <button className="button primary" disabled={busy} onClick={() => go('scenes')}>
                    选择场景创建任务
                  </button>
                )}
                {kind === 'instance' && (
                  <button className="button primary" disabled={busy} onClick={() => go('tasks')}>
                    选择任务采样实例
                  </button>
                )}
              </div>
            </div>
            {loading ? (
              <p className="registry-loading" role="status">
                正在加载…
              </p>
            ) : list?.items.length ? (
              <>
                {capabilityError && (
                  <p className="registry-error" role="alert">
                    {capabilityError}
                    <button className="text-button" onClick={reloadCapabilities}>
                      重试能力摘要
                    </button>
                  </p>
                )}
                {kind === 'scene' ? (
                  <SceneLibrary
                    items={list.items}
                    onEdit={(item) => openReference(refOf(item), 'configure')}
                    onDetails={choose}
                  />
                ) : (
                  <div className={inspected ? 'asset-library-layout with-drawer' : 'asset-library-layout'}>
                    <div className={['asset', 'adaptation'].includes(kind) ? 'asset-capability-list' : 'registry-list'}>
                      {list.items.map((item) =>
                        item.kind === 'asset' || item.kind === 'adaptation' ? (
                          <AssetCapabilityCard
                            key={capabilityKey(item)}
                            resource={item}
                            summary={capabilityPage[capabilityKey(item)] || null}
                            loading={capabilityLoading}
                            error={capabilityError}
                            selected={item.kind === 'asset' && inspectedKey === capabilityKey(item)}
                            busy={busy}
                            onSelect={() => {
                              if (item.kind !== 'asset') return choose(item)
                              cardTrigger.current = document.activeElement as HTMLElement
                              setInspectedKey(capabilityKey(item))
                            }}
                            onRetry={reloadCapabilities}
                            onOpenReference={openReference}
                          />
                        ) : (
                          <button
                            key={item.resource_id}
                            className="registry-item"
                            disabled={busy}
                            onClick={() => choose(item)}
                          >
                            <div className="registry-item-title">
                              <strong>{item.name}</strong>
                              <small>v{item.revision}</small>
                            </div>
                            <p>{item.description || kinds.find((value) => value.id === item.kind)?.description}</p>
                            <small>
                              {item.kind === 'scene'
                                ? `${Array.isArray(item.data.objects) ? item.data.objects.length : 0} 个资产节点`
                                : item.kind === 'task'
                                  ? `任务模板：${String(item.data.template_id || '未指定')}`
                                  : `固定初态，seed ${String(item.data.seed ?? '—')}`}
                            </small>
                          </button>
                        ),
                      )}
                    </div>
                    {inspected && (
                      <AssetDrawer
                        key={capabilityKey(inspected)}
                        asset={inspected}
                        summary={capabilityPage[capabilityKey(inspected)]}
                        summaryError={capabilityError}
                        busy={busy}
                        canRegister={canRegisterResources}
                        onClose={() => {
                          setInspectedKey('')
                          cardTrigger.current?.focus()
                        }}
                        onDetails={() => choose(inspected)}
                        onScene={(scene) => addAssetToScene(inspected, scene)}
                      />
                    )}
                  </div>
                )}
              </>
            ) : (
              <div className="registry-empty">
                <Box size={20} />
                <strong>
                  {filters.query || filters.tag || assetType || origin ? '没有匹配的' : '项目中还没有'}
                  {kindName(kind)}
                </strong>
                {kind === 'asset' && (
                  <button className="text-button" onClick={() => go('benchmarks', { kind: 'asset' })}>
                    浏览 Benchmark 目录
                  </button>
                )}
              </div>
            )}
            <div className="registry-pagination">
              <span>
                共 {list?.total ?? '—'} 条，第 {page} / {Math.max(1, list?.total_pages || 1)} 页
              </span>
              <div className="registry-actions">
                <button
                  className="button secondary"
                  disabled={busy || loading || page <= 1}
                  onClick={() => setPage((value) => value - 1)}
                >
                  上一页
                </button>
                <button
                  className="button secondary"
                  disabled={busy || loading || page >= (list?.total_pages || 1)}
                  onClick={() => setPage((value) => value + 1)}
                >
                  下一页
                </button>
              </div>
            </div>
          </section>
        </>
      )}
      {detail && (
        <>
          <button className="text-button" disabled={busy} onClick={() => go(view)}>
            ← 返回{kindName(kind)}库
          </button>
          <section className="registry-panel" id="resource-details" aria-label="资源详情">
            <div className="registry-panel-header">
              <h3>{selected?.name || '固定版本详情'}</h3>
              {selected && (
                <label>
                  查看版本
                  <select
                    aria-label="查看资源版本"
                    value={selected.version_id}
                    disabled={busy}
                    onChange={(event) => {
                      const value = versions.find((item) => item.version_id === event.target.value)
                      if (value) openReference(refOf(value), panel)
                    }}
                  >
                    {versions.map((item) => (
                      <option key={item.version_id} value={item.version_id}>
                        v{item.revision} / {date(item.created_at)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            <div className="registry-panel-body">
              {detailError && (
                <p className="registry-error" role="alert">
                  {detailError}
                </p>
              )}
              {detailLoading ? (
                <p role="status">正在读取指定版本…</p>
              ) : selected ? (
                <>
                  <nav className="resource-detail-tabs" aria-label="资源详情分区">
                    {(selected.kind === 'scene' ? ['overview', 'relations', 'versions'] : panels[selected.kind]).map(
                      (value) => (
                        <button
                          key={value}
                          aria-current={value === panel ? 'page' : undefined}
                          disabled={busy}
                          onClick={() => openReference(refOf(selected), value)}
                        >
                          {panelNames[value]}
                        </button>
                      ),
                    )}
                  </nav>
                  {panel === 'overview' && (
                    <>
                      {selected.description && <p>{selected.description}</p>}
                      <p>
                        {kindName(selected.kind)} / v{selected.revision} /{' '}
                        {selected.validation?.reason || '已登记；原生能力需查看对应检查记录'}
                      </p>
                      <div className="registry-actions">
                        <button
                          className="button secondary"
                          disabled={busy}
                          onClick={() => openReference(refOf(selected), 'relations')}
                        >
                          查看上游与下游资源
                        </button>
                        {selected.kind === 'asset' && (
                          <>
                            <button
                              className="button primary"
                              disabled={busy || !canRegisterResources}
                              onClick={() => addAssetToScene(selected)}
                            >
                              用此资产创建场景
                            </button>
                            <button
                              className="button secondary"
                              disabled={busy || !canRegisterResources}
                              onClick={() => startAdaptation(selected)}
                            >
                              登记此资产的引擎适配
                            </button>
                            <button className="text-button" onClick={() => go('adaptations')}>
                              查看引擎适配库
                            </button>
                            {!canRegisterResources && <small>当前受邀项目未开放新资源登记。</small>}
                          </>
                        )}
                        {selected.kind === 'scene' && (
                          <>
                            <button
                              className="button primary"
                              onClick={() => openReference(refOf(selected), 'configure')}
                            >
                              打开场景编辑器
                            </button>
                            <button
                              className="button primary"
                              disabled={busy}
                              onClick={() => openReference(refOf(selected), 'configure', { action: 'create-task' })}
                            >
                              用此场景创建任务
                            </button>
                          </>
                        )}
                        {selected.kind === 'task' && (
                          <button
                            className="button primary"
                            disabled={busy}
                            onClick={() => openReference(refOf(selected), 'validate')}
                          >
                            检查并采样实例
                          </button>
                        )}
                        {selected.kind === 'instance' && (
                          <>
                            <button
                              className="button primary"
                              disabled={busy}
                              onClick={() => openReference(refOf(selected), 'evaluate')}
                            >
                              用此实例评测模型
                            </button>
                          </>
                        )}
                      </div>
                      {(selected.kind === 'asset' || selected.kind === 'adaptation') && (
                        <section aria-label="所选版本能力摘要">
                          <div className="asset-capability-detail-header">
                            <h4>此版本的能力与依赖</h4>
                            <button
                              type="button"
                              className="text-button"
                              disabled={capabilityDetailLoading}
                              onClick={reloadCapabilities}
                            >
                              <RefreshCw size={13} />
                              刷新摘要
                            </button>
                          </div>
                          {capabilityDetailLoading ? (
                            <p className="asset-capability-loading" role="status">
                              <LoaderCircle size={14} className="spin" />
                              正在读取固定版本的历史检查…
                            </p>
                          ) : capabilityDetailError ? (
                            <p className="registry-error" role="alert">
                              {capabilityDetailError}
                            </p>
                          ) : (
                            selectedCapability && (
                              <AssetCapabilityDetails
                                summary={selectedCapability}
                                busy={busy}
                                onOpenReference={openReference}
                              />
                            )
                          )}
                        </section>
                      )}
                      <details>
                        <summary>来源与固定身份</summary>
                        <dl className="registry-metadata">
                          <dt>类型</dt>
                          <dd>{kindName(selected.kind)}</dd>
                          <dt>资源 ID</dt>
                          <dd>
                            <code>{selected.resource_id}</code>
                          </dd>
                          <dt>版本 ID</dt>
                          <dd>
                            <code>{selected.version_id}</code>
                          </dd>
                          <dt>内容摘要</dt>
                          <dd>
                            <code>{selected.content_sha256}</code>
                          </dd>
                          <dt>来源</dt>
                          <dd>
                            {selected.source.origin === 'official' ? '官方来源声明，尚未核实' : '自定义'}
                            <br />
                            {selected.source.uri || '未填写 URI'}
                          </dd>
                          <dt>上游版本</dt>
                          <dd>{selected.source.upstream_version || '未填写'}</dd>
                          <dt>许可证</dt>
                          <dd>{selected.source.license || '未填写'}</dd>
                          <dt>登记检查状态</dt>
                          <dd>{selected.validation?.reason || '仅登记元数据；文件与引擎未检查'}</dd>
                          {selected.derived_from && (
                            <>
                              <dt>派生自</dt>
                              <dd>
                                <button
                                  className="text-button"
                                  disabled={busy}
                                  onClick={() => openReference(selected.derived_from!)}
                                >
                                  查看固定来源版本
                                </button>
                              </dd>
                            </>
                          )}
                        </dl>
                      </details>
                      {selected.kind === 'instance' &&
                        (selected.data.static_configuration as { template_id?: string } | null)?.template_id ===
                          'composed_panda_push_v1' && (
                          <Suspense fallback={<p role="status">正在加载初态预览…</p>}>
                            <CaptureCenter key={selected.version_id} instance={refOf(selected)} />
                          </Suspense>
                        )}
                      {selected.kind === 'instance' && (
                        <details>
                          <summary>已保存的初始状态</summary>
                          <pre>{pretty(selected.data.initial_state)}</pre>
                        </details>
                      )}
                    </>
                  )}
                  {panel === 'relations' && (
                    <ResourceRelations resource={selected} busy={busy} onOpen={openReference} onTrial={openTrial} />
                  )}
                  {panel === 'preview' && (
                    <>
                      <ResourceFiles
                        key={`${selected.resource_id}/${selected.version_id}`}
                        resource={selected}
                        busy={busy}
                        onBusy={onAssetBusy}
                        showNotice={showNotice}
                      />
                      <Suspense fallback={<p role="status">正在准备资产预览…</p>}>
                        <AssetPreview
                          key={`asset-preview/${selected.version_id}`}
                          resource={selected}
                          busy={busy}
                          onBusy={onAssetBusy}
                          showNotice={showNotice}
                        />
                      </Suspense>
                    </>
                  )}
                  {panel === 'configure' &&
                    (selected.kind === 'scene' ? (
                      <ComposedTaskPanel
                        resource={selected}
                        mode="actions"
                        onDirtyChange={setSceneDirty}
                        {...composedProps}
                      />
                    ) : (
                      <>
                        <button className="button primary" disabled={busy} onClick={() => openForm(selected)}>
                          基于此版本修改配置
                        </button>
                        <pre>{pretty(selected.data)}</pre>
                      </>
                    ))}
                  {panel === 'validate' && (
                    <>
                      {executionError ? (
                        <p className="registry-error" role="alert">
                          {executionError}
                        </p>
                      ) : !executionTask ? (
                        <p role="status">正在读取固定任务绑定…</p>
                      ) : executionTask.data.template_id === 'composed_panda_push_v1' ? (
                        <ComposedTaskPanel resource={selected} mode="actions" {...composedProps} />
                      ) : executionTask.data.template_id === 'portable_panda_push_cube_v1' ? (
                        <NativeResourceWorkbench selected={selected} mode="actions" {...nativeProps} />
                      ) : (
                        <p>此任务模板暂无本工作区的原生采样入口。可查看固定配置与已有验证记录。</p>
                      )}
                    </>
                  )}
                  {panel === 'evaluate' && (
                    <ResourceEvaluationPanel
                      key={selected.version_id}
                      resource={selected}
                      busy={busy}
                      onBusy={setBusy}
                      showNotice={showNotice}
                    />
                  )}
                  {panel === 'versions' && (
                    <>
                      <div className="registry-actions">
                        <button className="button secondary" disabled={busy} onClick={() => openForm(selected)}>
                          <Plus size={14} />
                          基于此版本登记修改
                        </button>
                        <button className="button secondary" disabled={busy} onClick={() => void act(exportBundle)}>
                          <Download size={14} />
                          导出元数据依赖包
                        </button>
                      </div>
                      <ResourcePackageExport resource={selected} busy={busy} onBusy={setBusy} showNotice={showNotice} />
                      <details>
                        <summary>查看配置与固定引用</summary>
                        <pre>{pretty(selected.data)}</pre>
                      </details>
                      <details>
                        <summary>复制为独立资源</summary>
                        <p>保留配置和依赖，生成独立资源 ID 与派生来源记录。</p>
                        <div className="registry-form">
                          <label className="registry-wide">
                            副本名称
                            <input
                              value={copyName}
                              onChange={(event) => setCopyName(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                          <div className="registry-wide">
                            <button
                              className="button secondary"
                              disabled={busy || !copyName.trim()}
                              onClick={() =>
                                void act(async () => {
                                  const result = await api<Resource>(
                                    `/resources/${encodeURIComponent(selected.resource_id)}/copies`,
                                    {
                                      method: 'POST',
                                      body: pretty({ version_id: selected.version_id, name: copyName.trim() }),
                                    },
                                  )
                                  selectNativeResource(result)
                                  showNotice('已复制资源元数据')
                                })
                              }
                            >
                              <Copy size={14} />
                              创建副本
                            </button>
                          </div>
                        </div>
                      </details>
                      <details>
                        <summary>版本比较</summary>
                        <p>比较所查看版本与同一资源的另一个版本。</p>
                        <div className="registry-form">
                          <label>
                            另一版本
                            <select
                              value={compareId}
                              onChange={(event) => {
                                setCompareId(event.target.value)
                                setComparison(null)
                              }}
                              disabled={busy}
                            >
                              <option value="">选择版本</option>
                              {versions
                                .filter((item) => item.version_id !== selected.version_id)
                                .map((item) => (
                                  <option key={item.version_id} value={item.version_id}>
                                    v{item.revision}
                                  </option>
                                ))}
                            </select>
                          </label>
                          <div className="registry-actions">
                            <button
                              className="button secondary"
                              disabled={busy || !compareId || compareId === selected.version_id}
                              onClick={() =>
                                void act(async () => {
                                  const value = await api<{ changes: Change[] }>(
                                    `/resources/${encodeURIComponent(selected.resource_id)}/compare?left=${encodeURIComponent(selected.version_id)}&right=${encodeURIComponent(compareId)}`,
                                  )
                                  setComparison(value.changes)
                                })
                              }
                            >
                              <GitCompareArrows size={14} />
                              比较
                            </button>
                          </div>
                        </div>
                        {comparison &&
                          (comparison.length ? (
                            <div className="registry-table-wrap">
                              <table className="registry-table">
                                <thead>
                                  <tr>
                                    <th>字段</th>
                                    <th>查看版本</th>
                                    <th>另一版本</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {comparison.map((change, index) => (
                                    <tr key={`${change.path}-${index}`}>
                                      <td>{change.path}</td>
                                      <td>
                                        <code>{pretty(change.before) ?? '未定义'}</code>
                                      </td>
                                      <td>
                                        <code>{pretty(change.after) ?? '未定义'}</code>
                                      </td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          ) : (
                            <p>两个版本没有内容差异。</p>
                          ))}
                      </details>
                      {protectionLoaded ? (
                        <>
                          <details>
                            <summary>删除资源登记</summary>
                            <div className="registry-delete">
                              <p>
                                删除此资源及全部版本的元数据。已有引用会阻止删除；导出的元数据包不包含实际资产文件。
                              </p>
                              {references.length + externalReferences.length > 0 ? (
                                <p>
                                  有 {references.length} 项资源引用、{externalReferences.length}{' '}
                                  项外部试运行引用，暂不能删除。请先处理资源依赖或删除相应试运行记录。
                                </p>
                              ) : (
                                <>
                                  <label>
                                    输入名称「{selected.name}」确认
                                    <input
                                      value={deleteName}
                                      onChange={(event) => setDeleteName(event.target.value)}
                                      disabled={busy}
                                      autoComplete="off"
                                    />
                                  </label>
                                  <div>
                                    <button
                                      className="button danger"
                                      disabled={busy || deleteName !== selected.name}
                                      onClick={() =>
                                        void act(async () => {
                                          await api(`/resources/${encodeURIComponent(selected.resource_id)}`, {
                                            method: 'DELETE',
                                          })
                                          approvedNavigation.current = true
                                          navigateWorkspace('resources', view)
                                          setForm(null)
                                          reload()
                                          showNotice('已删除资源登记')
                                        })
                                      }
                                    >
                                      <Trash2 size={14} />
                                      删除登记及版本
                                    </button>
                                  </div>
                                </>
                              )}
                            </div>
                          </details>
                        </>
                      ) : (
                        <p>正在核对全部版本的删除保护；读取失败时不开放删除。</p>
                      )}
                    </>
                  )}
                </>
              ) : (
                !detailError && <p>未找到指定版本。</p>
              )}
            </div>
          </section>
        </>
      )}
      {view === 'trials' && (
        <>
          <p>全部资源的配置试运行记录。此处不属于某一个任务或实例。</p>
          <div className="registry-actions">
            <button className="button secondary" disabled={busy} onClick={() => go('trials', { type: 'portable' })}>
              Panda 模板记录
            </button>
            <button className="button secondary" disabled={busy} onClick={() => go('trials', { type: 'composed' })}>
              组合场景任务记录
            </button>
          </div>
          {route.params.get('type') === 'composed' ? (
            <ComposedTaskPanel
              resource={null}
              mode="history"
              initialTrialId={route.params.get('trial') || ''}
              {...composedProps}
            />
          ) : (
            <NativeResourceHistory
              busy={busy}
              onBusy={setBusy}
              showNotice={showNotice}
              revision={revision + refreshToken}
              trialId={route.params.get('trial') || ''}
              onSelect={(id) => go('trials', { trial: id, type: 'portable' })}
              onDeleted={reload}
            />
          )}
        </>
      )}
      {view === 'maintenance' && <ResourceByteGC busy={busy} onBusy={setBusy} revision={revision + refreshToken} />}
      {view === 'import' && (
        <>
          <ResourcePackageImport
            busy={busy}
            onBusy={setBusy}
            showNotice={showNotice}
            onImported={selectNativeResource}
          />
          <section className="registry-panel">
            <div className="registry-panel-header">
              <h3>导入元数据依赖包 JSON（不含文件）</h3>
              <Upload size={16} />
            </div>
            <div className="registry-panel-body">
              <p className="registry-section-note">
                选择本平台导出的 JSON
                包。服务端检查内容摘要及依赖关系，并复用已存在的版本；包内资源仍为未验证状态，不会下载或加载文件。
              </p>
              <div className="registry-toolbar">
                <label>
                  选择元数据包 JSON
                  <input
                    className="registry-file-input"
                    type="file"
                    accept=".json,application/json"
                    disabled={busy}
                    onChange={(event) => void readImport(event.target.files?.[0])}
                  />
                </label>
                <button
                  className="button secondary"
                  disabled={busy || !importValue}
                  onClick={() =>
                    void act(async () => {
                      const result = await api<{
                        roots: Resource[]
                        imported_versions: number
                        existing_versions: number
                      }>('/resources/import', { method: 'POST', body: pretty(importValue) })
                      setImportValue(null)
                      setImportName('')
                      if (result.roots[0]) selectNativeResource(result.roots[0])
                      else reload()
                      showNotice(
                        `已导入 ${result.imported_versions} 个版本，复用 ${result.existing_versions} 个已有版本`,
                      )
                    })
                  }
                >
                  <Upload size={14} />
                  导入元数据包{importName ? ` ${importName}` : ''}
                </button>
              </div>
            </div>
          </section>
        </>
      )}
    </div>
  )
}
