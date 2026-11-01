import { useEffect, useRef, useState } from 'react'
import type { FormEvent } from 'react'
import { Database, GitBranch, Info, LoaderCircle, Plus, RefreshCw, X } from 'lucide-react'
import { api } from './api'
import PublishedDatasetLinker, { ManagedDatasetStatus } from './PublishedDatasetLinker'
import type { ManagedVersion } from './PublishedDatasetLinker'
import './registry.css'

type Purpose = 'PRETRAIN' | 'FINETUNE' | 'VALIDATION' | 'EVALUATION' | 'OTHER'
type Split = 'TRAIN' | 'DEV' | 'TEST' | ''
type DataFile = {path: string; sha256: string | null; size_bytes: number | null; format: string}
type OfficialSource = {id: string; name: string; benchmark_id: string; task_ids: string[]; robot_ids: string[]; control_modes: string[]; release_revision: string | null; publisher: string; source_url: string; files: DataFile[]}
type Descriptor = {schema_version: string; scope: {kind: string; benchmark_id: string | null; task_ids: string[]; robot_ids: string[]; control_modes: string[]}; publication: {kind: string; publisher: string; source_url: string | null; release_revision: string | null; official_source_id: string | null; claimed_official: boolean; evidence: unknown}; process: {kind: string; method_id: string; parameters: Record<string, unknown>; parent_version_ids: string[]}; usage: {declared_purposes: Purpose[]; platform_purposes: Purpose[]; declared_split: Split | null; platform_split: Split | null}; files: DataFile[]; lineage: {family_ids: string[]; assurance: string}}
type Version = ManagedVersion & {id: string; asset_id: string; version: number; created_at: string; descriptor_sha256: string; archived: boolean; availability: string; integrity: string; readability: string; task_result: string; descriptor: Descriptor}
type DataAsset = {id: string; name: string; description: string; created_at: string; latest_version: Version; versions?: Version[]}
type Page = {items: DataAsset[]; total: number; page: number; pages: number}
type Props = {showNotice: (message: string, error?: boolean) => void; refreshToken?: number}
const purposeNames: Record<Purpose, string> = {PRETRAIN: '预训练', FINETUNE: '微调', VALIDATION: '验证', EVALUATION: '评测', OTHER: '其他'}
const publicationNames: Record<string, string> = {OFFICIAL_RELEASE: '官方发布来源', CUSTOM_SOURCE: '自定义来源', PLATFORM_DERIVED: '平台派生数据'}
const processNames: Record<string, string> = {ORIGINAL: '原始来源', REGISTRATION: '来源登记', DIRECT_IMPORT: '直接导入登记', GENERATION: '原生数据生成', CONVERSION: '格式转换', REPLAY: '动作重放', AUGMENTATION: '数据扩增', COMPOSITION: '组合数据'}
const splitNames: Record<string, string> = {TRAIN: '训练集', DEV: '开发集', TEST: '测试集'}
const statusNames: Record<string, string> = {REGISTERED: '仅已登记', NOT_CHECKED: '未检查', AVAILABLE: '文件可用', MISSING: '文件缺失', CORRUPT: '文件损坏', UNKNOWN: '未连接存储', PASSED: '已通过', FAILED: '未通过', NATIVE_SUCCESS_VERIFIED: '原生成功已验证'}
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败'
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const values = (value: string) => [...new Set(value.split(/[,，\n]/).map(item => item.trim()).filter(Boolean))]
const purposesLabel = (items: Purpose[]) => items.map(item => purposeNames[item] || item).join('、') || '未指定'
const date = (value: string) => new Date(value).toLocaleString('zh-CN', {hour12: false})

function PurposeFields({label, selected, onChange, disabled}: {label: string; selected: Purpose[]; onChange: (value: Purpose[]) => void; disabled: boolean}) {
  return <fieldset className="registry-wide"><legend>{label}</legend><div className="registry-checks">{(Object.entries(purposeNames) as [Purpose, string][]).map(([value, name]) => <label key={value}><input type="checkbox" checked={selected.includes(value)} disabled={disabled} onChange={event => onChange(event.target.checked ? [...selected, value] : selected.filter(item => item !== value))}/>{name}</label>)}</div></fieldset>
}

function SplitField({label, value, onChange, disabled}: {label: string; value: Split; onChange: (value: Split) => void; disabled: boolean}) {
  return <label>{label}<select value={value} onChange={event => onChange(event.target.value as Split)} disabled={disabled}><option value="">未指定</option>{Object.entries(splitNames).map(([id, name]) => <option value={id} key={id}>{name}</option>)}</select></label>
}

