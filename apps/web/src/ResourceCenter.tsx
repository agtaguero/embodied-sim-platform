import { lazy, Suspense, useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Box, Copy, Download, FileJson, GitCompareArrows, Info, LoaderCircle, Plus, RefreshCw, Trash2, Upload, X } from 'lucide-react'
import { api } from './api'
import './registry.css'
import { NativeResourceWorkbench, NativeResourceHistory } from './NativeResourceWorkbench'
import ComposedTaskPanel from './ComposedTaskPanel'
import ResourceGenerationPanel from './ResourceGenerationPanel'
import { sameReference } from './generation-navigation'
import type { GenerationNavigation } from './generation-navigation'
import ResourceEvaluationPanel from './ResourceEvaluationPanel'
import { ResourceFiles, ResourceFileInputs, readResourceFiles, uploadResourceFiles } from './ResourceFiles'
import { ResourcePackageExport, ResourcePackageImport } from './ResourcePackages'
import { ResourceByteGC } from './ResourceByteGC'
import type { FileDeclaration, PendingFile } from './ResourceFiles'
import AssetCapabilityCard, { AssetCapabilityDetails } from './AssetCapabilityCard'
import { assetTypes, capabilityKey } from './asset-capabilities'
import type { AssetCapabilityPage, AssetCapabilitySummary, AssetType } from './asset-capabilities'

const AssetPreview = lazy(() => import('./AssetPreview'))
const SceneEditor = lazy(() => import('./SceneEditor'))

type Kind = 'asset' | 'adaptation' | 'scene' | 'task' | 'instance'
export type Reference = {kind: Kind; resource_id: string; version_id: string; content_sha256: string}
type Source = {origin: 'custom' | 'official'; uri: string | null; upstream_version: string | null; license: string | null}
type Content = {kind: Kind; name: string; description: string; tags: string[]; source: Source; data: Record<string, unknown>; derived_from: Reference | null}
export type Resource = Content & {resource_id: string; version_id: string; revision: number; content_sha256: string; created_at: string; metadata_only: boolean; executable: boolean; official_identity: string; validation: {status: string; reason: string}}
type ResourcePage = {items: Resource[]; total: number; page: number; total_pages: number}
type Usage = {source: Reference; path: string}
type ExternalUsage = {owner_kind: string; owner_id: string; version_id: string}
type Change = {path: string; before: unknown; after: unknown}
type Props = {navigation?: GenerationNavigation | null; showNotice: (message: string, error?: boolean) => void; refreshToken?: number}
const kinds: {id: Kind; name: string; description: string}[] = [
  {id: 'asset', name: '资产', description: '机器人、物体与环境的来源和文件清单'},
  {id: 'adaptation', name: '引擎适配', description: '资产对应的引擎版本与转换记录'},
  {id: 'scene', name: '场景', description: '对象布局、相机和随机化定义'},
  {id: 'task', name: '任务', description: '指令、控制方式与成功判据'},
  {id: 'instance', name: '实例', description: '固定任务版本、种子与初始状态'},
]
const kindName = (kind: Kind) => kinds.find(item => item.id === kind)?.name || kind
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败'
const refOf = (item: Resource): Reference => ({kind: item.kind, resource_id: item.resource_id, version_id: item.version_id, content_sha256: item.content_sha256})
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const date = (value: string) => new Date(value).toLocaleString('zh-CN', {hour12: false})
const splitTags = (value: string) => [...new Set(value.split(/[,，]/).map(item => item.trim()).filter(Boolean))]

async function allResources(kind: Kind, signal: AbortSignal): Promise<Resource[]> {
  const first = await api<ResourcePage>(`/resources?kind=${kind}&page_size=100`, {signal})
  const items = [...first.items]
  for (let page = 2; page <= first.total_pages; page++) items.push(...(await api<ResourcePage>(`/resources?kind=${kind}&page_size=100&page=${page}`, {signal})).items)
  return items
}

