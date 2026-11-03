import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { CheckCircle2, Database, Download, GitBranch, LoaderCircle, Plus, RefreshCw, X } from 'lucide-react'
import { api } from './api'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from './workspace-navigation'
import { DataReturnLink, useDataDraft } from './data-workspace-state'
import './data-workspace.css'
import PublishedDatasetLinker, { ManagedDatasetStatus } from './PublishedDatasetLinker'
import type { ManagedVersion } from './PublishedDatasetLinker'
import './registry.css'
import OfficialAcquisitionPanel from './OfficialAcquisitionPanel'
import { RolloutStatus } from './ModelGenerationPanel'
import type { RolloutVersion } from './ModelGenerationPanel'
import type { GenerationNavigation } from './generation-navigation'

type Purpose = 'PRETRAIN' | 'FINETUNE' | 'VALIDATION' | 'EVALUATION' | 'OTHER'
type Split = 'TRAIN' | 'DEV' | 'TEST' | ''
type DataFile = {path: string; sha256: string | null; size_bytes: number | null; format: string}
type OfficialSource = {id: string; name: string; benchmark_id: string; task_ids: string[]; robot_ids: string[]; control_modes: string[]; release_revision: string | null; publisher: string; source_url: string; files: DataFile[]}
type Descriptor = {schema_version: string; scope: {kind: string; benchmark_id: string | null; task_ids: string[]; robot_ids: string[]; control_modes: string[]}; publication: {kind: string; publisher: string; source_url: string | null; release_revision: string | null; official_source_id: string | null; claimed_official: boolean; evidence: unknown}; process: {kind: string; method_id: string; parameters: Record<string, unknown>; parent_version_ids: string[]}; usage: {declared_purposes: Purpose[]; platform_purposes: Purpose[]; declared_split: Split | null; platform_split: Split | null}; files: DataFile[]; lineage: {family_ids: string[]; assurance: string}}
type Version = ManagedVersion & {rollout_binding?: RolloutVersion['rollout_binding']; official_binding?: {file_name: string}; id: string; asset_id: string; version: number; created_at: string; descriptor_sha256: string; archived: boolean; availability: string; integrity: string; readability: string; task_result: string; descriptor: Descriptor; managed_dataset?: {dataset_id: string; manifest_sha256: string}}
type DataAsset = {id: string; name: string; description: string; created_at: string; latest_version: Version; versions?: Version[]}
type Page = {items: DataAsset[]; total: number; page: number; pages: number}
type Props = {navigation?: GenerationNavigation | null; showNotice: (message: string, error?: boolean) => void; refreshToken?: number}
const purposeNames: Record<Purpose, string> = {PRETRAIN: '预训练', FINETUNE: '微调', VALIDATION: '验证', EVALUATION: '评测', OTHER: '其他'}
const publicationNames: Record<string, string> = {OFFICIAL_RELEASE: '官方发布来源', CUSTOM_SOURCE: '自定义来源', PLATFORM_DERIVED: '平台派生数据'}
const processNames: Record<string, string> = {ORIGINAL: '原始来源', REGISTRATION: '来源登记', DIRECT_IMPORT: '直接导入登记', GENERATION: '原生数据生成', CONVERSION: '格式转换', REPLAY: '动作重放', AUGMENTATION: '数据扩增', COMPOSITION: '组合数据'}
const splitNames: Record<string, string> = {TRAIN: '训练集', DEV: '开发集', TEST: '测试集'}
const statusNames: Record<string, string> = {REGISTERED: '仅已登记', NOT_CHECKED: '未检查', AVAILABLE: '文件可用', MISSING: '文件缺失', CORRUPT: '文件损坏', UNKNOWN: '未连接存储', PASSED: '已通过', FAILED: '未通过', NATIVE_SUCCESS_VERIFIED: '原生成功已验证', MISSING_OR_CHANGED: '原文件缺失或变化', NOT_SUPPORTED: '尚未适配'}
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败'
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const values = (value: string) => [...new Set(value.split(/[,，\n]/).map(item => item.trim()).filter(Boolean))]
const purposesLabel = (items: Purpose[]) => items.map(item => purposeNames[item] || item).join('、') || '未指定'
const date = (value: string) => new Date(value).toLocaleString('zh-CN', {hour12: false})
type CompositionSelection = {version_id: string; episode_ids?: string[]}
type SelectedBatch = {key: number; name: string; version: number; datasetId: string; count: number; selection: CompositionSelection}
type CompositionEpisode = {id?: string; episode_id?: string; candidate_id?: string; T?: number; steps?: number}
type CompositionDataset = {id: string; task_id: string; split: string; profile?: unknown; native_success_verified?: boolean; episodes: CompositionEpisode[]}
type CompositionPreview = {preview_sha256: string; compatible: boolean; selected_episodes: number; unique_episodes: number; duplicate_episodes: number; independent_sources: number; total_uncompressed_bytes: number; compatibility: {task_id: string; profile: unknown; split: string}; parents: {version_id: string; dataset_id: string; descriptor_sha256: string; manifest_sha256: string}[]; episodes: {fingerprint: string; sources: {version_id: string; dataset_id: string; candidate_id: string; episode_sha256: string}[]}[]}
type CompositionOperation = {id: string; status: 'QUEUED'|'RUNNING'|'PUBLISHING'|'READY'|'FAILED'; dataset_id?: string; asset_id?: string; version_id?: string; error?: string; preview?: CompositionPreview}
const managedDataset = (version: Version) => version.managed_binding || version.managed_dataset
const episodeIdentity = (episode: CompositionEpisode) => episode.id || episode.episode_id || episode.candidate_id || ''
const compositionActive = (operation: CompositionOperation | null) => operation?.status === 'QUEUED' || operation?.status === 'RUNNING' || operation?.status === 'PUBLISHING'
const compositionNeedsRecovery = (operation: CompositionOperation | null) => operation?.status === 'PUBLISHING' && !!operation.error
const compositionStatus = {QUEUED: '等待组合发布', RUNNING: '正在复制、核验并发布', PUBLISHING: '正在关联组合资产版本', READY: '组合数据集已发布', FAILED: '组合发布失败'}

