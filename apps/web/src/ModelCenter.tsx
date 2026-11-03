import { useEffect, useRef, useState } from 'react'
import { ArrowRight, ArrowUpRight, BrainCircuit, ChevronRight, FileCheck2, LoaderCircle, Play, RefreshCw, ShieldCheck, Square, XCircle } from 'lucide-react'
import { api } from './api'
import Pagination from './Pagination'
import ExternalModelRegistry from './ExternalModelRegistry'
import {isSupportedAlgorithm, isRobotwinModel, isRobocasaModel, isSingleArmModel, MODEL_ALGORITHMS, modelOptionLabel, registryRequest} from './external-models'
import type {ModelAlgorithm} from './external-models'
import ProtocolPlansPanel from './ProtocolPlansPanel'
import ComposedEvaluationsPanel from './ComposedEvaluationsPanel'
import RobotwinEvaluationsPanel from './RobotwinEvaluationsPanel'
import RobocasaEvaluationsPanel from './RobocasaEvaluationsPanel'
import ProtocolComparisonPanel from './ProtocolComparisonPanel'
import {ProtocolExecutionWorkspace} from './ProtocolExecutionPanel'
import {useWorkspaceRoute, workspaceHref, navigateWorkspace} from './workspace-navigation'
import './evaluation-workspace.css'
import type { Benchmark, CaptureMode, CompatibilityLevel, CreateEvaluationPlan, EvaluationBatch, EvaluationPlan, EvaluationReadiness, Model, ModelCompatibility, PretrainedModel, Run } from './api'

const modelNames: Record<Model['status'], string> = {VALIDATING: '验证中', READY: '可评测', REJECTED: '验证未通过', UNVERIFIED: '待 I/O 检查'}
const modelClasses: Record<Model['status'], string> = {VALIDATING: 'running', READY: 'succeeded', REJECTED: 'failed', UNVERIFIED: 'queued'}
const format = (value: number, digits = 2) => Number.isFinite(value) ? value.toLocaleString('zh-CN', {maximumFractionDigits: digits}) : '—'
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请稍后重试'