function ResourceForm({kind, base, onSave, onClose, busy: saving}: {kind: Kind; base: Resource | null; onSave: (content: Content, uploads: PendingFile[]) => Promise<void>; onClose: () => void; busy: boolean}) {
  const data = base?.data || {}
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
  const [referenceId, setReferenceId] = useState(String((data.asset || data.scene || data.task || {}) && ((data.asset || data.scene || data.task) as Reference | undefined)?.version_id || ''))
  const [objects, setObjects] = useState(pretty(data.objects || []))
  const [sceneSettings, setSceneSettings] = useState(pretty({cameras: data.cameras || [], lights: data.lights || [], physics: data.physics || {}, randomization: data.randomization || [], constraints: data.constraints || []}))
  const [nodeName, setNodeName] = useState('object_1')
  const [instruction, setInstruction] = useState(String(data.instruction || ''))
  const [category, setCategory] = useState(String(data.category || 'manipulation'))
  const [template, setTemplate] = useState(String(data.template_id || ''))
  const [robotNode, setRobotNode] = useState(String(data.robot_node_id || ''))
  const [control, setControl] = useState(String(data.control_mode || 'joint_position'))
  const [observation, setObservation] = useState(String(data.observation_mode || 'state'))
  const [maxSteps, setMaxSteps] = useState(Number(data.max_steps || 120))
  const [rules, setRules] = useState(pretty({initialization: data.initialization || {mode: 'fixed', parameters: {}}, success: data.success || {rule: 'task_success', parameters: {}}, failure: data.failure || null, termination: data.termination || {rule: 'time_limit', parameters: {}}, reward: data.reward || null}))
  const [seed, setSeed] = useState(Number(data.seed ?? 42))
  const [sampling, setSampling] = useState(String(data.sampling_method || 'fixed'))
  const [initialState, setInitialState] = useState(pretty(data.initial_state || {object_poses: {object_1: {position: [0, 0, 0], quaternion: [1, 0, 0, 0]}}, joint_positions: {}}))
  const [instanceOptions, setInstanceOptions] = useState(pretty({sampled_parameters: data.sampled_parameters || {}, static_configuration: data.static_configuration || {}}))
  const [loading, setLoading] = useState(kind !== 'asset')
  const [error, setError] = useState('')
  const requiredKind: Kind = kind === 'task' ? 'scene' : kind === 'instance' ? 'task' : 'asset'
  useEffect(() => {
    if (kind === 'asset') return
    const controller = new AbortController()
    setLoading(true)
    void allResources(requiredKind, controller.signal).then(items => {
      const existing = (data.asset || data.scene || data.task) as Reference | undefined
      setOptions(items)
      if (!existing && items.length) setReferenceId(items[0].version_id)
    }).catch(err => {if (!controller.signal.aborted) setError(message(err))}).finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [kind, requiredKind])
  const reference = (): Reference => {
    const selected = options.find(item => item.version_id === referenceId)
    if (selected) return refOf(selected)
    const existing = (data.asset || data.scene || data.task) as Reference | undefined
    if (existing?.version_id === referenceId) return existing
    throw new Error(`请先登记并选择${kindName(requiredKind)}版本`)
  }
  const parse = (raw: string, label: string, array = false): Record<string, unknown> | unknown[] => {
    let value: unknown
    try {value = JSON.parse(raw)} catch {throw new Error(`${label}不是有效 JSON，请检查括号和逗号`)}
    if (array ? !Array.isArray(value) : !value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`${label}需要 JSON ${array ? '数组 []' : '对象 {}'}`)
    return value as Record<string, unknown> | unknown[]
  }
  const chooseFiles = async (selectedFiles: File[]) => {
    setHashing(true); setError('')
    try {
      const selected = await readResourceFiles(selectedFiles, setFileProgress)
      // Preserve other declarations when replacing only part of an existing version.
      const existing = parse(files, '文件清单', true) as FileDeclaration[]
      if (existing.some(item => !item || typeof item.path !== 'string' || typeof item.sha256 !== 'string' || !Number.isSafeInteger(item.size_bytes) || item.size_bytes < 0)) throw new Error('请先修正手动文件声明，每项需有 path、size_bytes 和 sha256')
      const replaced = new Set(selected.map(item => item.path))
      const declarations = [...existing.filter(item => !replaced.has(item.path)), ...selected.map(({path, size_bytes, sha256}) => ({path, size_bytes, sha256}))]
      if (declarations.length > 512 || declarations.reduce((sum, item) => sum + item.size_bytes, 0) > 1024 * 1024 * 1024) throw new Error('合并后的文件清单不能超过 512 个文件或 1 GiB')
      setFiles(pretty(declarations)); setUploads(previous => [...previous.filter(item => !replaced.has(item.path)), ...selected])
      if (!entrypoint) {
        const likely = selected.find(item => /\.(urdf|xml|glb)$/i.test(item.path)) || selected[0]
        setEntrypoint(likely.path)
        const extension = likely.path.toLowerCase().split('.').at(-1)
        if (kind === 'asset' && format === 'primitive') setFormat(extension === 'urdf' ? 'urdf' : extension === 'xml' ? 'mjcf' : extension === 'glb' ? 'glb' : 'other')
      }
    } catch (err) {setError(message(err))} finally {setHashing(false); setFileProgress('')}
  }
  let declaredFiles: FileDeclaration[] = []
  try {const parsed = JSON.parse(files); if (Array.isArray(parsed)) declaredFiles = parsed.filter(item => item && typeof item.path === 'string')} catch { /* The submit handler reports malformed declarations. */ }
  const addSceneObject = () => {
    try {
      if (!nodeName.trim()) throw new Error('请填写对象节点 ID')
      const current = parse(objects, '场景对象', true) as {node_id?: string}[]
      if (current.some(item => item.node_id === nodeName.trim())) throw new Error('节点 ID 已存在，请换一个名称')
      setObjects(pretty([...current, {node_id: nodeName.trim(), asset: reference(), adaptation: null, position: [0, 0, 0], quaternion: [1, 0, 0, 0], roles: [], parameters: {}}]))
      setNodeName(`object_${current.length + 2}`); setError('')
    } catch (err) {setError(message(err))}
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy) return
    setError('')
    try {
      let next: Record<string, unknown>
      if (kind === 'asset') next = {asset_type: assetType, format, entrypoint: entrypoint.trim() || null, files: parse(files, '文件清单', true), units, coordinate_frame: frame, declared_properties: parse(properties, '物理属性')}
      else if (kind === 'adaptation') next = {asset: reference(), engine, engine_version: engineVersion.trim(), method, entrypoint: entrypoint.trim() || null, files: parse(files, '文件清单', true), limitations: limitations.split('\n').map(value => value.trim()).filter(Boolean)}
      else if (kind === 'scene') next = {objects: parse(objects, '场景对象', true), ...parse(sceneSettings, '场景设置')}
      else if (kind === 'task') next = {scene: reference(), instruction: instruction.trim(), category, template_id: template.trim(), robot_node_id: robotNode.trim() || null, control_mode: control, observation_mode: observation, max_steps: maxSteps, ...parse(rules, '任务判据')}
      else next = {task: reference(), seed, sampling_method: sampling, initial_state: parse(initialState, '初始状态'), ...parse(instanceOptions, '实例参数')}
      for (const upload of uploads) {
        const declaration = (next.files as FileDeclaration[]).find(item => item.path === upload.path)
        if (!declaration || declaration.sha256 !== upload.sha256 || declaration.size_bytes !== upload.size_bytes) throw new Error(`${upload.path} 的声明已修改，请重新选择实际文件或取消本次上传`)
      }
      await onSave({kind, name: name.trim(), description: description.trim(), tags: splitTags(tags), source: {origin, uri: uri.trim() || null, upstream_version: upstream.trim() || null, license: license.trim() || null}, data: next, derived_from: base?.derived_from || null}, uploads)
    } catch (err) {setError(message(err))}
  }
  const refSelect = <label>固定引用的{kindName(requiredKind)}版本<select required disabled={loading || busy} value={referenceId} onChange={event => setReferenceId(event.target.value)}><option value="">请选择已登记的版本</option>{!options.some(item => item.version_id === referenceId) && referenceId && <option value={referenceId}>原引用版本 · {referenceId}</option>}{options.map(item => <option key={item.version_id} value={item.version_id}>{item.name} · v{item.revision} · {item.version_id}</option>)}</select><small>保存后固定版本与摘要；新版资源不会自动替换此引用。</small></label>
  return <section className="registry-panel registry-form-card" aria-label={`${base ? '登记新版本' : '创建'}${kindName(kind)}`}>
    <div className="registry-panel-header"><h3>{base ? `登记「${base.name}」的新版本` : `登记${kindName(kind)}`}</h3><button type="button" className="text-button" onClick={onClose} disabled={busy} aria-label="关闭登记表单"><X size={17}/></button></div>
    <div className="registry-panel-body">
      <p className="registry-section-note">保存配置和来源信息。资产与引擎适配可同时上传实际文件，保存后在固定版本详情中检查与读回；上传不会自动执行引擎。</p>
      {base?.source.origin === 'official' && <p className="registry-notice">修改官方来源声明会创建独立自定义派生资源，保留原版本。</p>}
      {error && <p className="registry-error" role="alert">{error}</p>}
      <form onSubmit={event => void submit(event)} className="registry-form">
        <label>名称<input required maxLength={200} value={name} onChange={event => setName(event.target.value)} disabled={busy}/></label>
        <label>标签（逗号分隔）<input value={tags} onChange={event => setTags(event.target.value)} disabled={busy} placeholder="例如 桌面, 夹取"/></label>
        <label className="registry-wide">说明<textarea value={description} onChange={event => setDescription(event.target.value)} disabled={busy}/></label>
        <label>来源声明<select value={origin} onChange={event => setOrigin(event.target.value as Source['origin'])} disabled={busy}><option value="custom">自定义</option><option value="official">声明官方来源 · 尚未核实</option></select></label>
        <label>来源 URI<input value={uri} onChange={event => setUri(event.target.value)} disabled={busy} placeholder="https://… 或资产存储 URI"/></label>
        <label>上游版本 / revision<input value={upstream} onChange={event => setUpstream(event.target.value)} disabled={busy}/></label>
        <label>许可证<input value={license} onChange={event => setLicense(event.target.value)} disabled={busy} placeholder="例如 Apache-2.0"/></label>
        {kind === 'asset' && <><label>资产类型<select value={assetType} onChange={event => setAssetType(event.target.value)} disabled={busy}>{Object.entries({robot:'机器人',gripper:'夹爪',object:'物体',furniture:'家具',environment:'环境',material:'材质'}).map(([value,label]) => <option key={value} value={value}>{label}</option>)}</select></label><label>格式<select value={format} onChange={event => setFormat(event.target.value)} disabled={busy}>{['primitive','urdf','mjcf','glb','other'].map(value => <option key={value}>{value}</option>)}</select></label><label>长度单位<input required value={units} onChange={event => setUnits(event.target.value)} disabled={busy}/></label><label>坐标约定<input required value={frame} onChange={event => setFrame(event.target.value)} disabled={busy}/></label><label className="registry-wide">声明的物理属性（JSON 对象）<textarea value={properties} onChange={event => setProperties(event.target.value)} disabled={busy}/><small>例如质量、碰撞或关节说明；这里只记录声明，不代表物理检查通过。</small></label></>}
        {kind === 'adaptation' && <>{refSelect}<label>引擎<select value={engine} onChange={event => setEngine(event.target.value)} disabled={busy}>{['mujoco','isaacsim','sapien','other'].map(value => <option key={value}>{value}</option>)}</select></label><label>引擎版本<input required value={engineVersion} onChange={event => setEngineVersion(event.target.value)} disabled={busy} placeholder="填写目标引擎准确版本"/></label><label>适配方式<select value={method} onChange={event => setMethod(event.target.value)} disabled={busy}><option value="native">原生</option><option value="converted">格式转换</option></select></label><label className="registry-wide">已知限制（每行一项）<textarea value={limitations} onChange={event => setLimitations(event.target.value)} disabled={busy}/></label></>}
        {(kind === 'asset' || kind === 'adaptation') && <div className="registry-wide resource-upload-form"><h4>实际资源文件（可选）</h4><p>选择后计算 SHA-256 并填写文件清单；保存版本后上传。文件夹以所选目录为根保留内部相对路径。单文件 ≤ 256 MiB，版本总量 ≤ 1 GiB。</p><ResourceFileInputs disabled={busy} onSelect={selected => void chooseFiles(selected)}/>{fileProgress && <p role="status">{fileProgress}</p>}{uploads.length > 0 && <div className="registry-actions"><span>已选择 {uploads.length} 个待上传文件</span><button type="button" className="button secondary" disabled={busy} onClick={() => setUploads([])}>取消本次上传选择</button><small>取消后保留已填写的文件声明。</small></div>}<label>入口相对路径{declaredFiles.length ? <select value={entrypoint} onChange={event => setEntrypoint(event.target.value)} disabled={busy} required><option value="">请选择入口文件</option>{entrypoint && !declaredFiles.some(item => item.path === entrypoint) && <option value={entrypoint}>{entrypoint}（未在清单中）</option>}{declaredFiles.map(item => <option key={item.path} value={item.path}>{item.path}</option>)}</select> : <input value={entrypoint} onChange={event => setEntrypoint(event.target.value)} disabled={busy} placeholder="models/robot.xml"/>}<small>新版本保留原入口；文件声明非空时必须选择清单中的入口。</small></label><details><summary>手动文件声明（JSON，可仅登记元数据）</summary><p>每项包含 path、size_bytes、sha256。仅填写声明不会上传文件；已有文件按摘要复用，缺失文件可在保存后补传。</p><label>文件清单（JSON 数组）<textarea value={files} onChange={event => setFiles(event.target.value)} disabled={busy}/></label></details></div>}
        {kind === 'scene' && <>{refSelect}<label>新对象节点 ID<input value={nodeName} onChange={event => setNodeName(event.target.value)} disabled={busy} placeholder="object_1"/></label><div className="registry-wide registry-actions"><button type="button" className="button secondary" disabled={busy || loading || !referenceId} onClick={addSceneObject}><Plus size={15}/>将资产加入对象配置</button></div><label className="registry-wide">对象布局（JSON 数组）<textarea rows={9} value={objects} onChange={event => setObjects(event.target.value)} disabled={busy}/><small>每个对象固定资产引用。position 使用米，quaternion 顺序为 [w,x,y,z]；可以修改位置、角色和已登记的适配引用。此处为配置表单。</small></label><label className="registry-wide">相机、灯光、物理与随机化（JSON 对象）<textarea rows={8} value={sceneSettings} onChange={event => setSceneSettings(event.target.value)} disabled={busy}/><small>保留 cameras、lights、physics、randomization、constraints 字段。随机化项示例：{'{"node_id":"object_1","parameter":"position.x","minimum":0,"maximum":0.2}'}。配置尚未在引擎中验证。</small></label></>}
        {kind === 'task' && <>{refSelect}<label>任务类别<input required value={category} onChange={event => setCategory(event.target.value)} disabled={busy}/></label><label className="registry-wide">任务指令<textarea required value={instruction} onChange={event => setInstruction(event.target.value)} disabled={busy}/></label><label>任务模板 ID<input required value={template} onChange={event => setTemplate(event.target.value)} disabled={busy} placeholder="例如 portable_panda_push_cube_v1"/><small>声明模板名不代表模板已经接通执行器。</small></label><label>机器人节点 ID（可选）<input value={robotNode} onChange={event => setRobotNode(event.target.value)} disabled={busy}/></label><label>控制模式<input required value={control} onChange={event => setControl(event.target.value)} disabled={busy}/></label><label>观测模式<input required value={observation} onChange={event => setObservation(event.target.value)} disabled={busy}/></label><label>最大步数<input type="number" min={1} step={1} required value={maxSteps} onChange={event => setMaxSteps(Number(event.target.value))} disabled={busy}/></label><label className="registry-wide">初始化、成功与终止判据（JSON 对象）<textarea rows={10} value={rules} onChange={event => setRules(event.target.value)} disabled={busy}/><small>填写 initialization、success、failure、termination、reward。rule 是声明的判据标识，parameters 是其参数；保存不会执行判据。</small></label></>}
        {kind === 'instance' && <>{refSelect}<label>随机种子<input type="number" min={0} max={2147483647} step={1} required value={seed} onChange={event => setSeed(Number(event.target.value))} disabled={busy}/></label><label>实例来源<select value={sampling} onChange={event => setSampling(event.target.value)} disabled={busy}><option value="fixed">固定配置</option><option value="seeded">按种子采样的结果</option><option value="saved_state">保存的初态</option></select></label><label className="registry-wide">初始状态（JSON 对象）<textarea rows={8} value={initialState} onChange={event => setInitialState(event.target.value)} disabled={busy}/><small>object_poses / joint_positions 至少填写一项。节点 ID 应对应所引用任务的场景；示例坐标只用于说明格式，请替换为实际初态。此处不会自动采样。</small></label><label className="registry-wide">采样参数与静态配置（JSON 对象）<textarea rows={4} value={instanceOptions} onChange={event => setInstanceOptions(event.target.value)} disabled={busy}/></label></>}
        {loading && <p className="registry-wide" role="status">正在加载可引用版本…</p>}
        <div className="registry-actions registry-wide registry-form-actions"><button type="submit" className="button primary" disabled={busy || loading}>{busy ? <LoaderCircle size={15} className="spin"/> : <Plus size={15}/>}保存{base ? '新版本' : '登记'}</button><button type="button" className="button secondary" onClick={onClose} disabled={busy}>取消</button></div>
      </form>
    </div>
  </section>
}