function DatasetComposition({busy, revision, showNotice, onPublished}: {busy: boolean; revision: number; showNotice: Props['showNotice']; onPublished: (operation: CompositionOperation) => void}) {
  const [items, setItems] = useState<DataAsset[]>([])
  const [loading, setLoading] = useState(true)
  const [listError, setListError] = useState('')
  const [listRevision, setListRevision] = useState(0)
  const [versionId, setVersionId] = useDataDraft('composition:versionId', '')
  const [dataset, setDataset] = useState<CompositionDataset | null>(null)
  const [datasetLoading, setDatasetLoading] = useState(false)
  const [datasetError, setDatasetError] = useState('')
  const [scope, setScope] = useDataDraft<'all'|'episodes'>('composition:scope', 'all')
  const [episodeIds, setEpisodeIds] = useDataDraft<string[]>('composition:episodeIds', [])
  const [name, setName] = useDataDraft('composition:name', '组合数据集')
  const [selected, setSelected] = useDataDraft<SelectedBatch[]>('composition:selected', [])
  const [preview, setPreview] = useState<CompositionPreview | null>(null)
  const [operation, setOperation] = useDataDraft<CompositionOperation | null>('composition:operation', null)
  const [requesting, setRequesting] = useState(false)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const sequence = useRef(0)
  const keys = useRef(new Map<string, string>())
  const announced = useRef('')
  const callbacks = useRef({onPublished, showNotice})
  callbacks.current = {onPublished, showNotice}
  const locked = busy || requesting || compositionActive(operation)
  const asset = items.find(item => item.latest_version.id === versionId)
  const datasetId = asset ? managedDataset(asset.latest_version)?.dataset_id || '' : ''

  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setListError('')
    const read = async () => {
      const first = await api<Page>('/data-assets?page=1&page_size=100', {signal: controller.signal})
      const all = [...first.items]
      for (let page = 2; page <= first.pages; page++) {
        const next = await api<Page>(`/data-assets?page=${page}&page_size=100`, {signal: controller.signal})
        all.push(...next.items)
      }
      if (controller.signal.aborted) return
      const managed = all.filter(item => managedDataset(item.latest_version) && !item.latest_version.archived)
      setItems(managed)
      setVersionId(current => managed.some(item => item.latest_version.id === current) ? current : '')
    }
    void read().catch(err => {if (!controller.signal.aborted) setListError(message(err))}).finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [revision, listRevision])

  useEffect(() => {
    setDataset(null); setDatasetError('')
    if (!datasetId) {setDatasetLoading(false); return}
    const controller = new AbortController(); setDatasetLoading(true)
    void api<CompositionDataset>(`/datasets/${encodeURIComponent(datasetId)}`, {signal: controller.signal}).then(result => {if (!controller.signal.aborted) setDataset(result)}).catch(err => {if (!controller.signal.aborted) setDatasetError(message(err))}).finally(() => {if (!controller.signal.aborted) setDatasetLoading(false)})
    return () => controller.abort()
  }, [datasetId, versionId, listRevision])

  const operationId = operation?.id
  useEffect(() => {
    if (!operationId || !compositionActive(operation) || compositionNeedsRecovery(operation)) return
    const controller = new AbortController(); let timer = 0
    const poll = async () => {
      let keepPolling = true
      try {
        const result = await api<CompositionOperation>(`/data-asset-compositions/${encodeURIComponent(operationId)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        setOperation(result); setPollError(''); keepPolling = compositionActive(result) && !compositionNeedsRecovery(result)
      } catch (err) {if (!controller.signal.aborted) setPollError(message(err))}
      if (!controller.signal.aborted && keepPolling) timer = window.setTimeout(() => void poll(), 2000)
    }
    void poll()
    return () => {controller.abort(); window.clearTimeout(timer)}
  }, [operationId, operation?.status, operation?.error])

  useEffect(() => {
    if (operation?.status === 'FAILED') keys.current.clear()
    if (!operation || operation.status !== 'READY' || announced.current === operation.id) return
    announced.current = operation.id
    callbacks.current.onPublished(operation)
    callbacks.current.showNotice('组合数据集已发布，重复轨迹已去重并保留父版本血缘')
  }, [operation])

  const invalidate = () => {setPreview(null); setError(''); setOperation(null); setPollError('')}
  const add = () => {
    if (!asset || !dataset || dataset.id !== datasetId || (scope === 'episodes' && !episodeIds.length)) return
    invalidate()
    setSelected(previous => [...previous, {key: ++sequence.current, name: asset.name, version: asset.latest_version.version, datasetId: dataset.id, count: scope === 'all' ? dataset.episodes.length : episodeIds.length, selection: {version_id: versionId, ...(scope === 'episodes' ? {episode_ids: [...episodeIds]} : {})}}])
  }
  const inspect = async (event: FormEvent) => {
    event.preventDefault(); invalidate(); setRequesting(true)
    try {setPreview(await api<CompositionPreview>('/data-asset-compositions/preview', {method: 'POST', body: JSON.stringify({name: name.trim(), selections: selected.map(item => item.selection)})}))}
    catch (err) {setError(message(err))} finally {setRequesting(false)}
  }
  const publish = async () => {
    if (!preview?.compatible) return
    setRequesting(true); setError(''); setPollError('')
    const body = JSON.stringify({name: name.trim(), selections: selected.map(item => item.selection), preview_sha256: preview.preview_sha256})
    let key = keys.current.get(body)
    if (!key) {key = crypto.randomUUID(); keys.current.set(body, key)}
    try {setOperation(await api<CompositionOperation>('/data-asset-compositions', {method: 'POST', headers: {'Idempotency-Key': key}, body}))}
    catch (err) {setError(message(err))} finally {setRequesting(false)}
  }
  const recover = async () => {
    if (!operation || !compositionNeedsRecovery(operation)) return
    setRequesting(true); setError(''); setPollError('')
    try {setOperation(await api<CompositionOperation>(`/data-asset-compositions/${encodeURIComponent(operation.id)}/retry`, {method: 'POST', body: '{}'}))}
    catch (err) {setError(message(err))} finally {setRequesting(false)}
  }

  return <section className="registry-panel" aria-label="组合托管数据集">
    <div className="registry-panel-header"><h3>组合托管数据集</h3><span className="registry-chip">选择 → 核验 → 发布</span></div>
    <div className="registry-panel-body">
      <p>从已关联的托管批次中选择整批或部分轨迹，发布为可回放、可导出的独立数据集。仅接收已验证原生成功、任务、profile、字段结构及数据划分一致的轨迹。</p>
      <form className="registry-composition-form" onSubmit={event => void inspect(event)}>
        <label>组合名称<input required maxLength={200} value={name} disabled={locked} onChange={event => {setName(event.target.value); invalidate()}}/></label>
        <div className="registry-composition-picker">
          <div className="registry-actions"><label>托管批次<select aria-label="组合托管批次" value={versionId} disabled={locked || loading} onChange={event => {setVersionId(event.target.value); setEpisodeIds([]); setScope('all')}}><option value="">选择一个已关联的托管批次</option>{items.map(item => {const available = item.latest_version.current_availability || item.latest_version.availability; return <option key={item.latest_version.id} value={item.latest_version.id} disabled={available !== 'AVAILABLE'}>{item.name} · v{item.latest_version.version} · {item.latest_version.descriptor.scope.task_ids.join('、') || '任务未声明'}{available !== 'AVAILABLE' ? ` · ${statusNames[available] || available}` : ''}</option>})}</select></label><button type="button" className="button secondary" disabled={locked || loading} onClick={() => setListRevision(value => value + 1)}><RefreshCw size={14}/>刷新批次</button></div>
          {listError && <p className="registry-error" role="alert">托管批次读取失败：{listError}</p>}
          {loading ? <p role="status">正在读取托管批次…</p> : !items.length && !listError && <p className="registry-section-note">暂无已关联的托管批次。先在下方关联已发布数据集，再刷新批次列表。</p>}
          {datasetError && <p className="registry-error" role="alert">批次清单读取失败：{datasetError}</p>}
          {datasetLoading && <p role="status">正在读取批次轨迹…</p>}
          {dataset && dataset.id === datasetId && <>
            <div className="registry-chips"><span className="registry-chip">{dataset.episodes.length} 条轨迹</span><span className="registry-chip">{dataset.task_id}</span><span className="registry-chip">{splitNames[dataset.split] || dataset.split}</span><span className={`registry-chip ${dataset.native_success_verified ? 'verified' : 'pending'}`}>{dataset.native_success_verified ? '清单记录原生成功' : '原生成功需服务端核验'}</span></div>
            <div className="registry-tabs" aria-label="轨迹选择范围"><button type="button" disabled={locked} aria-pressed={scope === 'all'} onClick={() => setScope('all')}>选择整批</button><button type="button" disabled={locked} aria-pressed={scope === 'episodes'} onClick={() => setScope('episodes')}>指定轨迹</button></div>
            {scope === 'episodes' && <fieldset className="registry-composition-episodes"><legend>选择轨迹 · 已选 {episodeIds.length} / {dataset.episodes.length}</legend><div className="registry-actions"><button type="button" className="text-button" disabled={locked} onClick={() => setEpisodeIds(dataset.episodes.map(episodeIdentity).filter(Boolean))}>全选轨迹</button><button type="button" className="text-button" disabled={locked} onClick={() => setEpisodeIds([])}>清空轨迹选择</button></div><div className="registry-checks">{dataset.episodes.map((episode, index) => {const id = episodeIdentity(episode); return <label key={id || index}><input type="checkbox" disabled={locked || !id} checked={episodeIds.includes(id)} onChange={event => setEpisodeIds(previous => event.target.checked ? [...previous, id] : previous.filter(value => value !== id))}/><span>轨迹 {index + 1} · <code>{id || '缺少轨迹 ID'}</code>{(episode.T || episode.steps) ? ` · ${episode.T || episode.steps} 步` : ''}</span></label>})}</div></fieldset>}
            <div className="registry-actions"><button type="button" className="button secondary" disabled={locked || !dataset.episodes.length || (scope === 'episodes' && !episodeIds.length)} onClick={add}><Plus size={14}/>加入组合 · {scope === 'all' ? dataset.episodes.length : episodeIds.length} 条</button><small>允许重复加入；相同内容的轨迹发布时只保留一份。</small></div>
          </>}
        </div>
        {selected.length > 0 && <div className="registry-table-wrap"><table className="registry-table"><caption>待组合选择 · {selected.length} 项</caption><thead><tr><th>托管批次</th><th>选择范围</th><th>操作</th></tr></thead><tbody>{selected.map(item => <tr key={item.key}><td>{item.name} · v{item.version}<br/><small>{item.datasetId}</small></td><td>{item.selection.episode_ids ? <details><summary>指定 {item.count} 条轨迹</summary><pre>{item.selection.episode_ids.join('\n')}</pre></details> : `整批 · ${item.count} 条轨迹`}</td><td><button type="button" className="text-button" disabled={locked} aria-label={`移除 ${item.name} 的第 ${selected.indexOf(item) + 1} 项选择`} onClick={() => {setSelected(previous => previous.filter(value => value.key !== item.key)); invalidate()}}>移除</button></td></tr>)}</tbody></table></div>}
        <div className="registry-actions"><button type="submit" className="button secondary" disabled={locked || !name.trim() || !selected.length}>{requesting ? <LoaderCircle size={15} className="spin"/> : <CheckCircle2 size={15}/>}检查兼容性与去重</button><span className="registry-section-note">{selected.length ? '修改名称或组合内容后需重新检查。' : '加入至少一个批次或一条轨迹后可预览。'}</span></div>
      </form>
      {error && <p className="registry-error" role="alert">{error}</p>}
      {preview && <div className="registry-composition-preview">
        <strong><CheckCircle2 size={17}/>{preview.compatible ? '兼容检查通过 · 原生成功已核验' : '兼容检查未通过'}</strong>
        <dl className="registry-composition-counts"><div><dt>选择轨迹</dt><dd>{preview.selected_episodes}</dd></div><div><dt>去重后轨迹</dt><dd>{preview.unique_episodes}</dd></div><div><dt>重复轨迹</dt><dd>{preview.duplicate_episodes}</dd></div><div><dt>独立来源</dt><dd>{preview.independent_sources}</dd></div></dl>
        <p className="registry-section-note">重复选择不会增加独立来源。发布将保留每条轨迹的父版本与内容摘要；预计未压缩数据量 {(preview.total_uncompressed_bytes / 1024 ** 2).toFixed(1)} MiB。</p>
        <dl className="registry-metadata"><dt>任务</dt><dd>{preview.compatibility.task_id}</dd><dt>数据划分</dt><dd>{splitNames[preview.compatibility.split] || preview.compatibility.split}</dd></dl>
        <details><summary>核对 profile、结构兼容性与冻结父版本</summary><pre>{pretty({compatibility: preview.compatibility, parents: preview.parents, preview_sha256: preview.preview_sha256})}</pre></details>
        {preview.duplicate_episodes > 0 && <details><summary>重复轨迹的来源</summary><pre>{pretty(preview.episodes.filter(episode => episode.sources.length > 1))}</pre></details>}
        <div><button className="button primary" disabled={locked || !preview.compatible || !!operation} onClick={() => void publish()}><GitBranch size={15}/>发布组合数据集</button></div>
      </div>}
      {operation && <div className={`registry-composition-result ${operation.status === 'FAILED' ? 'failed' : ''}`} role="status">
        <strong>{compositionActive(operation) && !compositionNeedsRecovery(operation) && <LoaderCircle size={16} className="spin"/>}{compositionNeedsRecovery(operation) ? '组合文件已保存，资产关联需要恢复' : compositionStatus[operation.status]}</strong><small>操作 ID：{operation.id}</small>
        {compositionActive(operation) && !compositionNeedsRecovery(operation) && <p>发布完成后可查看真实轨迹及导出文件。</p>}
        {compositionNeedsRecovery(operation) && <><p className="registry-error">{operation.error}</p><div><button className="button secondary" disabled={busy || requesting} onClick={() => void recover()}>{requesting ? <LoaderCircle size={15} className="spin"/> : <RefreshCw size={15}/>}恢复发布</button></div></>}
        {pollError && <p className="registry-error">状态读取暂时失败：{pollError}。正在自动重试，已提交的组合操作会继续。</p>}
        {operation.status === 'FAILED' && <p className="registry-error">{operation.error || '发布未完成，请重新检查兼容性后再试。'}</p>}
        {operation.status === 'READY' && operation.dataset_id && <><p>数据集：<code>{operation.dataset_id}</code></p><div className="registry-actions"><a className="button secondary" href={`/api/datasets/${encodeURIComponent(operation.dataset_id)}/download`}><Download size={14}/>下载组合 ZIP</a><button className="button secondary" onClick={() => navigateWorkspace('data', 'datasets', {dataset_id: operation.dataset_id, return_view: 'sources'})}>查看回放与训练格式导出</button></div></>}
      </div>}
    </div>
  </section>
}

function PurposeFields({label, selected, onChange, disabled}: {label: string; selected: Purpose[]; onChange: (value: Purpose[]) => void; disabled: boolean}) {
  return <fieldset className="registry-wide"><legend>{label}</legend><div className="registry-checks">{(Object.entries(purposeNames) as [Purpose, string][]).map(([value, name]) => <label key={value}><input type="checkbox" checked={selected.includes(value)} disabled={disabled} onChange={event => onChange(event.target.checked ? [...selected, value] : selected.filter(item => item !== value))}/>{name}</label>)}</div></fieldset>
}

function SplitField({label, value, onChange, disabled}: {label: string; value: Split; onChange: (value: Split) => void; disabled: boolean}) {
  return <label>{label}<select value={value} onChange={event => onChange(event.target.value as Split)} disabled={disabled}><option value="">未指定</option>{Object.entries(splitNames).map(([id, name]) => <option value={id} key={id}>{name}</option>)}</select></label>
}

function RegistrationForm({sources, busy, onSave, onClose, requestedSourceId}: {requestedSourceId?: string; sources: OfficialSource[]; busy: boolean; onSave: (payload: unknown) => Promise<void>; onClose: () => void}) {
  const [mode, setMode] = useDataDraft<'official' | 'custom'>('registration:mode' + (requestedSourceId || 'custom'), requestedSourceId || sources.length ? 'official' : 'custom')
  const [sourceId, setSourceId] = useDataDraft('registration:sourceId' + (requestedSourceId || 'custom'), requestedSourceId ? sources.find(item => item.id === requestedSourceId)?.id || '' : sources[0]?.id || '')
  const [name, setName] = useDataDraft('registration:name' + (requestedSourceId || 'custom'), sources.find(item => item.id === requestedSourceId)?.name || '')
  const [description, setDescription] = useDataDraft('registration:description' + (requestedSourceId || 'custom'), '')
  const [publisher, setPublisher] = useDataDraft('registration:publisher' + (requestedSourceId || 'custom'), '')
  const [url, setUrl] = useDataDraft('registration:url' + (requestedSourceId || 'custom'), '')
  const [release, setRelease] = useDataDraft('registration:release' + (requestedSourceId || 'custom'), '')
  const [benchmark, setBenchmark] = useDataDraft('registration:benchmark' + (requestedSourceId || 'custom'), '')
  const [tasks, setTasks] = useDataDraft('registration:tasks' + (requestedSourceId || 'custom'), '')
  const [robots, setRobots] = useDataDraft('registration:robots' + (requestedSourceId || 'custom'), '')
  const [controls, setControls] = useDataDraft('registration:controls' + (requestedSourceId || 'custom'), '')
  const [claimedOfficial, setClaimedOfficial] = useDataDraft('registration:claimedOfficial' + (requestedSourceId || 'custom'), false)
  const [declaredPurposes, setDeclaredPurposes] = useDataDraft<Purpose[]>('registration:declaredPurposes' + (requestedSourceId || 'custom'), [])
  const [declaredSplit, setDeclaredSplit] = useDataDraft<Split>('registration:declaredSplit' + (requestedSourceId || 'custom'), '')
  const [purposes, setPurposes] = useDataDraft<Purpose[]>('registration:purposes' + (requestedSourceId || 'custom'), [])
  const [split, setSplit] = useDataDraft<Split>('registration:split' + (requestedSourceId || 'custom'), '')
  const [files, setFiles] = useDataDraft<DataFile[]>('registration:files' + (requestedSourceId || 'custom'), [])
  const [error, setError] = useState('')
  const source = sources.find(item => item.id === sourceId)
  const updateFile = (index: number, change: Partial<DataFile>) => setFiles(previous => previous.map((item, position) => position === index ? {...item, ...change, ...('sha256' in change ? {sha256: change.sha256?.toLowerCase() || null} : {})} : item))
  const submit = async (event: FormEvent) => {
    event.preventDefault(); setError('')
    try {
      if (mode === 'official' && !source) throw new Error('请选择一个已登记的官方来源')
      await onSave({name: name.trim(), description: description.trim(), purposes, split: split || null, ...(mode === 'official' ? {official_source_id: sourceId} : {custom_source: {publisher: publisher.trim(), source_url: url.trim() || null, release_revision: release.trim() || null, claimed_official: claimedOfficial, benchmark_id: benchmark.trim() || null, task_ids: values(tasks), robot_ids: values(robots), control_modes: values(controls), declared_purposes: declaredPurposes, declared_split: declaredSplit || null, files}})})
    } catch (err) {setError(message(err))}
  }
  return <section id="official-source-entry" className="registry-panel registry-form-card generation-entry-target"><div className="registry-panel-header"><h3>登记数据资产</h3><button className="text-button" disabled={busy} onClick={onClose} aria-label="关闭数据登记表单"><X size={17}/></button></div><div className="registry-panel-body">
    {requestedSourceId && !sources.some(item => item.id === requestedSourceId) && <p className="registry-error" role="alert">指定官方来源 {requestedSourceId} 已不在目录中；未选择其他来源。请刷新目录或手动选择。</p>}
    <p className="registry-section-note">登记来源、文件描述和用途。保存不会下载文件，也不会产生可读性或任务成功的检查结果。</p>
    {error && <p className="registry-error" role="alert">{error}</p>}
    <form className="registry-form" onSubmit={event => void submit(event)}>
      <label>名称<input required maxLength={200} value={name} disabled={busy} onChange={event => setName(event.target.value)}/></label><label>来源方式<select value={mode} disabled={busy} onChange={event => setMode(event.target.value as 'official' | 'custom')}><option value="official" disabled={!sources.length}>选择官方发布来源</option><option value="custom">登记自定义来源</option></select></label>
      <label className="registry-wide">说明<textarea value={description} disabled={busy} onChange={event => setDescription(event.target.value)}/></label>
      {mode === 'official' ? <><label className="registry-wide">官方来源<select value={sourceId} disabled={busy} required onChange={event => {setSourceId(event.target.value); if (!name) setName(sources.find(item => item.id === event.target.value)?.name || '')}}><option value="">请选择</option>{sources.map(item => <option key={item.id} value={item.id}>{item.name} · {item.benchmark_id}</option>)}</select></label>{source && <div className="registry-wide"><dl className="registry-metadata"><dt>发布者</dt><dd>{source.publisher}</dd><dt>发布版本</dt><dd>{source.release_revision || '未记录'}</dd><dt>来源地址</dt><dd>{source.source_url}</dd><dt>声明范围</dt><dd>{source.task_ids.length} 个任务 · {source.robot_ids.join('、') || '本体未声明'} · {source.files.length} 项文件描述</dd></dl><p className="registry-section-note">官方来源身份与平台检查分开记录；选择官方来源不表示数据已在本地下载或验收。</p></div>}</> : <>
        <label>发布者<input value={publisher} disabled={busy} onChange={event => setPublisher(event.target.value)}/></label><label>来源 URL<input type="url" value={url} disabled={busy} onChange={event => setUrl(event.target.value)} placeholder="https://…"/></label><label>发布版本 / revision<input value={release} disabled={busy} onChange={event => setRelease(event.target.value)}/></label><label>Benchmark ID（可选）<input value={benchmark} disabled={busy} onChange={event => setBenchmark(event.target.value)} placeholder="例如 libero"/></label><label>任务 ID（逗号分隔）<input value={tasks} disabled={busy} onChange={event => setTasks(event.target.value)}/></label><label>机器人 ID（逗号分隔）<input value={robots} disabled={busy} onChange={event => setRobots(event.target.value)}/></label><label>控制模式（逗号分隔）<input value={controls} disabled={busy} onChange={event => setControls(event.target.value)}/></label><div className="registry-checks"><label><input type="checkbox" checked={claimedOfficial} disabled={busy} onChange={event => setClaimedOfficial(event.target.checked)}/>来源声明为官方（尚未核实）</label><small>该声明不会将自定义来源升级为官方发布记录。</small></div>
        <PurposeFields label="来源声明的用途" selected={declaredPurposes} onChange={setDeclaredPurposes} disabled={busy}/><SplitField label="来源声明的划分" value={declaredSplit} onChange={setDeclaredSplit} disabled={busy}/>
        <details className="registry-wide"><summary>文件清单 · {files.length} 项（可选）</summary><p>只记录文件描述。路径应为数据包内相对路径；未核实的摘要和大小可以留空。</p>{files.map((file, index) => <fieldset key={index} className="registry-form"><legend>文件 {index + 1}</legend><label>相对路径<input required value={file.path} disabled={busy} onChange={event => updateFile(index, {path: event.target.value})} placeholder="episodes/demo_001.hdf5"/></label><label>格式<input value={file.format} disabled={busy} onChange={event => updateFile(index, {format: event.target.value})} placeholder="hdf5"/></label><label>SHA-256（可选）<input pattern="[a-fA-F0-9]{64}" value={file.sha256 || ''} disabled={busy} onChange={event => updateFile(index, {sha256: event.target.value || null})}/></label><label>字节数（可选）<input type="number" min={0} step={1} value={file.size_bytes ?? ''} disabled={busy} onChange={event => updateFile(index, {size_bytes: event.target.value ? Number(event.target.value) : null})}/></label><button type="button" className="text-button" disabled={busy} onClick={() => setFiles(current => current.filter((_, position) => position !== index))}>移除此文件描述</button></fieldset>)}<button type="button" className="button secondary" disabled={busy} onClick={() => setFiles(current => [...current, {path: '', sha256: null, size_bytes: null, format: 'unknown'}])}><Plus size={14}/>添加文件描述</button></details>
      </>}
      <PurposeFields label="平台计划用途" selected={purposes} onChange={setPurposes} disabled={busy}/><SplitField label="平台计划划分" value={split} onChange={setSplit} disabled={busy}/><p className="registry-section-note">计划用途和划分不会覆盖来源声明；冲突或同源划分风险由服务端校验。</p>
      <div className="registry-actions registry-wide"><button type="submit" className="button primary" disabled={busy}>{busy ? <LoaderCircle size={15} className="spin"/> : <Plus size={15}/>}保存登记</button><button type="button" className="button secondary" disabled={busy} onClick={onClose}>取消</button></div>
    </form>
  </div></section>
}

function DerivationForm({asset, parent, busy, onSave}: {asset: DataAsset; parent: Version; busy: boolean; onSave: (body: unknown) => Promise<void>}) {
  const [parents, setParents] = useDataDraft('derivation:parents' + parent.id, [parent.id])
  const [otherParents, setOtherParents] = useDataDraft('derivation:otherParents' + parent.id, '')
  const [kind, setKind] = useDataDraft('derivation:kind' + parent.id, 'CONVERSION')
  const [method, setMethod] = useDataDraft('derivation:method' + parent.id, '')
  const [parameters, setParameters] = useDataDraft('derivation:parameters' + parent.id, '{}')
  const [purposes, setPurposes] = useDataDraft<Purpose[]>('derivation:purposes' + parent.id, parent.descriptor.usage.platform_purposes)
  const [split, setSplit] = useDataDraft<Split>('derivation:split' + parent.id, parent.descriptor.usage.platform_split || '')
  const [error, setError] = useState('')
  const submit = async (event: FormEvent) => {
    event.preventDefault(); setError('')
    try {
      let parsed: unknown
      try {parsed = JSON.parse(parameters)} catch {throw new Error('处理参数不是有效的 JSON')}
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('处理参数需要 JSON 对象 {}')
      const ids = [...new Set([...parents, ...values(otherParents)])]
      if (!ids.length) throw new Error('至少选择一个父版本')
      await onSave({parent_version_ids: ids, process_kind: kind, method_id: method.trim(), parameters: parsed, purposes, split: split || null})
    } catch (err) {setError(message(err))}
  }
  return <form className="registry-form" onSubmit={event => void submit(event)}>
    <p className="registry-wide registry-section-note">保存派生版本的处理说明和血缘。此操作不会执行转换、重放或扩增，派生数据仍需后续实际生产与检查。</p>
    {error && <p className="registry-wide registry-error" role="alert">{error}</p>}
    <fieldset className="registry-wide"><legend>父版本</legend><div className="registry-checks">{(asset.versions || []).map(item => <label key={item.id}><input type="checkbox" checked={parents.includes(item.id)} disabled={busy} onChange={event => setParents(event.target.checked ? [...parents, item.id] : parents.filter(id => id !== item.id))}/>v{item.version} · {item.id}</label>)}</div></fieldset>
    <label>处理类型<select value={kind} disabled={busy} onChange={event => setKind(event.target.value)}>{['CONVERSION','REPLAY','AUGMENTATION','COMPOSITION'].map(value => <option key={value} value={value}>{processNames[value]}</option>)}</select></label><label>处理方法 ID<input value={method} disabled={busy} onChange={event => setMethod(event.target.value)} placeholder="例如 hdf5_to_parquet_v1"/></label>
    <label className="registry-wide">其他数据资产的父版本 ID（可选，逗号分隔）<input value={otherParents} disabled={busy} onChange={event => setOtherParents(event.target.value)}/><small>用于组合来源；填写版本 ID，服务端会检查版本存在和来源划分。</small></label>
    <label className="registry-wide">处理参数（JSON 对象）<textarea value={parameters} disabled={busy} onChange={event => setParameters(event.target.value)}/><small>记录转换或筛选参数，不执行代码。</small></label>
    <PurposeFields label="平台计划用途" selected={purposes} onChange={setPurposes} disabled={busy}/><SplitField label="平台计划划分" value={split} onChange={setSplit} disabled={busy}/>
    <div className="registry-wide"><button type="submit" className="button primary" disabled={busy}>{busy ? <LoaderCircle size={15} className="spin"/> : <GitBranch size={15}/>}登记派生版本</button></div>
  </form>
}

export default function DataAssetCenter({showNotice, refreshToken = 0, navigation}: Props) {
  const route = useWorkspaceRoute()
  const isVersions = route.view === 'versions'
  const selectedId = route.params.get('asset_id') || ''
  const versionId = route.params.get('version_id') || ''
  const requestedSourceId = navigation?.entrypoint.kind === 'official_source' ? navigation.entrypoint.source_id : undefined
  const requestedAction = route.params.get('action') || (requestedSourceId ? 'register' : '')
  const action = requestedAction === 'browse' ? '' : requestedAction
  const openVersion = (assetId: string, id?: string) => navigateWorkspace('data', 'versions', {asset_id: assetId, version_id: id, return_view: 'sources'})
  const selectAction = (value?: string) => navigateWorkspace('data', 'sources', {...Object.fromEntries(route.params), action: value || 'browse'})
  const [sources, setSources] = useState<OfficialSource[]>([])
  const [sourceError, setSourceError] = useState('')
  const [sourceLoading, setSourceLoading] = useState(true)
  const [list, setList] = useState<Page | null>(null)
  const [query, setQuery] = useState('')
  const [benchmark, setBenchmark] = useState('')
  const [publication, setPublication] = useState('')
  const [filters, setFilters] = useState({query: '', benchmark: '', publication: ''})
  const [page, setPage] = useState(1)
  const [revision, setRevision] = useState(0)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [asset, setAsset] = useState<DataAsset | null>(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [showDerivation, setShowDerivation] = useState(false)
  const keys = useRef(new Map<string, string>())
  const version = asset?.versions?.find(item => item.id === versionId)
  const descriptor = version?.descriptor
  const reload = () => setRevision(value => value + 1)
  useEffect(() => {
    if (isVersions || action !== 'register') return
    const controller = new AbortController(); setSourceLoading(true); setSourceError('')
    void api<{items: OfficialSource[]}>('/data-asset-sources', {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setSources(value.items)}).catch(err => {if (!controller.signal.aborted) setSourceError(message(err))}).finally(() => {if (!controller.signal.aborted) setSourceLoading(false)})
    return () => controller.abort()
  }, [revision, refreshToken, isVersions, action])
  useEffect(() => {
    if (isVersions && (selectedId || versionId) || action) return
    const controller = new AbortController(); setLoading(true); setError('')
    const params = new URLSearchParams({query: filters.query, page: String(page), page_size: '20'})
    if (filters.benchmark) params.set('benchmark_id', filters.benchmark)
    if (filters.publication) params.set('publication_kind', filters.publication)
    void api<Page>(`/data-assets?${params}`, {signal: controller.signal}).then(value => {if (controller.signal.aborted) return; if (page > 1 && !value.items.length && value.pages < page) {setPage(Math.max(1, value.pages)); return} setList(value)}).catch(err => {if (!controller.signal.aborted) setError(message(err))}).finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [filters, page, revision, refreshToken, isVersions, selectedId, versionId, action])
  useEffect(() => {
    setAsset(null); setDetailError(''); setShowDerivation(false)
    if (!isVersions || (!selectedId && !versionId)) return
    const controller = new AbortController(); setDetailLoading(true)
    const load = async () => {
      const fixed = versionId ? await api<Version>(`/data-asset-versions/${encodeURIComponent(versionId)}`, {signal: controller.signal}) : null
      if (fixed && selectedId && fixed.asset_id !== selectedId) throw new Error('指定版本不属于 URL 中的数据资产，未替换为其他版本')
      const value = await api<DataAsset>(`/data-assets/${encodeURIComponent(fixed?.asset_id || selectedId)}`, {signal: controller.signal})
      if (fixed && !value.versions?.some(item => item.id === versionId)) throw new Error('数据资产未列出指定固定版本，未选择最新版本')
      if (!controller.signal.aborted) setAsset(value)
    }
    void load().catch(err => {if (!controller.signal.aborted) setDetailError(message(err))}).finally(() => {if (!controller.signal.aborted) setDetailLoading(false)})
    return () => controller.abort()
  }, [selectedId, versionId, isVersions, revision, refreshToken])
  const post = async <T,>(path: string, body: unknown) => {
    const serialized = pretty(body), signature = path + serialized
    let key = keys.current.get(signature)
    if (!key) {key = crypto.randomUUID(); keys.current.set(signature, key)}
    const result = await api<T>(path, {method: 'POST', headers: {'Idempotency-Key': key}, body: serialized})
    keys.current.delete(signature)
    return result
  }
  const save = async (body: unknown) => {
    setBusy(true)
    try {const created = await post<DataAsset>('/data-assets', body); openVersion(created.id, created.latest_version.id); setPage(1); reload(); showNotice('数据来源已登记，尚未下载或检查')} finally {setBusy(false)}
  }
  const derive = async (body: unknown) => {
    if (!asset) return
    setBusy(true)
    try {const created = await post<Version>(`/data-assets/${encodeURIComponent(asset.id)}/versions`, body); openVersion(asset.id, created.id); setShowDerivation(false); reload(); showNotice('已登记派生版本说明，尚未执行数据处理')} finally {setBusy(false)}
  }
  return <div className="registry-center data-workspace">
    <DataReturnLink/>
    <div className="registry-heading"><div><h2>{isVersions ? '固定数据版本' : '数据来源'}</h2><p>{isVersions ? '按版本 ID 查看文件、来源与独立检查结果；更新来源不会替换当前版本。' : '浏览来源登记与数据资产；选择资产后查看各个固定版本。'}</p></div><button className="button secondary" disabled={busy} onClick={reload}><RefreshCw size={15}/>刷新</button></div>
    {!isVersions && <div className="data-workspace-actions">
      <button className="button secondary" disabled={busy} onClick={() => selectAction('register')}><Plus size={16}/>登记来源</button>
      <button className="button secondary" disabled={busy} onClick={() => selectAction('link')}>关联已发布数据集</button>
      <button className="button secondary" disabled={busy} onClick={() => selectAction('compose')}>组合发布</button>
      {action && <button className="text-button" disabled={busy} onClick={() => selectAction('')}>返回来源列表</button>}
    </div>}
    {!isVersions && action && <p className="data-draft-note">配置草稿在本次页面会话内保留；仅提交操作才会登记或发布数据。</p>}
    {!isVersions && action === 'compose' && <DatasetComposition busy={busy} revision={revision + refreshToken} showNotice={showNotice} onPublished={() => reload()}/>}
    {!isVersions && action === 'link' && <PublishedDatasetLinker busy={busy} onBusy={setBusy} revision={revision + refreshToken} showNotice={showNotice} onLinked={(assetId, linkedVersionId) => {openVersion(assetId, linkedVersionId); reload()}}/>}
    {!isVersions && action === 'register' && <>
      {requestedSourceId && navigation && <p className="generation-entry-notice" role="status">来自四路线索引：{navigation.task_name}。正在登记官方来源 {requestedSourceId}；保存后才能配置获取，当前未下载或重放数据。</p>}
      {sourceError && <p className="registry-error" role="alert">官方来源目录读取失败：{sourceError}</p>}
      {sourceLoading ? <p role="status">正在读取来源目录…</p> : <RegistrationForm key={requestedSourceId || 'custom'} requestedSourceId={requestedSourceId} sources={sources} busy={busy} onSave={save} onClose={() => selectAction('')}/>}
    </>}
    {(!isVersions && !action || isVersions && !selectedId && !versionId) && <>
    <form className="registry-toolbar" onSubmit={event => {event.preventDefault(); setFilters({query, benchmark: benchmark.trim(), publication}); setPage(1)}}><label>搜索名称与说明<input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索数据资产"/></label><label>Benchmark ID<input value={benchmark} onChange={event => setBenchmark(event.target.value)} placeholder="全部，例如 libero"/></label><label>发布来源<select value={publication} onChange={event => setPublication(event.target.value)}><option value="">全部来源</option>{Object.entries(publicationNames).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></label><button type="submit" className="button secondary">查询</button></form>
    {error && <p className="registry-error" role="alert">{error}</p>}
    <div className="data-single-panel"><section className="registry-panel" aria-label="数据资产列表"><div className="registry-panel-header"><h3>数据资产</h3><span className="registry-count">{list?.total ?? 0} 条登记</span></div>{loading ? <div className="registry-loading" role="status"><LoaderCircle size={17} className="spin"/>正在加载…</div> : list?.items.length ? <div className="registry-list data-source-list">{list.items.map(item => <button key={item.id} className="registry-item" disabled={busy} aria-pressed={selectedId === item.id} onClick={() => {openVersion(item.id)}}><div className="registry-item-title"><strong>{item.name}</strong><small>查看版本 · 最新 v{item.latest_version.version}</small></div><p>{item.description || item.latest_version.descriptor.scope.benchmark_id || '暂无说明'}</p><div className="registry-chips"><span className={`registry-chip ${item.latest_version.descriptor.publication.kind === 'OFFICIAL_RELEASE' ? 'official' : ''}`}>{publicationNames[item.latest_version.descriptor.publication.kind] || item.latest_version.descriptor.publication.kind}</span><span className="registry-chip pending">{statusNames[item.latest_version.availability] || item.latest_version.availability}</span></div></button>)}</div> : <div className="registry-empty"><Database size={27}/><strong>暂无匹配的数据资产</strong><p>选择官方来源或登记自定义数据的来源信息。</p></div>}<div className="registry-pagination"><span>第 {page} / {Math.max(1, list?.pages || 1)} 页</span><div className="registry-actions"><button className="button secondary" disabled={loading || page <= 1} onClick={() => setPage(current => current - 1)}>上一页</button><button className="button secondary" disabled={loading || page >= (list?.pages || 1)} onClick={() => setPage(current => current + 1)}>下一页</button></div></div></section>
    </div></>}
    {isVersions && (selectedId || versionId) && <div className="data-single-panel">
      <section className="registry-panel" aria-label="数据资产详情"><div className="registry-panel-header"><h3>{asset?.name || '来源与版本'}</h3>{version && <span className="registry-chip">v{version.version}</span>}</div><div className="registry-panel-body">{detailError && <p className="registry-error" role="alert">{detailError}</p>}{detailLoading ? <div className="registry-loading" role="status"><LoaderCircle size={17} className="spin"/>正在读取版本…</div> : asset && version && descriptor ? <>
        <label>查看版本<select value={version.id} disabled={busy} onChange={event => {navigateWorkspace('data', 'versions', {...Object.fromEntries(route.params), asset_id: asset.id, version_id: event.target.value}); setShowDerivation(false)}}>{asset.versions?.map(item => <option key={item.id} value={item.id}>v{item.version} · {date(item.created_at)}</option>)}</select></label>
        <div className="registry-table-wrap"><table className="registry-table"><thead><tr><th>可用状态</th><th>完整性</th><th>独立读回</th><th>任务结果</th></tr></thead><tbody><tr>{[version.availability, version.integrity, version.readability, version.task_result].map((value, index) => <td key={index}>{statusNames[value] || value}</td>)}</tr></tbody></table></div>
        <OfficialAcquisitionPanel key={version.id} version={version} onChanged={reload}/>
        <RolloutStatus version={version} onChanged={reload}/>
        <ManagedDatasetStatus key={version.id} version={version} busy={busy} onBusy={setBusy} onChecked={reload} showNotice={showNotice}/>
        <dl className="registry-metadata"><dt>资产 ID</dt><dd><code>{asset.id}</code></dd><dt>版本 ID</dt><dd><code>{version.id}</code></dd><dt>描述摘要</dt><dd><code>{version.descriptor_sha256}</code></dd><dt>发布来源</dt><dd>{publicationNames[descriptor.publication.kind] || descriptor.publication.kind}{descriptor.publication.claimed_official && descriptor.publication.kind !== 'OFFICIAL_RELEASE' && <><br/>含官方来源声明，尚未核实</>}</dd><dt>发布者</dt><dd>{descriptor.publication.publisher || '未声明'}</dd><dt>来源地址</dt><dd>{descriptor.publication.source_url || '未声明'}</dd><dt>发布版本</dt><dd>{descriptor.publication.release_revision || '未声明'}</dd><dt>Benchmark</dt><dd>{descriptor.scope.benchmark_id || '自定义范围'}</dd><dt>任务 / 本体</dt><dd>{descriptor.scope.task_ids.join('、') || '任务未声明'}<br/>{descriptor.scope.robot_ids.join('、') || '本体未声明'}</dd><dt>控制模式</dt><dd>{descriptor.scope.control_modes.join('、') || '未声明'}</dd><dt>处理说明</dt><dd>{processNames[descriptor.process.kind] || descriptor.process.kind} · {descriptor.process.method_id || '未指定方法'}</dd></dl>
        <div className="registry-table-wrap"><table className="registry-table"><thead><tr><th>维度</th><th>来源声明</th><th>平台计划</th></tr></thead><tbody><tr><th>用途</th><td>{purposesLabel(descriptor.usage.declared_purposes)}</td><td>{purposesLabel(descriptor.usage.platform_purposes)}</td></tr><tr><th>划分</th><td>{splitNames[descriptor.usage.declared_split || ''] || '未指定'}</td><td>{splitNames[descriptor.usage.platform_split || ''] || '未指定'}</td></tr></tbody></table></div>
        <details><summary>文件描述 · {descriptor.files.length} 项</summary>{descriptor.files.length ? <div className="registry-table-wrap"><table className="registry-table"><thead><tr><th>相对路径 / 格式</th><th>声明字节数</th><th>声明 SHA-256</th></tr></thead><tbody>{descriptor.files.map((file, index) => <tr key={index}><td>{file.path}<br/>{file.format}</td><td>{file.size_bytes?.toLocaleString() ?? '未声明'}</td><td><code>{file.sha256 || '未声明'}</code></td></tr>)}</tbody></table></div> : <p>尚未登记文件描述。</p>}</details>
        <details><summary>来源证据、处理参数与血缘</summary><pre>{pretty({publication: descriptor.publication, process: descriptor.process, lineage: descriptor.lineage})}</pre></details>
        <p className="registry-section-note">同源家族与父版本用于划分检查。{version.managed_binding ? '此版本的来源关联已与发布清单及实际文件核对。' : '此版本的血缘来自登记信息，尚未独立核验内容。'}</p>
        <div><button className="button secondary" disabled={busy} onClick={() => setShowDerivation(value => !value)}><GitBranch size={15}/>{showDerivation ? '收起派生表单' : '登记派生版本'}</button></div>
        {showDerivation && <DerivationForm key={version.id} asset={asset} parent={version} busy={busy} onSave={derive}/>}
      </> : !detailError && (asset ? <><p>请选择固定版本；不会自动跳到最新版本。</p><div className="data-version-choice">{asset.versions?.map(item => <a key={item.id} href={workspaceHref('data', 'versions', {asset_id: asset.id, version_id: item.id, return_view: 'sources'})}>v{item.version} · {date(item.created_at)}<br/><code>{item.id}</code></a>)}</div></> : <p>请选择数据资产及固定版本。</p>)}</div></section>
    </div>}
  </div>
}