export default function ModelCenter({onCreated, onSelectRun, showNotice, refreshToken, benchmarks}: {onCreated: (run: Run) => Promise<void>; onSelectRun?: (run: Run) => void; showNotice: (text: string, error?: boolean) => void; refreshToken: number; benchmarks: Benchmark[]}) {
  const route = useWorkspaceRoute()
  const view = route.section === 'evaluation' ? route.view : ''
  const visited = useRef(new Set<string>())
  if (view) visited.current.add(view)
  const locations = useRef(new Map<string, URLSearchParams>())
  if (view) locations.current.set(view, new URLSearchParams(route.params))
  const navigation = (page: string) => locations.current.get(page) || new URLSearchParams()
  const routeRef = useRef(route); routeRef.current = route
  const updateLocation = (page: string, patch: Record<string, string | undefined>) => {
    const params = new URLSearchParams(locations.current.get(page))
    for (const [key, value] of Object.entries(patch)) {if (value) params.set(key, value); else params.delete(key)}
    locations.current.set(page, params)
    if (routeRef.current.section === 'evaluation' && routeRef.current.view === page) navigateWorkspace('evaluation', page, Object.fromEntries(params), true)
  }
  const modelPageActive = view === 'models' || (view === 'libero' && !navigation('libero').get('plan'))
  const [modelTab, setModelTab] = useState<'public' | 'external' | 'details'>(route.params.get('model') ? 'details' : 'public')
  const [models, setModels] = useState<Model[]>([])
  const [algorithmId, setAlgorithmId] = useState<ModelAlgorithm>(isSupportedAlgorithm(route.params.get('algorithm') || undefined) ? route.params.get('algorithm') as ModelAlgorithm : 'pi05-libero')
  const [pretrained, setPretrained] = useState<PretrainedModel[]>([])
  const [validationBusy, setValidationBusy] = useState('')
  const [modelId, setModelId] = useState(route.params.get('model') || '')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refreshIndex, setRefreshIndex] = useState(0)
  const detailRef = useRef<HTMLDivElement>(null)
  const externalSelection = useRef<AbortController | null>(null)
  useEffect(() => () => externalSelection.current?.abort(), [])
  const refresh = () => setRefreshIndex(value => value + 1)
  const currentNavigation = navigation(view)
  const locationKey = currentNavigation.toString()
  useEffect(() => {
    if (view !== 'models' && view !== 'libero') return
    const algorithm = currentNavigation.get('algorithm')
    setAlgorithmId(isSupportedAlgorithm(algorithm || undefined) ? algorithm as ModelAlgorithm : 'pi05-libero')
    setModelId(currentNavigation.get('model') || '')
    if (currentNavigation.get('model') && view === 'models') setModelTab('details')
  }, [view, locationKey])


  useEffect(() => {
    if (!modelPageActive) return
    let disposed = false, timer = 0
    const controller = new AbortController()
    const poll = async () => {
      const responses = await Promise.allSettled([
        api<{items: Model[]}>('/models', {signal: controller.signal}),
        api<{items: PretrainedModel[]}>('/models/pretrained', {signal: controller.signal}),
      ])
      if (disposed) return
      const errors: string[] = []
      if (responses[0].status === 'fulfilled') {
        const algorithms = new Set<string>()
        // The API lists newest registrations first; retain the latest completed
        // registration for each algorithm and profile while a new validation is pending.
        const items = responses[0].value.items.filter(item => {
          if (item.status !== 'READY' || !isSupportedAlgorithm(item.algorithm)) return false
          if (item.model_kind === 'external_policy_v2') return true
          const identity = `${item.algorithm}:${item.execution_profile || item.io_profile_id || 'single-arm'}`
          if (item.model_kind !== 'vision_language_action' || algorithms.has(identity)) return false
          algorithms.add(identity)
          return true
        })
        setModels(items)
      } else errors.push(`模型目录：${message(responses[0].reason)}`)
      if (responses[1].status === 'fulfilled') setPretrained(responses[1].value.items.filter(item => isSupportedAlgorithm(item.key)))
      else errors.push(`公开模型：${message(responses[1].reason)}`)
      setError(errors.join('；')); setLoading(false)
      timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [modelPageActive, refreshIndex, refreshToken])

  const algorithm = MODEL_ALGORITHMS.find(item => item.id === algorithmId)!
  const availableModels = models.filter(item => item.algorithm === algorithmId && isSingleArmModel(item))
  const model = modelId ? availableModels.find(item => item.id === modelId) : availableModels[0]
  const selectAlgorithm = (id: ModelAlgorithm) => {externalSelection.current?.abort(); setAlgorithmId(id); setModelId(''); updateLocation(view || 'models', {algorithm: id, model: undefined})}
  const selectModel = (id: string) => { externalSelection.current?.abort(); setModelId(id); setModelTab('details'); updateLocation(view || 'models', {algorithm: algorithmId, model: id}); window.setTimeout(() => detailRef.current?.scrollIntoView({behavior: 'smooth', block: 'nearest'}), 80) }
  const selectExternalModel = async (id: string) => {
    externalSelection.current?.abort()
    const controller = new AbortController(); externalSelection.current = controller
    try {
      const selected = await registryRequest<Model>(`/model-registry/versions/${encodeURIComponent(id)}`, {signal: controller.signal})
      if (controller.signal.aborted) return
      if (!isSupportedAlgorithm(selected.algorithm) || selected.algorithm !== algorithmId) {showNotice('此版本不属于当前所选算法', true); return}
      if (!isSingleArmModel(selected)) {showNotice(isRobocasaModel(selected) ? '此版本使用 RoboCasa PandaOmron 动作，请在 π0.5 的 RoboCasa 原生工作台中使用' : isRobotwinModel(selected) ? '此版本使用 RoboTwin 双臂动作，请在 π0.5 的 RoboTwin 工作台中使用' : '此版本不适用于 LIBERO 单臂工作台', true); return}
      if (selected.status !== 'READY') {refresh(); showNotice('此版本的当前部署尚未获得 I/O 准入，请刷新并检查', true); return}
      setModels(previous => [selected, ...previous.filter(item => item.id !== id)])
      selectModel(id)
    } catch (error) {if (!controller.signal.aborted) showNotice(message(error), true)}
  }
  const validatePretrained = async (item: PretrainedModel) => {
    if (validationBusy || !['INSTALLED', 'REJECTED', 'READY'].includes(item.status)) return
    setValidationBusy(item.key)
    try {
      const registered = await api<Model>(`/models/pretrained/${encodeURIComponent(item.key)}/validate`, {method: 'POST'})
      if (registered.model_kind === 'vision_language_action' && registered.status === 'READY') {
        setModels(previous => [registered, ...previous.filter(model => model.id !== registered.id)])
        setModelId(registered.id)
      }
      refresh(); showNotice('已提交真实模型前向验证，完成后才可评测')
    } catch (error) { showNotice(message(error), true) }
    finally { setValidationBusy('') }
  }
  const cancelValidation = async (id: string) => {
    if (validationBusy) return
    setValidationBusy(id)
    try { await api(`/models/${encodeURIComponent(id)}/cancel-validation`, {method: 'POST'}); refresh(); showNotice('已请求停止模型验证') }
    catch (error) { showNotice(message(error), true) }
    finally { setValidationBusy('') }
  }

  return <div className="model-center evaluation-workspace">
    <div hidden={view !== 'models'}>
    <div className="learning-intro"><span className="learning-icon"><BrainCircuit size={26}/></span><div><div className="learning-eyebrow">REAL CHECKPOINT · REMOTE INFERENCE</div><h2>固定模型版本与原生评测</h2><p>选择 π0.5、GR00T N1.7 或 OpenVLA-OFT，管理对应的固定版本与推理部署，通过检查后发起原生任务评测。</p></div><span className="baseline-badge">{benchmarks.length} 套 Benchmark<span>兼容任务自动适配</span></span></div>
    <div className="learning-steps"><div><span>01</span><strong>准备固定版本</strong><small>公开权重 · 独立服务</small></div><ChevronRight size={16}/><div><span>02</span><strong>检查真实输入输出</strong><small>当前部署 · 真实推理</small></div><ChevronRight size={16}/><div><span>03</span><strong>跨 Benchmark 评测</strong><small>自动适配 · 单任务与套件</small></div></div>
    {error && <div className="alert error" role="alert"><XCircle size={17}/><div><strong>部分模型数据暂时不可用</strong><p>{error}</p></div><button className="text-button" onClick={refresh}>重新读取</button></div>}
    <section className="section-panel model-algorithm-panel" aria-label="三个待评测算法"><div className="section-heading"><div><h2>待评测算法</h2><p>每个算法统一管理公开预训练版本、外部服务版本和部署。</p></div><span className="count-badge">3 个算法</span></div><div className="model-algorithm-list">{MODEL_ALGORITHMS.map(item => {
      const installed = pretrained.find(value => value.key === item.id)
      const publicStatus: Record<PretrainedModel['status'], string> = {NOT_INSTALLED: '权重未完整安装', INSTALLED: '已安装 · 待验证', VALIDATING: '前向验证中', READY: '可评测', REJECTED: '前向验证未通过'}
      return <button key={item.id} className={item.id === algorithmId ? 'selected' : ''} aria-pressed={item.id === algorithmId} onClick={() => selectAlgorithm(item.id)}><BrainCircuit size={20}/><strong>{item.name}</strong><small>{installed ? `LIBERO 公开版本 · ${publicStatus[installed.status]}` : loading ? '正在读取状态…' : 'LIBERO 公开版本状态未取得'}</small><span>已准入：{models.filter(value => value.algorithm === item.id && isSingleArmModel(value)).length} 个单臂版本{item.id === 'pi05-libero' && ` · ${models.filter(value => value.algorithm === item.id && isRobotwinModel(value)).length} 个 RoboTwin 版本 · ${models.filter(value => value.algorithm === item.id && isRobocasaModel(value)).length} 个 RoboCasa 版本`}</span></button>
    })}</div></section>
    <nav className="evaluation-local-tabs" aria-label="模型管理区域">{([['public', '公开版本'], ['external', '外部版本与部署'], ['details', '已准入版本']] as const).map(([id, label]) => <button type="button" key={id} aria-pressed={modelTab === id} onClick={() => setModelTab(id)}>{label}</button>)}</nav>
    <div hidden={modelTab !== 'public'}>
    <PretrainedCatalog items={pretrained.filter(item => item.key === algorithmId)} loading={loading} busy={validationBusy} onValidate={validatePretrained} onCancel={cancelValidation} onSelect={selectModel}/>
    </div>
    <div hidden={modelTab !== 'external'}>
    <ExternalModelRegistry active={view === 'models' && modelTab === 'external'} key={algorithmId} algorithm={algorithm} refreshToken={refreshToken} onChanged={refresh} onSelect={id => void selectExternalModel(id)}/>
    </div>
    <div hidden={modelTab !== 'details'}>
    <section className="section-panel model-registry"><div className="section-heading"><div><h2><BrainCircuit size={18}/>{algorithm.name} · 单臂已准入版本 <span className="count-badge">{availableModels.length}</span></h2><p>LIBERO 单臂输入输出；选择版本后查看各 Benchmark 的兼容任务</p></div><button className="icon-button" aria-label="刷新模型评测" onClick={refresh}><RefreshCw size={16}/></button></div>
      {loading ? <div className="learning-empty"><LoaderCircle className="spin" size={25}/><strong>正在读取模型目录…</strong></div> : !availableModels.length ? <div className="learning-empty"><FileCheck2 size={29}/><strong>暂无已准入的模型版本</strong><p>公开模型通过前向验证、外部版本通过当前部署的 I/O 检查后，将显示在这里。</p></div> : <div className="model-list">{availableModels.map(item => <button className={`model-row ${item.id === model?.id ? 'selected' : ''}`} key={item.id} onClick={() => selectModel(item.id)} aria-pressed={item.id === model?.id}><span className="model-row-icon"><BrainCircuit size={18}/></span><span className="model-row-name"><strong>{modelOptionLabel(item)}</strong><small>{item.algorithm}</small></span><span className={`badge status-${modelClasses[item.status]}`}><span className="status-dot"/>{item.model_kind === 'external_policy_v2' ? '仅 I/O 准入' : modelNames[item.status]}</span><ChevronRight size={16}/></button>)}</div>}
      {modelId && !model && !loading && <p className="model-error" role="alert">指定模型 {modelId} 当前不在此算法的可用版本中，请明确选择其他版本。</p>}{model && <div ref={detailRef} className="model-inspector"><div className="model-detail-title"><div><span>CHECKPOINT DETAILS</span><h3>{modelOptionLabel(model)}</h3><code>{model.id}</code></div><span className="model-kind-label">{model.model_kind === 'external_policy_v2' ? '独立推理服务 · LIBERO Panda' : '视觉语言动作模型'}</span></div>
        {model.model_kind === 'external_policy_v2' ? <><div className="model-facts"><div><span>模型族 / 固定版本</span><strong>{model.family_name} / v{model.version}</strong><small>{model.id}</small></div><div><span>算法 / 发布版本</span><strong>{model.algorithm}</strong><small>{model.descriptor?.release_id}</small></div><div><span>准入范围</span><strong>仅协议 I/O</strong><small>任务成功率由后续原生评测产生</small></div></div><div className="digest-list"><div><span>服务方声明的权重 SHA256</span><code>{model.weights_sha256}</code></div><div><span>固定内容 SHA256</span><code>{model.content_sha256 || model.manifest_sha256}</code></div><div><span>当前部署修订</span><code>{model.deployment?.revision} · {model.deployment?.endpoint_url}</code></div></div></> : <>
        <div className="model-facts"><div><span>算法</span><strong>{model.algorithm}</strong></div><div><span>注册验证使用的输入</span><strong>LIBERO-10</strong><small>双相机 + 状态 + 指令 → 7 维动作</small></div><div><span>检查点格式</span><strong>{model.algorithm.includes('pi05') ? 'JAX Orbax / OCDBT' : 'safetensors'}</strong><small>固定版本 · 全部分片和辅助资源</small></div></div>
        <div className="digest-list"><div><span>权重 SHA256</span><code>{model.weights_sha256 || '验证后生成'}</code></div><div><span>清单 SHA256</span><code>{model.manifest_sha256 || '验证后生成'}</code></div></div>
        </>}
        {model.status === 'READY' && <div className="model-downloads">{[['manifest.json', model.model_kind === 'external_policy_v2' ? '服务声明' : '模型清单'], ['validation.json', model.model_kind === 'external_policy_v2' ? 'I/O 检查报告' : '验证报告']].map(([file, label]) => <a className="button secondary" key={file} href={`/api/models/${encodeURIComponent(model.id)}/artifacts/${file}`} download>{label}</a>)}</div>}
        {(model.error || model.validation?.error) && <div className="model-error" role="alert"><XCircle size={16}/><span>{model.error || model.validation?.error}</span></div>}
        {model.status === 'VALIDATING' && <div className="model-validation-pending"><LoaderCircle size={15} className="spin"/>正在验证文件与真实前向输出…<button className="text-button" disabled={!!validationBusy} onClick={() => void cancelValidation(model.id)}><Square size={12}/>停止验证</button></div>}
        {model.validation && <details className="model-evidence"><summary><FileCheck2 size={14}/>完整验证报告</summary><pre>{JSON.stringify(model.validation, null, 2)}</pre></details>}
        <a className="button primary" href={workspaceHref('evaluation', 'libero', {algorithm: algorithmId, model: model.id})}>使用此版本进入执行 <ArrowRight size={15}/></a>
      </div>}
    </section>
    </div>
    </div>
    {visited.current.has('libero') && <div hidden={view !== 'libero'}>
      {navigation('libero').get('plan') ? <ProtocolExecutionWorkspace planId={navigation('libero').get('plan')!} active={view === 'libero'} navigation={navigation('libero')} onNavigate={patch => updateLocation('libero', patch)} onSelectRun={onSelectRun}/> : <section className="section-panel evaluation-single-workspace" aria-label="单臂模型执行"><div className="section-heading"><div><h2>单臂模型执行</h2><p>选择已准入版本与兼容任务；固定完整协议请从协议计划进入。</p></div><a className="text-button" href={workspaceHref('evaluation', 'models', {algorithm: algorithmId, model: model?.id})}>返回模型版本</a></div><div className="evaluation-model-choice"><label>算法<select aria-label="执行算法" value={algorithmId} onChange={event => selectAlgorithm(event.target.value as ModelAlgorithm)}>{MODEL_ALGORITHMS.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label>已准入模型<select aria-label="执行模型版本" value={model?.id || modelId} onChange={event => selectModel(event.target.value)}><option value="">选择模型版本</option>{modelId && !availableModels.some(item => item.id === modelId) && <option value={modelId} disabled>指定版本不可用 · {modelId}</option>}{availableModels.map(item => <option key={item.id} value={item.id}>{modelOptionLabel(item)}</option>)}</select></label></div>{error && <p role="alert" className="model-error">{error}</p>}{model ? <EvaluationWorkbench key={model.id} active={view === 'libero'} model={model} benchmarks={benchmarks} refreshToken={refreshToken + refreshIndex} showNotice={showNotice} onSelectRun={onSelectRun || (run => {void onCreated(run)})}/> : <p role="status">{loading ? '正在读取模型版本…' : modelId ? `指定模型 ${modelId} 当前不可用于此算法，请检查资格或明确选择其他版本。` : '请先选择一个已准入的单臂模型版本。'}</p>}</section>}
    </div>}
    {visited.current.has('protocols') && <div hidden={view !== 'protocols'}><ProtocolPlansPanel active={view === 'protocols'} navigation={navigation('protocols')} onNavigate={patch => updateLocation('protocols', patch)}/></div>}
    {visited.current.has('robotwin') && <div hidden={view !== 'robotwin'}><RobotwinEvaluationsPanel active={view === 'robotwin'} navigation={navigation('robotwin')} onNavigate={patch => updateLocation('robotwin', patch)}/></div>}
    {visited.current.has('robocasa') && <div hidden={view !== 'robocasa'}><RobocasaEvaluationsPanel active={view === 'robocasa'} navigation={navigation('robocasa')} onNavigate={patch => updateLocation('robocasa', patch)}/></div>}
    {visited.current.has('composed') && <div hidden={view !== 'composed'}><ComposedEvaluationsPanel active={view === 'composed'} navigation={navigation('composed')} onNavigate={patch => updateLocation('composed', patch)} onSelectRun={onSelectRun || (run => {void onCreated(run)})}/></div>}
    {visited.current.has('comparisons') && <div hidden={view !== 'comparisons'}><ProtocolComparisonPanel active={view === 'comparisons'} planId={navigation('comparisons').get('plan') || ''} navigation={navigation('comparisons')} onNavigate={patch => updateLocation('comparisons', patch)}/></div>}
  </div>
}

function PretrainedCatalog({items, loading, busy, onValidate, onCancel, onSelect}: {items: PretrainedModel[]; loading: boolean; busy: string; onValidate: (item: PretrainedModel) => Promise<void>; onCancel: (id: string) => Promise<void>; onSelect: (id: string) => void}) {
  const labels: Record<PretrainedModel['status'], string> = {NOT_INSTALLED: '权重未完整安装', INSTALLED: '已安装 · 待验证', VALIDATING: '真实前向验证中', READY: '可评测', REJECTED: '验证未通过'}
  const classes: Record<PretrainedModel['status'], string> = {NOT_INSTALLED: 'cancelled', INSTALLED: 'queued', VALIDATING: 'running', READY: 'succeeded', REJECTED: 'failed'}
  const bytes = (size: number) => `${format(size / 1024 ** 3, 2)} GiB`
  return <section className="section-panel pretrained-panel current-algorithm-version"><div className="section-heading"><div><h2><BrainCircuit size={18}/>公开预训练版本 · LIBERO 单臂</h2><p>按官方版本安装；真实前向验证通过后开放单臂策略评测</p></div><span className="count-badge">{items.length} 个模型</span></div>
    {loading && !items.length ? <div className="learning-empty compact"><LoaderCircle className="spin" size={23}/><strong>正在读取公开预训练版本…</strong></div> : !items.length ? <div className="learning-empty compact"><strong>暂未取得当前算法的公开预训练版本</strong><p>刷新后查看安装与验证状态；通过真实前向验证后可用于评测。</p></div> : <div className="pretrained-grid">{items.map(item => {
      const progress = item.total_bytes && item.total_bytes > 0 ? Math.min(1, Math.max(0, item.installed_bytes / item.total_bytes)) : null
      const repositoryUrl = /^https:\/\/(huggingface\.co|github\.com)\//.test(item.repository) ? item.repository : /^[\w.-]+\/[\w.-]+$/.test(item.repository) ? `https://huggingface.co/${item.repository}` : undefined
      return <article key={item.key} className="pretrained-card"><div className="pretrained-card-top"><span className="model-row-icon"><BrainCircuit size={20}/></span><span className={`badge status-${classes[item.status]}`}><span className="status-dot"/>{labels[item.status]}</span></div><h3>{item.name}</h3>{repositoryUrl ? <a href={repositoryUrl} target="_blank" rel="noreferrer" className="pretrained-repository">{item.repository}<ArrowUpRight size={12}/></a> : <span className="pretrained-repository">{item.repository}</span>}<p className="pretrained-access">{item.access_note}</p><div className="pretrained-bytes"><span>已安装文件</span><strong>{bytes(item.installed_bytes)}{item.total_bytes ? ` / ${bytes(item.total_bytes)}` : ''}</strong></div>{progress !== null && <div className="progress-track" role="progressbar" aria-label={`${item.name} 文件安装进度`} aria-valuenow={Math.round(progress * 100)} aria-valuemin={0} aria-valuemax={100}><div style={{width: `${progress * 100}%`}}/></div>}{item.error && <div className="model-error" role="alert"><XCircle size={14}/><span>{item.error}</span></div>}<div className="pretrained-actions">{item.status === 'NOT_INSTALLED' ? <span>等待完整权重与依赖安装</span> : item.status === 'VALIDATING' ? <><span><LoaderCircle size={13} className="spin"/>验证中</span>{item.model_id && <button className="text-button" disabled={!!busy} onClick={() => void onCancel(item.model_id!)}><Square size={12}/>停止验证</button>}</> : item.status === 'READY' && item.model_id ? <><button className="button secondary" onClick={() => onSelect(item.model_id!)}>查看模型与评测<ArrowRight size={13}/></button><button className="button secondary" disabled={!!busy} title="使用现有本地权重重新验证当前运行环境" onClick={() => void onValidate(item)}>{busy === item.key ? <LoaderCircle size={13} className="spin"/> : <RefreshCw size={13}/>}重新验证</button></> : <button className="button secondary" disabled={!!busy} onClick={() => void onValidate(item)}>{busy === item.key ? <LoaderCircle size={14} className="spin"/> : <ShieldCheck size={14}/>} {item.status === 'REJECTED' ? '重新验证' : '验证已安装模型'}</button>}</div></article>
    })}</div>}
  </section>
}

const compatibilityNames: Record<CompatibilityLevel, string> = {DIRECT: '直接接入', ADAPTED: '自动适配', EXPERIMENTAL: '实验适配', INCOMPATIBLE: '不兼容'}
const readinessNames: Record<EvaluationReadiness, string> = {READY: '资源就绪', NEEDS_PROBE: '运行时检查', MISSING_ASSETS: '缺少资产', MISSING_RUNTIME: '缺少运行环境', ADAPTER_PENDING: '适配器待接入'}
const runNames: Record<Run['status'], string> = {queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行失败', cancelled: '已取消'}
const runnable = (item: ModelCompatibility) => item.level !== 'INCOMPATIBLE' && (item.runnable ?? ['READY', 'NEEDS_PROBE'].includes(item.readiness))
const savedBatch = (modelId: string) => { try { return sessionStorage.getItem(`simlab:evaluation-batch:${modelId}`) || '' } catch { return '' } }

function CompatibilityBadge({item}: {item: ModelCompatibility}) {
  return <span className="compatibility-badges"><span className={`compatibility-badge compatibility-${item.level.toLowerCase()}`}>{compatibilityNames[item.level] || item.level}</span>{item.level !== 'INCOMPATIBLE' && <span className={`compatibility-readiness ${runnable(item) ? '' : 'not-ready'}`}>{readinessNames[item.readiness] || item.readiness}</span>}</span>
}

function EvaluationWorkbench({model, benchmarks, refreshToken, showNotice, onSelectRun, active = true}: {active?: boolean; model: Model; benchmarks: Benchmark[]; refreshToken: number; showNotice: (text: string, error?: boolean) => void; onSelectRun: (run: Run) => void}) {
  const [benchmarkId, setBenchmarkId] = useState('libero')
  const [suite, setSuite] = useState('libero_10')
  const [scope, setScope] = useState<'single'|'suite'>('single')
  const [taskId, setTaskId] = useState('')
  const [episodes, setEpisodes] = useState(1)
  const [seed, setSeed] = useState(42)
  const [initStateIndex, setInitStateIndex] = useState(0)
  const [maxSteps, setMaxSteps] = useState('')
  const [captureMode, setCaptureMode] = useState<CaptureMode>('video')
  const [robotwinConfig, setRobotwinConfig] = useState<'clean'|'randomized'>('clean')
  const [datasetSplit, setDatasetSplit] = useState<'pretrain'|'target'>('target')
  const [simulationBackend, setSimulationBackend] = useState<''|'physx_cpu'|'physx_cuda'>('')
  const [controlledArm, setControlledArm] = useState<'left'|'right'>('right')
  const [compatibility, setCompatibility] = useState<ModelCompatibility[]>([])
  const [compatibilityLoading, setCompatibilityLoading] = useState(true)
  const [compatibilityError, setCompatibilityError] = useState('')
  const [compatibilityRefresh, setCompatibilityRefresh] = useState(0)
  const compatibilityRefreshKey = `${refreshToken}:${compatibilityRefresh}`
  const previousCompatibilityRefresh = useRef(compatibilityRefreshKey)
  const [planState, setPlanState] = useState<{value: EvaluationPlan; body: string; refreshKey: string} | null>(null)
  const [busy, setBusy] = useState<'planning'|'starting'|null>(null)
  const [batchId, setBatchId] = useState(() => savedBatch(model.id))
  const [batch, setBatch] = useState<EvaluationBatch | null>(null)
  const [batchPagination, setBatchPagination] = useState({id: '', page: 1})
  const [batchError, setBatchError] = useState('')
  const [cancelling, setCancelling] = useState(false)
  const busyRef = useRef(false)
  const submissionRef = useRef<{planId: string; key: string} | null>(null)
  const benchmark = benchmarks.find(item => item.id === benchmarkId) || benchmarks[0]
  const selectedBenchmarkId = benchmark?.id || ''
  const suites = [...new Set(benchmark?.tasks.map(item => item.suite).filter((item): item is string => !!item))]
  const selectedSuite = suites.includes(suite) ? suite : ''
  const tasks = benchmark?.tasks.filter(item => !selectedSuite || item.suite === selectedSuite) || []
  const selectedTask = tasks.find(item => item.id === taskId) || tasks[0]
  const compatibleTasks = tasks.map(task => compatibility.find(item => item.task_id === task.id)).filter((item): item is ModelCompatibility => !!item)
  const selectedCompatibility = compatibility.find(item => item.task_id === selectedTask?.id)
  const readyCount = compatibleTasks.filter(runnable).length
  const incompatibleCount = compatibleTasks.filter(item => item.level === 'INCOMPATIBLE').length
  const pendingCount = compatibleTasks.filter(item => item.level !== 'INCOMPATIBLE' && !runnable(item)).length
  const initialStates = selectedBenchmarkId === 'libero'
  const validInputs = Number.isInteger(episodes) && episodes >= 1 && episodes <= 50 && Number.isInteger(seed) && seed >= 0 && seed + episodes - 1 <= 2147483647 && (!initialStates || Number.isInteger(initStateIndex) && initStateIndex >= 0 && initStateIndex + episodes <= 50) && (!maxSteps || Number.isInteger(Number(maxSteps)) && Number(maxSteps) >= 1 && Number(maxSteps) <= 20000)
  const request: CreateEvaluationPlan = {model_id: model.id, benchmark_id: selectedBenchmarkId, ...(selectedSuite ? {suite: selectedSuite} : {}), ...(scope === 'single' && selectedTask ? {task_ids: [selectedTask.id]} : {}), episodes, seed, init_state_index: initialStates ? initStateIndex : 0, capture_mode: captureMode, ...(maxSteps ? {max_steps: Number(maxSteps)} : {}), ...(selectedBenchmarkId === 'robotwin' ? {robotwin_task_config: robotwinConfig, controlled_arm: controlledArm} : {}), ...(selectedBenchmarkId === 'robocasa' ? {dataset_split: datasetSplit} : {}), ...(selectedBenchmarkId === 'maniskill' && simulationBackend ? {simulation_backend: simulationBackend} : {})}
  const body = JSON.stringify(request)
  const plan = planState?.body === body && planState.refreshKey === compatibilityRefreshKey ? planState.value : null
  const canPlan = !!benchmark && tasks.length > 0 && validInputs && !busy && !compatibilityLoading && !compatibilityError
  const canStartSingle = canPlan && !!selectedCompatibility && runnable(selectedCompatibility)
  const batchRunCount = batch?.runs.length || 0
  const batchPage = batchPagination.id === batch?.id ? Math.min(batchPagination.page, Math.max(1, Math.ceil(batchRunCount / 10))) : 1
  const batchRuns = batch?.runs.slice((batchPage - 1) * 10, batchPage * 10) || []
  const batchFinishedTasks = batch ? batch.completed_tasks + batch.failed_tasks + batch.cancelled_tasks + (batch.deleted_tasks || 0) : 0
  const batchCleaned = !!batch?.deleted_tasks && !['queued', 'running'].includes(batch.status)

  useEffect(() => {
    setBatchPagination(previous => {
      const id = batch?.id || ''
      const page = previous.id === id ? Math.min(previous.page, Math.max(1, Math.ceil(batchRunCount / 10))) : 1
      return previous.id === id && previous.page === page ? previous : {id, page}
    })
  }, [batch?.id, batchRunCount])

  useEffect(() => {
    if (!active) return
    let disposed = false
    const controller = new AbortController()
    const forceRefresh = previousCompatibilityRefresh.current !== compatibilityRefreshKey
    previousCompatibilityRefresh.current = compatibilityRefreshKey
    setCompatibility([]); setCompatibilityLoading(true); setCompatibilityError('')
    if (!selectedBenchmarkId) { setCompatibilityLoading(false); return () => controller.abort() }
    const params = new URLSearchParams({benchmark_id: selectedBenchmarkId})
    if (forceRefresh) params.set('refresh', 'true')
    if (selectedBenchmarkId === 'robotwin') { params.set('robotwin_task_config', robotwinConfig); params.set('controlled_arm', controlledArm) }
    if (selectedBenchmarkId === 'robocasa') params.set('dataset_split', datasetSplit)
    if (selectedBenchmarkId === 'maniskill' && simulationBackend) params.set('simulation_backend', simulationBackend)
    void api<{items: ModelCompatibility[]}>(`/models/${encodeURIComponent(model.id)}/compatibility?${params}`, {signal: controller.signal}).then(value => { if (!disposed) setCompatibility(value.items) }).catch(error => { if (!disposed) setCompatibilityError(message(error)) }).finally(() => { if (!disposed) setCompatibilityLoading(false) })
    return () => { disposed = true; controller.abort() }
  }, [active, model.id, selectedBenchmarkId, robotwinConfig, datasetSplit, simulationBackend, controlledArm, compatibilityRefreshKey, benchmark?.runtime_inspection?.checked_at, benchmark?.runtime_inspection?.state])

  // A blocked plan describes the resources at the time it was created. Editing
  // and then restoring a setting must not bring that outdated summary back.
  useEffect(() => { setPlanState(null) }, [body, compatibilityRefreshKey])

  useEffect(() => {
    if (!active) return
    if (!batchId) return
    let disposed = false, timer = 0
    const controller = new AbortController()
    const poll = async () => {
      let active = true
      try {
        const value = await api<EvaluationBatch>(`/evaluation-batches/${encodeURIComponent(batchId)}`, {signal: controller.signal})
        if (disposed) return
        setBatch(value); setBatchError('')
        active = ['queued', 'running'].includes(value.status)
      } catch (error) { if (!disposed) setBatchError(message(error)) }
      if (!disposed && active) timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [active, batchId, refreshToken])

  const launchPlan = async (value: EvaluationPlan) => {
    if (!value.runnable_tasks) return
    setBusy('starting')
    if (submissionRef.current?.planId !== value.id) submissionRef.current = {planId: value.id, key: crypto.randomUUID()}
    const created = await api<EvaluationBatch>(`/evaluation-plans/${encodeURIComponent(value.id)}/runs`, {method: 'POST', headers: {'Idempotency-Key': submissionRef.current.key}})
    setBatch(created); setBatchId(created.id); setBatchError('')
    try { sessionStorage.setItem(`simlab:evaluation-batch:${model.id}`, created.id) } catch { /* Progress still remains available in this view. */ }
    showNotice(`已提交模型评测：${created.planned_tasks} 个任务，自动适配已启用`)
  }
  const prepare = async () => {
    if (busyRef.current || !canPlan || scope === 'single' && !canStartSingle) return
    busyRef.current = true; setBusy('planning')
    try {
      const value = scope === 'single' && plan ? plan : await api<EvaluationPlan>('/evaluation-plans', {method: 'POST', body})
      setPlanState({value, body, refreshKey: compatibilityRefreshKey})
      if (scope === 'single' && value.runnable_tasks > 0) { await launchPlan(value); setPlanState(null) }
    } catch (error) { showNotice(message(error), true) }
    finally { busyRef.current = false; setBusy(null) }
  }
  const startPrepared = async () => {
    if (busyRef.current || !plan || !plan.runnable_tasks) return
    busyRef.current = true
    try { await launchPlan(plan) }
    catch (error) { showNotice(message(error), true) }
    finally { busyRef.current = false; setBusy(null) }
  }
  const cancelBatch = async () => {
    if (!batch || cancelling) return
    setCancelling(true)
    try {
      await api(`/evaluation-batches/${encodeURIComponent(batch.id)}/cancel`, {method: 'POST'})
      const updated = await api<EvaluationBatch>(`/evaluation-batches/${encodeURIComponent(batch.id)}`)
      setBatch(updated); showNotice('已请求停止本批次未完成的评测')
    } catch (error) { showNotice(message(error), true) }
    finally { setCancelling(false) }
  }

  return <div className="evaluation-launch multi-benchmark-evaluation">
    <div className="evaluation-protocol"><span className="protocol-icon"><ShieldCheck size={19}/></span><div><strong>跨 Benchmark 模型评测</strong><p>直接接入、自动适配和实验适配均可运行；效果未知不影响接入。</p><small>使用本地权重和原生任务判据，逐项记录实际采用的适配方式。</small></div></div>
    <fieldset className="evaluation-fields" disabled={!!busy}>
      <div className="form-row"><label className="field">Benchmark<select aria-label="Benchmark" value={selectedBenchmarkId} onChange={e => { setBenchmarkId(e.target.value); setSuite(''); setTaskId(''); setMaxSteps('') }}>{benchmarks.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label><label className="field">评测范围<select aria-label="评测范围" value={scope} onChange={e => setScope(e.target.value as 'single'|'suite')}><option value="single">单任务</option><option value="suite">整套任务</option></select></label></div>
      <div className="form-row"><label className="field">任务套件<select aria-label="任务套件" value={selectedSuite} onChange={e => { setSuite(e.target.value); setTaskId('') }}><option value="">全部套件</option>{suites.map(item => <option key={item} value={item}>{item}</option>)}</select></label>{scope === 'single' ? <label className="field">任务<select aria-label="任务" value={selectedTask?.id || ''} onChange={e => setTaskId(e.target.value)} disabled={!tasks.length}>{!tasks.length && <option value="">暂无任务</option>}{tasks.map(task => { const item = compatibility.find(row => row.task_id === task.id); return <option key={task.id} value={task.id}>{task.name}{item ? ` · ${item.level === 'INCOMPATIBLE' ? '不兼容' : runnable(item) ? compatibilityNames[item.level] : readinessNames[item.readiness]}` : ''}</option> })}</select></label> : <div className="evaluation-scope-count"><span>所选范围</span><strong>{tasks.length} 个{selectedBenchmarkId === 'simpler' ? '任务入口' : '任务'}</strong><small>生成计划时列出可运行与暂不可运行项</small></div>}</div>
      {selectedBenchmarkId === 'robotwin' && <div className="form-row"><label className="field">场景配置<select aria-label="场景配置" value={robotwinConfig} onChange={e => setRobotwinConfig(e.target.value as 'clean'|'randomized')}><option value="clean">Clean</option><option value="randomized">Randomized</option></select></label><label className="field">单臂策略控制侧<select aria-label="单臂策略控制侧" value={controlledArm} onChange={e => setControlledArm(e.target.value as 'left'|'right')}><option value="right">右臂</option><option value="left">左臂</option></select><small>另一侧由适配器保持；具体执行方式见适配说明。</small></label></div>}
      {selectedBenchmarkId === 'robocasa' && <label className="field">场景划分<select aria-label="场景划分" value={datasetSplit} onChange={e => setDatasetSplit(e.target.value as 'pretrain'|'target')}><option value="target">Target</option><option value="pretrain">Pretrain</option></select></label>}
      {selectedBenchmarkId === 'maniskill' && <label className="field">仿真设备<select aria-label="仿真设备" value={simulationBackend} onChange={e => setSimulationBackend(e.target.value as ''|'physx_cpu'|'physx_cuda')}><option value="">使用任务默认</option><option value="physx_cpu">PhysX CPU</option><option value="physx_cuda">PhysX CUDA</option></select></label>}
      <div className="form-row"><label className="field">每任务回合数<input type="number" min={1} max={50} step={1} value={episodes} onChange={e => setEpisodes(Number(e.target.value))}/></label><label className="field">起始随机种子<input type="number" min={0} max={2147483647} step={1} value={seed} onChange={e => setSeed(Number(e.target.value))}/></label>{initialStates && <label className="field">起始初态编号<input type="number" min={0} max={49} step={1} value={initStateIndex} onChange={e => setInitStateIndex(Number(e.target.value))}/></label>}</div>
      <div className="form-row"><label className="field">每回合最大步数<input type="number" min={1} max={20000} step={1} value={maxSteps} placeholder="留空使用各任务默认时长" onChange={e => setMaxSteps(e.target.value)}/></label><label className="field">评测画面<select aria-label="评测画面" value={captureMode} onChange={e => setCaptureMode(e.target.value as CaptureMode)}><option value="video">视频录制＋预览</option><option value="preview">仅实时预览</option><option value="none">不采集画面</option></select></label></div>
    </fieldset>
    {compatibilityLoading ? <div className="compatibility-loading" role="status"><LoaderCircle size={15} className="spin"/>正在匹配模型与任务接口…</div> : compatibilityError ? <div className="model-error" role="alert"><XCircle size={16}/><span>{compatibilityError}</span><button className="text-button" onClick={() => setCompatibilityRefresh(value => value + 1)}>重新读取</button></div> : scope === 'single' && selectedCompatibility ? <div className="compatibility-summary"><CompatibilityBadge item={selectedCompatibility}/>{[...(selectedCompatibility.notes || []), ...(selectedCompatibility.reasons || [])].map((note, index) => <p key={index}>{note}</p>)}{selectedCompatibility.binding && <details className="model-evidence"><summary>查看实际适配配置</summary><pre>{JSON.stringify(selectedCompatibility.binding, null, 2)}</pre></details>}</div> : <div className="compatibility-counts"><span>可运行 <strong>{readyCount}</strong></span><span>资源或适配待齐 <strong>{pendingCount}</strong></span><span>不兼容 <strong>{incompatibleCount}</strong></span></div>}
    {!validInputs && <p className="evaluation-blocked" role="alert">每任务需 1–50 回合，种子为有效非负整数，步数为 1–20000。{initialStates && 'LIBERO 初态编号与回合数之和不能超过 50。'}</p>}
    <div className="evaluation-submit"><button className="button primary" disabled={scope === 'single' ? !canStartSingle : !canPlan} onClick={() => void prepare()}>{busy ? <LoaderCircle size={15} className="spin"/> : scope === 'single' ? <Play size={15}/> : <FileCheck2 size={15}/>} {busy === 'planning' ? '正在生成计划…' : busy === 'starting' ? '正在提交…' : scope === 'single' ? '启动模型评测' : '生成整套评测计划'}<ArrowUpRight size={14}/></button>{scope === 'suite' && <span>自动纳入可运行的实验适配任务</span>}</div>
    {plan && <div className="evaluation-plan"><div className="evaluation-plan-heading"><div><strong>评测计划</strong><p>请求 {plan.requested_tasks} 项 · 可运行 {plan.runnable_tasks} 项 · 暂不运行 {plan.excluded.length} 项</p></div>{scope === 'suite' && <button className="button primary" disabled={!!busy || !plan.runnable_tasks || batch?.plan_id === plan.id} onClick={() => void startPrepared()}>{busy === 'starting' ? <LoaderCircle size={14} className="spin"/> : <Play size={14}/>}{batch?.plan_id === plan.id ? '已提交此计划' : `启动 ${plan.runnable_tasks} 项评测`}</button>}</div>{!plan.runnable_tasks && <p className="evaluation-blocked">所选任务当前均无法运行，可查看下方具体原因。</p>}<details className="evaluation-plan-items" open={plan.runnable_tasks === 0}><summary>查看全部任务与适配方式</summary><div>{plan.items.map(item => <div className="evaluation-plan-row" key={item.task_id}><div><strong>{benchmark?.tasks.find(task => task.id === item.task_id)?.name || item.task_id}</strong><CompatibilityBadge item={item}/></div>{[...(item.notes || []), ...(item.reasons || [])].map((note, index) => <p key={index}>{note}</p>)}</div>)}</div></details></div>}
    {(batch || batchId) && <div className="evaluation-batch">
      <div className="evaluation-plan-heading"><div><strong>最近模型评测批次</strong><p>{batch?.benchmark_id || batch?.runs[0]?.benchmark_id || ''} · {batchId}</p></div>{batch && <span className={`badge status-${batchCleaned ? 'cleaned' : batch.status}`}>{batchCleaned ? '数据已清理' : runNames[batch.status]}</span>}{batch && ['queued', 'running'].includes(batch.status) && <button className="text-button" disabled={cancelling} onClick={() => void cancelBatch()}><Square size={12}/>{cancelling ? '正在停止…' : '停止批次'}</button>}</div>
      {batchError && <p className="model-error" role="alert">{batchError}</p>}
      {batch ? <>
        <div className="compatibility-counts"><span>已完成 <strong>{batch.completed_tasks} / {batch.planned_tasks}</strong></span><span>执行失败 <strong>{batch.failed_tasks}</strong></span><span>已取消 <strong>{batch.cancelled_tasks}</strong></span>{!!batch.deleted_tasks && <span>已删除 <strong>{batch.deleted_tasks}</strong></span>}<span>请求任务 <strong>{batch.requested_tasks}</strong></span></div>
        <div className="progress-track" role="progressbar" aria-label="模型评测批次进度" aria-valuenow={Math.min(batchFinishedTasks, batch.planned_tasks)} aria-valuemin={0} aria-valuemax={batch.planned_tasks}><div style={{width: `${batch.planned_tasks ? Math.min(100, batchFinishedTasks / batch.planned_tasks * 100) : 0}%`}}/></div>
        <p className="batch-note">任务是否成功由各回合原生判据决定，可进入运行详情查看。{batch.requested_tasks > batch.planned_tasks && ` 本计划另有 ${batch.requested_tasks - batch.planned_tasks} 项未纳入执行。`}{!!batch.deleted_tasks && ` 已删除 ${batch.deleted_tasks} 项运行数据，批次结果不完整，不生成汇总成功率。`}</p>
        {batchRuns.length ? <><div className="batch-run-list">{batchRuns.map(run => <button key={run.id} onClick={() => onSelectRun(run)}><span>{benchmarks.find(item => item.id === run.benchmark_id)?.tasks.find(task => task.id === run.task_id)?.name || run.task_id}{run.error && <small>{run.error}</small>}</span><span>{run.completed_episodes ?? 0} / {run.episodes} 回合</span><span className={`badge status-${run.status}`}>{runNames[run.status]}</span><ArrowUpRight size={14}/></button>)}</div><Pagination page={batchPage} total={batchRunCount} pageSize={10} onPageChange={page => setBatchPagination({id: batch.id, page})}/></> : <p className="batch-note">本批次运行数据已全部删除。</p>}
      </> : <div className="compatibility-loading"><LoaderCircle size={15} className="spin"/>正在恢复批次进度…</div>}
    </div>}
  </div>
}