export default function ResourceCenter({showNotice, refreshToken = 0, navigation}: Props) {
  const entry = navigation?.entrypoint.kind === 'resource_expert' ? navigation.entrypoint : null
  const [requestedReference, setRequestedReference] = useState(entry?.instance_ref || null)
  const [kind, setKind] = useState<Kind>(entry ? 'instance' : 'asset')
  const [query, setQuery] = useState('')
  const [tag, setTag] = useState('')
  const [assetType, setAssetType] = useState<AssetType | ''>('')
  const [filters, setFilters] = useState({query: '', tag: ''})
  const [page, setPage] = useState(1)
  const [list, setList] = useState<ResourcePage | null>(null)
  const [selectedId, setSelectedId] = useState(entry?.instance_ref?.resource_id || '')
  const [versions, setVersions] = useState<Resource[]>([])
  const [versionId, setVersionId] = useState(entry?.instance_ref?.version_id || '')
  const [references, setReferences] = useState<Usage[]>([])
  const [externalReferences, setExternalReferences] = useState<ExternalUsage[]>([])
  const [trialId, setTrialId] = useState('')
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [busy, setBusy] = useState(false)
  const [transferProgress, setTransferProgress] = useState('')
  const [transferNotice, setTransferNotice] = useState('')
  const [revision, setRevision] = useState(0)
  const [capabilityRevision, setCapabilityRevision] = useState(0)
  const [capabilityPage, setCapabilityPage] = useState<Record<string, AssetCapabilitySummary>>({})
  const [capabilityLoading, setCapabilityLoading] = useState(false)
  const [capabilityError, setCapabilityError] = useState('')
  const [capabilityDetail, setCapabilityDetail] = useState<AssetCapabilitySummary | null>(null)
  const [capabilityDetailLoading, setCapabilityDetailLoading] = useState(false)
  const [capabilityDetailError, setCapabilityDetailError] = useState('')
  const [form, setForm] = useState<'new' | 'version' | null>(null)
  const [formBase, setFormBase] = useState<Resource | null>(null)
  const [expectedVersionId, setExpectedVersionId] = useState('')
  const [copyName, setCopyName] = useState('')
  const [compareId, setCompareId] = useState('')
  const [comparison, setComparison] = useState<Change[] | null>(null)
  const [deleteName, setDeleteName] = useState('')
  const [importValue, setImportValue] = useState<unknown>(null)
  const [importName, setImportName] = useState('')
  const formRef = useRef<HTMLDivElement>(null)
  const selected = versions.find(item => item.version_id === versionId && (!requestedReference || sameReference(item, requestedReference))) || (!requestedReference ? versions[0] : null) || null
  const selectedCapabilityKey = selected && (selected.kind === 'asset' || selected.kind === 'adaptation') ? capabilityKey(selected) : ''
  const selectedCapability = capabilityDetail && selectedCapabilityKey === capabilityKey(capabilityDetail.resource) ? capabilityDetail : null
  useEffect(() => {
    if (!requestedReference || !selected || detailLoading) return
    const timer = window.setTimeout(() => document.getElementById('resource-generation-entry')?.scrollIntoView({behavior: 'smooth', block: 'start'}), 50)
    return () => window.clearTimeout(timer)
  }, [requestedReference, selected, detailLoading])
  const reload = useCallback(() => setRevision(value => value + 1), [])
  const reloadCapabilities = useCallback(() => setCapabilityRevision(value => value + 1), [])
  const onAssetBusy = useCallback((value: boolean) => {setBusy(value); if (!value) reloadCapabilities()}, [reloadCapabilities])
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError(''); setList(null)
    const params = new URLSearchParams({kind, query: filters.query, tag: filters.tag, page: String(page), page_size: '20'})
    if (kind === 'asset' && assetType) params.set('asset_type', assetType)
    void api<ResourcePage>(`/resources?${params}`, {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return
      if (page > 1 && !value.items.length && value.total_pages < page) {setPage(Math.max(1, value.total_pages)); return}
      setList(value)
    }).catch(err => {if (!controller.signal.aborted) setError(message(err))}).finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [kind, assetType, filters, page, revision, refreshToken])
  useEffect(() => {
    const controller = new AbortController()
    setCapabilityPage({}); setCapabilityError('')
    if (loading || !list?.items.length || (kind !== 'asset' && kind !== 'adaptation')) {setCapabilityLoading(false); return}
    setCapabilityLoading(true)
    // Only inspect the visible page. The endpoint accepts at most twenty exact references.
    void api<AssetCapabilityPage>('/asset-capabilities/summaries', {method: 'POST', body: pretty({references: list.items.map(refOf)}), signal: controller.signal}).then(result => {
      if (controller.signal.aborted) return
      const next = Object.fromEntries(result.items.map(item => [capabilityKey(item.resource), item]))
      if (list.items.some(item => !next[capabilityKey(item)])) throw new Error('能力摘要未返回全部固定版本，请重试本页')
      setCapabilityPage(next)
    }).catch(err => {if (!controller.signal.aborted) setCapabilityError(message(err))}).finally(() => {if (!controller.signal.aborted) setCapabilityLoading(false)})
    return () => controller.abort()
  }, [list, loading, kind, capabilityRevision])
  useEffect(() => {
    const controller = new AbortController()
    setCapabilityDetail(null); setCapabilityDetailError('')
    if (!selected || !selectedCapabilityKey) {setCapabilityDetailLoading(false); return}
    setCapabilityDetailLoading(true)
    void api<AssetCapabilitySummary>(`/asset-capabilities/${encodeURIComponent(selected.resource_id)}/versions/${encodeURIComponent(selected.version_id)}`, {signal: controller.signal}).then(result => {
      if (controller.signal.aborted) return
      if (capabilityKey(result.resource) !== selectedCapabilityKey) throw new Error('能力摘要与所选版本身份不一致，请重新读取')
      setCapabilityDetail(result)
    }).catch(err => {if (!controller.signal.aborted) setCapabilityDetailError(message(err))}).finally(() => {if (!controller.signal.aborted) setCapabilityDetailLoading(false)})
    return () => controller.abort()
  }, [selectedCapabilityKey, capabilityRevision, revision, refreshToken])
  useEffect(() => {
    if (!selectedId) {setVersions([]); setReferences([]); setExternalReferences([]); return}
    const controller = new AbortController()
    setDetailLoading(true); setDetailError(''); setVersions([]); setReferences([]); setExternalReferences([])
    void Promise.all([api<{items: Resource[]}>(`/resources/${encodeURIComponent(selectedId)}/versions`, {signal: controller.signal}), api<{items: Usage[]; external_items: ExternalUsage[]}>(`/resources/${encodeURIComponent(selectedId)}/references`, {signal: controller.signal})]).then(([v, refs]) => {
      if (controller.signal.aborted) return
      setVersions(v.items); setReferences(refs.items); setExternalReferences(refs.external_items || [])
      if (requestedReference) {
        const exact = v.items.find(item => sameReference(item, requestedReference))
        setVersionId(exact?.version_id || '')
        if (!exact) setDetailError('指定实例版本不存在或内容摘要已变化；未替换为其他版本。请重新检查任务实例。')
      } else setVersionId(current => v.items.some(item => item.version_id === current) ? current : v.items[0]?.version_id || '')
    }).catch(err => {if (!controller.signal.aborted) setDetailError(message(err))}).finally(() => {if (!controller.signal.aborted) setDetailLoading(false)})
    return () => controller.abort()
  }, [selectedId, revision, refreshToken, requestedReference])
  const choose = (item: Resource) => {setRequestedReference(null); setSelectedId(item.resource_id); setVersionId(item.version_id); setComparison(null); setCompareId(''); setDeleteName(''); setCopyName(`${item.name} · 副本`); setForm(null)}
  const openTrial = (id: string) => {setTrialId(id); window.setTimeout(() => document.getElementById('native-resource-history')?.scrollIntoView({behavior: 'smooth', block: 'start'}), 30)}
  const selectNativeResource = (item: Resource) => {setKind(item.kind); setPage(1); setQuery(''); setTag(''); setAssetType(''); setFilters({query: '', tag: ''}); choose(item); reload()}
  const openForm = (base: Resource | null) => {setFormBase(base); setExpectedVersionId(base ? versions.reduce((latest, item) => item.revision > latest.revision ? item : latest, base).version_id : ''); setForm(base ? 'version' : 'new'); window.setTimeout(() => formRef.current?.scrollIntoView({behavior: 'smooth', block: 'start'}), 30)}
  const save = async (content: Content, uploads: PendingFile[]) => {
    setBusy(true); setTransferNotice('')
    try {
      const result = await api<Resource>(form === 'version' && formBase ? `/resources/${encodeURIComponent(formBase.resource_id)}/versions` : '/resources', {method: 'POST', body: pretty(form === 'version' && formBase ? {expected_version_id: expectedVersionId, content} : content)})
      if (uploads.length) {
        const uploaded = await uploadResourceFiles(refOf(result), uploads, setTransferProgress)
        if (uploaded.failures.length) {
          const note = `v${result.revision}（${result.version_id}）元数据已保存，已上传 ${uploaded.uploaded} 个文件，${uploaded.failures.length} 个失败。请在此版本的文件详情中重新选择文件补传，无需再次登记。${uploaded.failures.join('；')}`
          setTransferNotice(note); showNotice(note, true)
        } else showNotice(`已登记 v${result.revision} 并上传 ${uploaded.uploaded} 个文件；可在文件详情运行静态检查`)
      } else showNotice(content.kind === 'asset' || content.kind === 'adaptation' ? '资源元数据已登记，可在固定版本详情补传和检查文件' : '资源元数据已登记')
      setForm(null); setSelectedId(result.resource_id); setVersionId(result.version_id); setPage(1); reload()
    } finally {setBusy(false); setTransferProgress('')}
  }
  const act = async (action: () => Promise<void>) => {
    setBusy(true); setDetailError('')
    try {await action()} catch (err) {setDetailError(message(err)); showNotice(message(err), true)} finally {setBusy(false)}
  }
  const openCapabilityReference = (reference: Reference) => void act(async () => {
    const resource = await api<Resource>(`/resources/${encodeURIComponent(reference.resource_id)}/versions/${encodeURIComponent(reference.version_id)}`)
    if (!sameReference(resource, reference)) throw new Error('固定引用的内容摘要不一致，未切换到其他版本')
    setKind(resource.kind); setAssetType(''); setPage(1); setList(null); choose(resource); reload()
    window.setTimeout(() => document.getElementById('resource-details')?.scrollIntoView({behavior: 'smooth', block: 'start'}), 30)
  })
  const exportBundle = async () => {
    if (!selected) return
    const value = await api<unknown>(`/resources/${encodeURIComponent(selected.resource_id)}/export?version_id=${encodeURIComponent(selected.version_id)}`)
    const url = URL.createObjectURL(new Blob([pretty(value)], {type: 'application/json'}))
    const link = document.createElement('a'); link.href = url; link.download = `${selected.kind}-${selected.resource_id}-v${selected.revision}.metadata.json`; link.click(); window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    showNotice('已导出元数据依赖包，包内不包含资源文件')
  }
  const readImport = async (file?: File) => {
    setImportValue(null); setImportName(''); setError('')
    if (!file) return
    try {
      if (file.size > 2 * 1024 * 1024) throw new Error('元数据包需小于 2 MiB，请勿选择模型或资产文件')
      const parsed = JSON.parse(await file.text()) as unknown
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('请选择 JSON 元数据包对象')
      setImportValue(parsed); setImportName(file.name)
    } catch (err) {setError(`导入文件无效：${message(err)}`)}
  }
  return <div className="registry-center">
    {entry && navigation && <p className="generation-entry-notice" role="status">来自四路线索引：{navigation.task_name}。{entry.instance_ref ? `仅定位固定实例 ${entry.instance_ref.version_id}；尚未预检或创建作业。` : '此任务尚无可定位的有效固定实例。请先保存并验证实例；未选择其他资源。'}</p>}
    <div className="registry-heading"><div><h2>资产与场景登记</h2><p>用固定版本连接资产、引擎适配、场景、任务和实例。</p></div><div className="registry-actions"><button className="button secondary" disabled={loading || busy} onClick={reload}><RefreshCw size={15}/>刷新</button><button className="button primary" disabled={busy} onClick={() => openForm(null)}><Plus size={16}/>登记{kindName(kind)}</button></div></div>
    <div className="registry-notice"><Info size={18}/><p>支持元数据与依赖版本管理，以及资产、引擎适配文件的上传、完整性核对、静态检查和读回。文件静态检查不会自动获得执行资格。下方原生入口另支持 Panda 模板校验、采样和试运行。</p></div>
    <NativeResourceWorkbench selected={selected} busy={busy} onBusy={setBusy} onCreated={selectNativeResource} onTrial={id => {openTrial(id); reload()}} showNotice={showNotice}/>
    <div className="registry-tabs" aria-label="资源类型">{kinds.map(item => <button key={item.id} aria-pressed={kind === item.id} disabled={busy} onClick={() => {setKind(item.id); setPage(1); setSelectedId(''); setForm(null); setList(null); reload()}}>{item.name}</button>)}</div>
    <form className="registry-toolbar" onSubmit={event => {event.preventDefault(); if (!busy) {setFilters({query, tag}); setPage(1)}}}><label>搜索名称与说明<input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索资源" disabled={busy}/></label><label>标签<input value={tag} onChange={event => setTag(event.target.value)} placeholder="精确标签" disabled={busy}/></label>{kind === 'asset' && <label>资产类型<select aria-label="筛选资产类型" value={assetType} disabled={busy} onChange={event => {setAssetType(event.target.value as AssetType | ''); setPage(1)}}><option value="">全部类型</option>{Object.entries(assetTypes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>}<button type="submit" className="button secondary" disabled={busy}>查询</button><span className="registry-section-note">{kinds.find(item => item.id === kind)?.description}</span></form>
    {error && <p className="registry-error" role="alert">{error}</p>}
    {transferNotice && <p className="registry-error" role="alert">{transferNotice}</p>}
    {transferProgress && <p className="resource-files-progress" role="status"><LoaderCircle size={15} className="spin"/>{transferProgress}</p>}
    <div ref={formRef}>{form && <ResourceForm key={`${kind}-${form}-${formBase?.version_id || 'new'}`} kind={kind} base={formBase} busy={busy} onClose={() => setForm(null)} onSave={save}/>}</div>
    <div className="registry-layout">
      <section className="registry-panel" aria-label={`${kindName(kind)}列表`}><div className="registry-panel-header"><h3>{kindName(kind)}库</h3><span className="registry-count">{list?.total ?? 0} 条登记</span></div>{loading ? <div className="registry-loading" role="status"><LoaderCircle size={17} className="spin"/>正在加载…</div> : list?.items.length ? <>
          {(kind === 'asset' || kind === 'adaptation') && capabilityError && <div className="asset-capability-batch-error" role="alert"><p>本页能力摘要读取失败：{capabilityError}</p><button type="button" className="text-button" onClick={reloadCapabilities}>重试能力摘要</button></div>}
          <div className={kind === 'asset' || kind === 'adaptation' ? 'asset-capability-list' : 'registry-list'}>{list.items.map(item => item.kind === 'asset' || item.kind === 'adaptation' ? <AssetCapabilityCard key={capabilityKey(item)} resource={item} summary={capabilityPage[capabilityKey(item)] || null} loading={capabilityLoading} error={capabilityError} selected={selectedId === item.resource_id} busy={busy} onSelect={() => choose(item)} onRetry={reloadCapabilities} onOpenReference={openCapabilityReference}/> : <button key={item.resource_id} className="registry-item" aria-pressed={selectedId === item.resource_id} disabled={busy} onClick={() => choose(item)}><div className="registry-item-title"><strong>{item.name}</strong><small>v{item.revision}</small></div><p>{item.description || '暂无说明'}</p><div className="registry-chips"><span className="registry-chip pending">元数据登记</span>{item.source.origin === 'official' && <span className="registry-chip">官方来源声明 · 未核实</span>}{item.tags.map(value => <span className="registry-chip" key={value}>{value}</span>)}</div></button>)}</div>
        </> : <div className="registry-empty"><Box size={26}/><strong>暂无匹配的{kindName(kind)}</strong><p>登记来源和配置后，可在这里查看版本与依赖。</p></div>}
        <div className="registry-pagination"><span>第 {page} / {Math.max(1, list?.total_pages || 1)} 页</span><div className="registry-actions"><button className="button secondary" disabled={busy || loading || page <= 1} onClick={() => setPage(value => value - 1)}>上一页</button><button className="button secondary" disabled={busy || loading || page >= (list?.total_pages || 1)} onClick={() => setPage(value => value + 1)}>下一页</button></div></div>
      </section>
      <section className="registry-panel" id="resource-details" aria-label="资源详情"><div className="registry-panel-header"><h3>{selected?.name || '版本与依赖'}</h3>{selected && <span className="registry-chip">v{selected.revision}</span>}</div><div className="registry-panel-body">
        {detailError && <p className="registry-error" role="alert">{detailError}</p>}
        {detailLoading ? <div className="registry-loading" role="status"><LoaderCircle size={17} className="spin"/>正在读取版本…</div> : selected ? <>
          <label>查看版本<select aria-label="查看资源版本" value={selected.version_id} disabled={busy} onChange={event => {setRequestedReference(null); setVersionId(event.target.value); setComparison(null)}}>{versions.map(item => <option key={item.version_id} value={item.version_id}>v{item.revision} · {date(item.created_at)}</option>)}</select></label>
          <dl className="registry-metadata"><dt>类型</dt><dd>{kindName(selected.kind)}</dd><dt>资源 ID</dt><dd><code>{selected.resource_id}</code></dd><dt>版本 ID</dt><dd><code>{selected.version_id}</code></dd><dt>内容摘要</dt><dd><code>{selected.content_sha256}</code></dd><dt>来源</dt><dd>{selected.source.origin === 'official' ? '官方来源声明，尚未核实' : '自定义'}<br/>{selected.source.uri || '未填写 URI'}</dd><dt>上游版本</dt><dd>{selected.source.upstream_version || '未填写'}</dd><dt>许可证</dt><dd>{selected.source.license || '未填写'}</dd><dt>登记检查状态</dt><dd>{selected.validation?.reason || '仅登记元数据；文件与引擎未检查'}</dd>{selected.derived_from && <><dt>派生自</dt><dd>{selected.derived_from.resource_id} / {selected.derived_from.version_id}</dd></>}</dl>
          {selected.description && <p className="registry-section-note">{selected.description}</p>}
          {(selected.kind === 'asset' || selected.kind === 'adaptation') && <section aria-label="所选版本能力摘要"><div className="asset-capability-detail-header"><h4>此版本的能力与依赖</h4><button type="button" className="text-button" disabled={capabilityDetailLoading} onClick={reloadCapabilities}><RefreshCw size={13}/>刷新摘要</button></div>{capabilityDetailLoading ? <p className="asset-capability-loading" role="status"><LoaderCircle size={14} className="spin"/>正在读取固定版本的历史检查…</p> : capabilityDetailError ? <p className="registry-error" role="alert">{capabilityDetailError}</p> : selectedCapability && <AssetCapabilityDetails summary={selectedCapability} busy={busy} onOpenReference={openCapabilityReference}/>}</section>}
          <div className="registry-actions"><button className="button secondary" disabled={busy} onClick={() => openForm(selected)}><Plus size={14}/>基于此版本登记修改</button><button className="button secondary" disabled={busy} onClick={() => void act(exportBundle)}><Download size={14}/>导出元数据包 JSON（不含文件）</button></div>
          <ResourcePackageExport key={`package/${selected.resource_id}/${selected.version_id}`} resource={selected} busy={busy} onBusy={setBusy} showNotice={showNotice}/>
          <details><summary>查看配置与固定引用</summary><pre>{pretty(selected.data)}</pre></details>
          {(selected.kind === 'asset' || selected.kind === 'adaptation') && <ResourceFiles key={`${selected.resource_id}/${selected.version_id}`} resource={selected} busy={busy} onBusy={onAssetBusy} showNotice={showNotice}/>}
          {(selected.kind === 'asset' || selected.kind === 'adaptation') && <Suspense fallback={<p role="status">正在准备资产预览…</p>}><AssetPreview key={`asset-preview/${selected.resource_id}/${selected.version_id}`} resource={selected} busy={busy} onBusy={onAssetBusy} showNotice={showNotice}/></Suspense>}
          <details><summary>复制为独立资源</summary><p>保留配置和依赖，生成独立资源 ID 与派生来源记录。</p><div className="registry-form"><label className="registry-wide">副本名称<input value={copyName} onChange={event => setCopyName(event.target.value)} disabled={busy}/></label><div className="registry-wide"><button className="button secondary" disabled={busy || !copyName.trim()} onClick={() => void act(async () => {const result = await api<Resource>(`/resources/${encodeURIComponent(selected.resource_id)}/copies`, {method: 'POST', body: pretty({version_id: selected.version_id, name: copyName.trim()})}); choose(result); reload(); showNotice('已复制资源元数据')})}><Copy size={14}/>创建副本</button></div></div></details>
          <details><summary>版本比较</summary><p>比较所查看版本与同一资源的另一个版本。</p><div className="registry-form"><label>另一版本<select value={compareId} onChange={event => {setCompareId(event.target.value); setComparison(null)}} disabled={busy}><option value="">选择版本</option>{versions.filter(item => item.version_id !== selected.version_id).map(item => <option key={item.version_id} value={item.version_id}>v{item.revision}</option>)}</select></label><div className="registry-actions"><button className="button secondary" disabled={busy || !compareId || compareId === selected.version_id} onClick={() => void act(async () => {const value = await api<{changes: Change[]}>(`/resources/${encodeURIComponent(selected.resource_id)}/compare?left=${encodeURIComponent(selected.version_id)}&right=${encodeURIComponent(compareId)}`); setComparison(value.changes)})}><GitCompareArrows size={14}/>比较</button></div></div>{comparison && (comparison.length ? <div className="registry-table-wrap"><table className="registry-table"><thead><tr><th>字段</th><th>查看版本</th><th>另一版本</th></tr></thead><tbody>{comparison.map((change, index) => <tr key={`${change.path}-${index}`}><td>{change.path}</td><td><code>{pretty(change.before) ?? '未定义'}</code></td><td><code>{pretty(change.after) ?? '未定义'}</code></td></tr>)}</tbody></table></div> : <p>两个版本没有内容差异。</p>)}</details>
          <details><summary>被引用情况 · {references.length + externalReferences.length} 项</summary>{references.length > 0 && <div className="registry-ref-list">{references.map((item, index) => <p key={index} className="registry-section-note">{kindName(item.source.kind)} {item.source.resource_id} · {item.source.version_id}<br/>字段：{item.path}</p>)}</div>}{externalReferences.map(item => <div className="native-external-ref" key={`${item.owner_kind}-${item.owner_id}-${item.version_id}`}><p>外部引用：{item.owner_kind === 'resource_trial' ? '原生试运行（resource_trial）' : item.owner_kind}<br/><code>{item.owner_id}</code><br/>受保护版本：<code>{item.version_id}</code></p>{item.owner_kind === 'resource_trial' && <button className="button secondary" disabled={busy} onClick={() => openTrial(item.owner_id)}>查看引用的试运行</button>}</div>)}{!references.length && !externalReferences.length && <p>当前没有其他资源版本或外部试运行引用此资源。删除时服务端会再次检查。</p>}</details>
          <details><summary>删除资源登记</summary><div className="registry-delete"><p>删除此资源及全部版本的元数据。已有引用会阻止删除；导出的元数据包不包含实际资产文件。</p>{references.length + externalReferences.length > 0 ? <p>有 {references.length} 项资源引用、{externalReferences.length} 项外部试运行引用，暂不能删除。请先处理资源依赖或删除相应试运行记录。</p> : <><label>输入名称「{selected.name}」确认<input value={deleteName} onChange={event => setDeleteName(event.target.value)} disabled={busy} autoComplete="off"/></label><div><button className="button danger" disabled={busy || deleteName !== selected.name} onClick={() => void act(async () => {await api(`/resources/${encodeURIComponent(selected.resource_id)}`, {method:'DELETE'}); setSelectedId(''); setForm(null); reload(); showNotice('已删除资源登记')})}><Trash2 size={14}/>删除登记及版本</button></div></>}</div></details>
        </> : !detailError && <div className="registry-empty"><FileJson size={26}/><strong>选择一个资源</strong><p>查看固定版本、来源、配置与引用关系。</p></div>}
      </div></section>
    </div>
    {selected?.kind === 'scene' && !detailLoading && <Suspense fallback={<p role="status">正在准备场景组合编辑器…</p>}><SceneEditor key={`scene-editor/${selected.resource_id}/${selected.version_id}`} resource={selected} expectedVersionId={versions.reduce((latest, item) => item.revision > latest.revision ? item : latest, selected).version_id} busy={busy} onBusy={setBusy} onSaved={selectNativeResource} showNotice={showNotice}/></Suspense>}
    <ComposedTaskPanel resource={detailLoading ? null : selected} busy={busy} onBusy={setBusy} onSaved={selectNativeResource} onChanged={reload} showNotice={showNotice} revision={revision + refreshToken}/>
    {selected?.kind === 'instance' && !detailLoading && <ResourceEvaluationPanel key={`evaluation-${selected.version_id}`} resource={selected} busy={busy} onBusy={setBusy} showNotice={showNotice}/>}
    {selected?.kind === 'instance' && !detailLoading && <div id="resource-generation-entry" className="generation-entry-target"><ResourceGenerationPanel key={selected.version_id} resource={selected} busy={busy} onBusy={setBusy} onChanged={reload} showNotice={showNotice}/></div>}
    <NativeResourceHistory busy={busy} onBusy={setBusy} showNotice={showNotice} revision={revision + refreshToken} trialId={trialId} onSelect={setTrialId} onDeleted={reload}/>
    <ResourceByteGC busy={busy} onBusy={setBusy} revision={revision + refreshToken}/>
    <ResourcePackageImport busy={busy} onBusy={setBusy} showNotice={showNotice} onImported={selectNativeResource}/>
    <section className="registry-panel"><div className="registry-panel-header"><h3>导入元数据依赖包 JSON（不含文件）</h3><Upload size={18}/></div><div className="registry-panel-body"><p className="registry-section-note">选择本平台导出的 JSON 包。服务端检查内容摘要及依赖关系，并复用已存在的版本；包内资源仍为未验证状态，不会下载或加载文件。</p><div className="registry-toolbar"><label>选择元数据包 JSON<input className="registry-file-input" type="file" accept=".json,application/json" disabled={busy} onChange={event => void readImport(event.target.files?.[0])}/></label><button className="button secondary" disabled={busy || !importValue} onClick={() => void act(async () => {const result = await api<{roots: Resource[]; imported_versions: number; existing_versions: number}>('/resources/import', {method:'POST', body: pretty(importValue)}); setImportValue(null); setImportName(''); if (result.roots[0]) selectNativeResource(result.roots[0]); else reload(); showNotice(`已导入 ${result.imported_versions} 个版本，复用 ${result.existing_versions} 个已有版本`)})}><Upload size={14}/>导入元数据包{importName ? ` ${importName}` : ''}</button></div></div></section>
  </div>
}