function RegistrationForm({sources, busy, onSave, onClose}: {sources: OfficialSource[]; busy: boolean; onSave: (payload: unknown) => Promise<void>; onClose: () => void}) {
  const [mode, setMode] = useState<'official' | 'custom'>(sources.length ? 'official' : 'custom')
  const [sourceId, setSourceId] = useState(sources[0]?.id || '')
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [publisher, setPublisher] = useState('')
  const [url, setUrl] = useState('')
  const [release, setRelease] = useState('')
  const [benchmark, setBenchmark] = useState('')
  const [tasks, setTasks] = useState('')
  const [robots, setRobots] = useState('')
  const [controls, setControls] = useState('')
  const [claimedOfficial, setClaimedOfficial] = useState(false)
  const [declaredPurposes, setDeclaredPurposes] = useState<Purpose[]>([])
  const [declaredSplit, setDeclaredSplit] = useState<Split>('')
  const [purposes, setPurposes] = useState<Purpose[]>([])
  const [split, setSplit] = useState<Split>('')
  const [files, setFiles] = useState<DataFile[]>([])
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
  return <section className="registry-panel registry-form-card"><div className="registry-panel-header"><h3>登记数据资产</h3><button className="text-button" disabled={busy} onClick={onClose} aria-label="关闭数据登记表单"><X size={17}/></button></div><div className="registry-panel-body">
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
  const [parents, setParents] = useState([parent.id])
  const [otherParents, setOtherParents] = useState('')
  const [kind, setKind] = useState('CONVERSION')
  const [method, setMethod] = useState('')
  const [parameters, setParameters] = useState('{}')
  const [purposes, setPurposes] = useState<Purpose[]>(parent.descriptor.usage.platform_purposes)
  const [split, setSplit] = useState<Split>(parent.descriptor.usage.platform_split || '')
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

export default function DataAssetCenter({showNotice, refreshToken = 0}: Props) {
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
  const [selectedId, setSelectedId] = useState('')
  const [asset, setAsset] = useState<DataAsset | null>(null)
  const [versionId, setVersionId] = useState('')
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState('')
  const [showForm, setShowForm] = useState(false)
  const [showDerivation, setShowDerivation] = useState(false)
  const keys = useRef(new Map<string, string>())
  const version = asset?.versions?.find(item => item.id === versionId) || asset?.latest_version
  const descriptor = version?.descriptor
  const reload = () => setRevision(value => value + 1)
  useEffect(() => {
    const controller = new AbortController(); setSourceLoading(true); setSourceError('')
    void api<{items: OfficialSource[]}>('/data-asset-sources', {signal: controller.signal}).then(value => setSources(value.items)).catch(err => {if (!controller.signal.aborted) setSourceError(message(err))}).finally(() => {if (!controller.signal.aborted) setSourceLoading(false)})
    return () => controller.abort()
  }, [revision, refreshToken])
  useEffect(() => {
    const controller = new AbortController(); setLoading(true); setError('')
    const params = new URLSearchParams({query: filters.query, page: String(page), page_size: '20'})
    if (filters.benchmark) params.set('benchmark_id', filters.benchmark)
    if (filters.publication) params.set('publication_kind', filters.publication)
    void api<Page>(`/data-assets?${params}`, {signal: controller.signal}).then(value => {if (page > 1 && !value.items.length && value.pages < page) {setPage(Math.max(1, value.pages)); return} setList(value)}).catch(err => {if (!controller.signal.aborted) setError(message(err))}).finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [filters, page, revision, refreshToken])
  useEffect(() => {
    if (!selectedId) {setAsset(null); return}
    const controller = new AbortController(); setDetailLoading(true); setDetailError(''); setAsset(null)
    void api<DataAsset>(`/data-assets/${encodeURIComponent(selectedId)}`, {signal: controller.signal}).then(value => {setAsset(value); setVersionId(current => value.versions?.some(item => item.id === current) ? current : value.latest_version.id)}).catch(err => {if (!controller.signal.aborted) setDetailError(message(err))}).finally(() => {if (!controller.signal.aborted) setDetailLoading(false)})
    return () => controller.abort()
  }, [selectedId, revision, refreshToken])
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
    try {const created = await post<DataAsset>('/data-assets', body); setShowForm(false); setSelectedId(created.id); setVersionId(created.latest_version.id); setPage(1); reload(); showNotice('数据来源已登记，尚未下载或检查')} finally {setBusy(false)}
  }
  const derive = async (body: unknown) => {
    if (!asset) return
    setBusy(true)
    try {const created = await post<Version>(`/data-assets/${encodeURIComponent(asset.id)}/versions`, body); setVersionId(created.id); setShowDerivation(false); reload(); showNotice('已登记派生版本说明，尚未执行数据处理')} finally {setBusy(false)}
  }
  return <div className="registry-center">
    <div className="registry-heading"><div><h2>数据资产登记</h2><p>分别记录发布来源、处理历史、用途划分和检查状态。</p></div><div className="registry-actions"><button className="button secondary" disabled={loading || busy} onClick={reload}><RefreshCw size={15}/>刷新</button><button className="button primary" disabled={busy || sourceLoading} onClick={() => setShowForm(true)}><Plus size={16}/>登记数据资产</button></div></div>
    <div className="registry-notice"><Info size={18}/><p>来源登记保留声明与版本说明；关联已发布数据集后可查看经过核验的文件和读回状态。数据生成、预览和导出仍可在「数据集」页面操作。</p></div>
    <PublishedDatasetLinker busy={busy} onBusy={setBusy} revision={revision + refreshToken} showNotice={showNotice} onLinked={(assetId, linkedVersionId) => {setSelectedId(assetId); setVersionId(linkedVersionId); setPage(1); reload()}}/>
    {sourceError && <p className="registry-error" role="alert">官方来源目录读取失败：{sourceError}。仍可登记自定义来源，点击刷新重试。</p>}
    {showForm && <RegistrationForm sources={sources} busy={busy} onSave={save} onClose={() => setShowForm(false)}/>}
    <form className="registry-toolbar" onSubmit={event => {event.preventDefault(); setFilters({query, benchmark: benchmark.trim(), publication}); setPage(1)}}><label>搜索名称与说明<input value={query} onChange={event => setQuery(event.target.value)} placeholder="搜索数据资产"/></label><label>Benchmark ID<input value={benchmark} onChange={event => setBenchmark(event.target.value)} placeholder="全部，例如 libero"/></label><label>发布来源<select value={publication} onChange={event => setPublication(event.target.value)}><option value="">全部来源</option>{Object.entries(publicationNames).map(([id, name]) => <option key={id} value={id}>{name}</option>)}</select></label><button type="submit" className="button secondary">查询</button></form>
    {error && <p className="registry-error" role="alert">{error}</p>}
    <div className="registry-layout"><section className="registry-panel" aria-label="数据资产列表"><div className="registry-panel-header"><h3>数据资产</h3><span className="registry-count">{list?.total ?? 0} 条登记</span></div>{loading ? <div className="registry-loading" role="status"><LoaderCircle size={17} className="spin"/>正在加载…</div> : list?.items.length ? <div className="registry-list">{list.items.map(item => <button key={item.id} className="registry-item" disabled={busy} aria-pressed={selectedId === item.id} onClick={() => {setSelectedId(item.id); setVersionId(item.latest_version.id); setShowDerivation(false)}}><div className="registry-item-title"><strong>{item.name}</strong><small>v{item.latest_version.version}</small></div><p>{item.description || item.latest_version.descriptor.scope.benchmark_id || '暂无说明'}</p><div className="registry-chips"><span className={`registry-chip ${item.latest_version.descriptor.publication.kind === 'OFFICIAL_RELEASE' ? 'official' : ''}`}>{publicationNames[item.latest_version.descriptor.publication.kind] || item.latest_version.descriptor.publication.kind}</span><span className="registry-chip pending">{statusNames[item.latest_version.availability] || item.latest_version.availability}</span></div></button>)}</div> : <div className="registry-empty"><Database size={27}/><strong>暂无匹配的数据资产</strong><p>选择官方来源或登记自定义数据的来源信息。</p></div>}<div className="registry-pagination"><span>第 {page} / {Math.max(1, list?.pages || 1)} 页</span><div className="registry-actions"><button className="button secondary" disabled={loading || page <= 1} onClick={() => setPage(current => current - 1)}>上一页</button><button className="button secondary" disabled={loading || page >= (list?.pages || 1)} onClick={() => setPage(current => current + 1)}>下一页</button></div></div></section>
      <section className="registry-panel" aria-label="数据资产详情"><div className="registry-panel-header"><h3>{asset?.name || '来源与版本'}</h3>{version && <span className="registry-chip">v{version.version}</span>}</div><div className="registry-panel-body">{detailError && <p className="registry-error" role="alert">{detailError}</p>}{detailLoading ? <div className="registry-loading" role="status"><LoaderCircle size={17} className="spin"/>正在读取版本…</div> : asset && version && descriptor ? <>
        <label>查看版本<select value={version.id} disabled={busy} onChange={event => {setVersionId(event.target.value); setShowDerivation(false)}}>{asset.versions?.map(item => <option key={item.id} value={item.id}>v{item.version} · {date(item.created_at)}</option>)}</select></label>
        <div className="registry-table-wrap"><table className="registry-table"><thead><tr><th>可用状态</th><th>完整性</th><th>独立读回</th><th>任务结果</th></tr></thead><tbody><tr>{[version.availability, version.integrity, version.readability, version.task_result].map((value, index) => <td key={index}>{statusNames[value] || value}</td>)}</tr></tbody></table></div>
        <ManagedDatasetStatus key={version.id} version={version} busy={busy} onBusy={setBusy} onChecked={reload} showNotice={showNotice}/>
        <dl className="registry-metadata"><dt>资产 ID</dt><dd><code>{asset.id}</code></dd><dt>版本 ID</dt><dd><code>{version.id}</code></dd><dt>描述摘要</dt><dd><code>{version.descriptor_sha256}</code></dd><dt>发布来源</dt><dd>{publicationNames[descriptor.publication.kind] || descriptor.publication.kind}{descriptor.publication.claimed_official && descriptor.publication.kind !== 'OFFICIAL_RELEASE' && <><br/>含官方来源声明，尚未核实</>}</dd><dt>发布者</dt><dd>{descriptor.publication.publisher || '未声明'}</dd><dt>来源地址</dt><dd>{descriptor.publication.source_url || '未声明'}</dd><dt>发布版本</dt><dd>{descriptor.publication.release_revision || '未声明'}</dd><dt>Benchmark</dt><dd>{descriptor.scope.benchmark_id || '自定义范围'}</dd><dt>任务 / 本体</dt><dd>{descriptor.scope.task_ids.join('、') || '任务未声明'}<br/>{descriptor.scope.robot_ids.join('、') || '本体未声明'}</dd><dt>控制模式</dt><dd>{descriptor.scope.control_modes.join('、') || '未声明'}</dd><dt>处理说明</dt><dd>{processNames[descriptor.process.kind] || descriptor.process.kind} · {descriptor.process.method_id || '未指定方法'}</dd></dl>
        <div className="registry-table-wrap"><table className="registry-table"><thead><tr><th>维度</th><th>来源声明</th><th>平台计划</th></tr></thead><tbody><tr><th>用途</th><td>{purposesLabel(descriptor.usage.declared_purposes)}</td><td>{purposesLabel(descriptor.usage.platform_purposes)}</td></tr><tr><th>划分</th><td>{splitNames[descriptor.usage.declared_split || ''] || '未指定'}</td><td>{splitNames[descriptor.usage.platform_split || ''] || '未指定'}</td></tr></tbody></table></div>
        <details><summary>文件描述 · {descriptor.files.length} 项</summary>{descriptor.files.length ? <div className="registry-table-wrap"><table className="registry-table"><thead><tr><th>相对路径 / 格式</th><th>声明字节数</th><th>声明 SHA-256</th></tr></thead><tbody>{descriptor.files.map((file, index) => <tr key={index}><td>{file.path}<br/>{file.format}</td><td>{file.size_bytes?.toLocaleString() ?? '未声明'}</td><td><code>{file.sha256 || '未声明'}</code></td></tr>)}</tbody></table></div> : <p>尚未登记文件描述。</p>}</details>
        <details><summary>来源证据、处理参数与血缘</summary><pre>{pretty({publication: descriptor.publication, process: descriptor.process, lineage: descriptor.lineage})}</pre></details>
        <p className="registry-section-note">同源家族与父版本用于划分检查。{version.managed_binding ? '此版本的来源关联已与发布清单及实际文件核对。' : '此版本的血缘来自登记信息，尚未独立核验内容。'}</p>
        <div><button className="button secondary" disabled={busy} onClick={() => setShowDerivation(value => !value)}><GitBranch size={15}/>{showDerivation ? '收起派生表单' : '登记派生版本'}</button></div>
        {showDerivation && <DerivationForm key={version.id} asset={asset} parent={version} busy={busy} onSave={derive}/>}
      </> : !detailError && <div className="registry-empty"><Database size={27}/><strong>选择一个数据资产</strong><p>检查来源声明、平台用途以及各项独立检查状态。</p></div>}</div></section>
    </div>
  </div>
}
