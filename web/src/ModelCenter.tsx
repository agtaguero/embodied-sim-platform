import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowRight, ArrowUpRight, BookOpenCheck, BrainCircuit, CheckCircle2, ChevronRight, CircleHelp, FileCheck2, FileUp, FlaskConical, LoaderCircle, Play, RefreshCw, ShieldCheck, Square, Terminal, Upload, XCircle } from 'lucide-react'
import { api } from './api'
import type { Benchmark, CaptureMode, EvaluationProtocol, Model, PretrainedModel, Run, TrainingConfig, TrainingJob, TrainingReport } from './api'

const statusNames: Record<Run['status'], string> = {queued: '排队中', running: '训练中', succeeded: '训练完成', failed: '失败', cancelled: '已取消'}
const modelNames: Record<Model['status'], string> = {VALIDATING: '验证中', READY: '可评测', REJECTED: '验证未通过'}
const modelClasses: Record<Model['status'], string> = {VALIDATING: 'running', READY: 'succeeded', REJECTED: 'failed'}
const numeric = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const format = (value: unknown, digits = 2) => numeric(value) ? value.toLocaleString('zh-CN', {maximumFractionDigits: digits}) : '—'
const time = (value?: string) => value && Number.isFinite(new Date(value).getTime()) ? new Date(value).toLocaleString('zh-CN', {month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false}) : '—'
const active = (job: TrainingJob) => job.status === 'queued' || job.status === 'running'
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请稍后重试'

export default function ModelCenter({onCreated, showNotice, refreshToken, benchmarks}: {onCreated: (run: Run) => Promise<void>; showNotice: (text: string, error?: boolean) => void; refreshToken: number; benchmarks: Benchmark[]}) {
  const [models, setModels] = useState<Model[]>([])
  const [pretrained, setPretrained] = useState<PretrainedModel[]>([])
  const [validationBusy, setValidationBusy] = useState('')
  const [protocols, setProtocols] = useState<EvaluationProtocol[]>([])
  const [jobs, setJobs] = useState<TrainingJob[]>([])
  const [modelId, setModelId] = useState('')
  const [jobId, setJobId] = useState('')
  const [jobDetail, setJobDetail] = useState<TrainingJob | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refreshIndex, setRefreshIndex] = useState(0)
  const [captureMode, setCaptureMode] = useState<CaptureMode>('video')
  const [evaluating, setEvaluating] = useState('')
  const [cancelling, setCancelling] = useState('')
  const [taskId, setTaskId] = useState('')
  const [initStateIndex, setInitStateIndex] = useState(0)
  const [episodeCount, setEpisodeCount] = useState(1)
  const detailRef = useRef<HTMLDivElement>(null)
  const trainingRef = useRef<HTMLElement>(null)

  useEffect(() => {
    let disposed = false, timer = 0
    const controller = new AbortController()
    const poll = async () => {
      const responses = await Promise.allSettled([
        api<{items: Model[]; protocols: EvaluationProtocol[]}>('/models', {signal: controller.signal}),
        api<{items: TrainingJob[]}>('/training/jobs', {signal: controller.signal}),
        jobId ? api<TrainingJob>(`/training/jobs/${encodeURIComponent(jobId)}`, {signal: controller.signal}) : Promise.resolve(null),
        api<{items: PretrainedModel[]}>('/models/pretrained', {signal: controller.signal}),
      ])
      if (disposed) return
      const errors: string[] = []
      if (responses[0].status === 'fulfilled') {
        const data = responses[0].value
        setModels(data.items); setProtocols(data.protocols || [])
        setModelId(previous => previous || data.items[0]?.id || '')
      } else errors.push(`模型目录：${message(responses[0].reason)}`)
      if (responses[1].status === 'fulfilled') {
        const items = responses[1].value.items
        setJobs(items)
        setJobId(previous => previous || items[0]?.id || '')
      } else errors.push(`训练任务：${message(responses[1].reason)}`)
      if (responses[2].status === 'fulfilled') setJobDetail(responses[2].value)
      else errors.push(`任务详情：${message(responses[2].reason)}`)
      if (responses[3].status === 'fulfilled') setPretrained(responses[3].value.items)
      else errors.push(`公开模型：${message(responses[3].reason)}`)
      setError(errors.join('；')); setLoading(false)
      timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [jobId, refreshIndex, refreshToken])

  const model = models.find(item => item.id === modelId)
  const job = (jobDetail?.id === jobId ? jobDetail : null) || jobs.find(item => item.id === jobId)
  const protocol = protocols.find(item => item.task_id === 'InvertedPendulum-v5')
  const isVla = model?.model_kind === 'vision_language_action'
  const liberoTasks = benchmarks.find(item => item.id === 'libero')?.tasks || []
  const selectedTaskId = liberoTasks.some(item => item.id === taskId) ? taskId : liberoTasks[0]?.id || ''
  const validVlaCase = !!selectedTaskId && Number.isInteger(initStateIndex) && initStateIndex >= 0 && initStateIndex <= 49 && Number.isInteger(episodeCount) && episodeCount >= 1 && episodeCount <= 10 && initStateIndex + episodeCount <= 50
  const evaluationAllowed = model?.status === 'READY' && (isVla ? validVlaCase : !!protocol)
  const refresh = () => setRefreshIndex(value => value + 1)
  const selectModel = (id: string) => { setModelId(id); window.setTimeout(() => detailRef.current?.scrollIntoView({behavior: 'smooth', block: 'nearest'}), 80) }
  const startEvaluation = async () => {
    if (!model || !evaluationAllowed || evaluating) return
    setEvaluating(model.id)
    try {
      const run = await api<Run>('/evaluations', {method: 'POST', body: JSON.stringify({model_id: model.id, capture_mode: captureMode, ...(isVla ? {task_id: selectedTaskId, init_state_index: initStateIndex, episodes: episodeCount} : {})})})
      await onCreated(run)
    } catch (error) { showNotice(message(error), true) }
    finally { setEvaluating('') }
  }
  const validatePretrained = async (item: PretrainedModel) => {
    if (validationBusy || !['INSTALLED', 'REJECTED'].includes(item.status)) return
    setValidationBusy(item.key)
    try {
      const registeredModel = await api<Model>(`/models/pretrained/${encodeURIComponent(item.key)}/validate`, {method: 'POST'})
      setModels(previous => [registeredModel, ...previous.filter(m => m.id !== registeredModel.id)])
      setModelId(registeredModel.id); refresh(); showNotice('已提交真实模型前向验证，完成后才可评测')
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
  const cancelJob = async () => {
    if (!job || !active(job) || cancelling) return
    setCancelling(job.id)
    try { await api(`/training/jobs/${encodeURIComponent(job.id)}/cancel`, {method: 'POST'}); refresh(); showNotice('已请求停止训练，保留已有日志与采样证据') }
    catch (error) { showNotice(message(error), true) }
    finally { setCancelling('') }
  }
  const registered = (item: Model) => {
    setModels(previous => [item, ...previous.filter(model => model.id !== item.id)]); setModelId(item.id); refresh()
    showNotice(item.status === 'REJECTED' ? '检查点未通过验证，请查看报告' : '检查点已提交，验证结果将在模型详情中更新', item.status === 'REJECTED')
  }
  const trainingCreated = (item: TrainingJob) => {
    setJobs(previous => [item, ...previous]); setJobDetail(item); setJobId(item.id); refresh()
    showNotice('真实训练已启动，参数更新和检查点注册完成后可发起评测')
    window.setTimeout(() => trainingRef.current?.scrollIntoView({behavior: 'smooth', block: 'start'}), 80)
  }

  return <div className="model-center">
    <div className="learning-intro"><span className="learning-icon"><BrainCircuit size={26}/></span><div><div className="learning-eyebrow">REAL CHECKPOINT · REMOTE INFERENCE</div><h2>公开模型与真实仿真评测</h2><p>固定模型版本和任务初态，由独立策略进程完成推理，在原生环境记录动作与结果。</p></div><span className="baseline-badge">LIBERO-10 · VLA<span>保留 MuJoCo 控制基线</span></span></div>
    <div className="learning-steps"><div><span>01</span><strong>安装或训练</strong><small>公开模型 · 本地检查点</small></div><ChevronRight size={16}/><div><span>02</span><strong>隔离验证</strong><small>SHA256 · 真实前向</small></div><ChevronRight size={16}/><div><span>03</span><strong>固定协议评测</strong><small>独立 gRPC · 录像回放</small></div></div>
    {error && <div className="alert error" role="alert"><XCircle size={17}/><div><strong>部分模型数据暂时不可用</strong><p>{error}</p></div><button className="text-button" onClick={refresh}>重新读取</button></div>}
    <PretrainedCatalog items={pretrained} loading={loading} busy={validationBusy} onValidate={validatePretrained} onCancel={cancelValidation} onSelect={selectModel}/>
    <div className="learning-grid"><div className="learning-main">
      <section className="section-panel model-registry"><div className="section-heading"><div><h2><BrainCircuit size={18}/>模型中心 <span className="count-badge">{models.length}</span></h2><p>检查点完成受限加载验证后，才可进入评测</p></div><button className="icon-button" aria-label="刷新模型与训练" onClick={refresh}><RefreshCw size={16}/></button></div>
        {loading ? <div className="learning-empty"><LoaderCircle className="spin" size={25}/><strong>正在读取模型目录…</strong></div> : !models.length ? <div className="learning-empty"><FileCheck2 size={29}/><strong>还没有注册模型</strong><p>公开模型安装完成后可启动验证；也可训练或导入连续控制基线。<br/>只有真实前向验证通过的模型才能启动评测。</p></div> : <div className="model-list">{models.map(item => <button className={`model-row ${item.id === modelId ? 'selected' : ''}`} key={item.id} onClick={() => setModelId(item.id)} aria-pressed={item.id === modelId}><span className="model-row-icon"><BrainCircuit size={18}/></span><span className="model-row-name"><strong>{item.name}</strong><small>{item.algorithm}<i/> {time(item.created_at)}</small></span><span className={`badge status-${modelClasses[item.status]}`}><span className="status-dot"/>{modelNames[item.status]}</span><ChevronRight size={16}/></button>)}</div>}
        {model && <div ref={detailRef} className="model-inspector"><div className="model-detail-title"><div><span>CHECKPOINT DETAILS</span><h3>{model.name}</h3><code>{model.id}</code></div><span className="model-kind-label">{isVla ? '视觉语言动作模型' : '连续控制基线'}</span></div><div className="model-facts"><div><span>算法</span><strong>{model.algorithm}</strong></div><div><span>任务与动作</span><strong>{model.task_id || (isVla ? 'LIBERO-10' : '—')}</strong><small>{isVla ? '双相机 + 状态 + 指令 → 7 维动作序列' : '4 维状态 → 1 维连续动作'}</small></div><div><span>检查点格式</span><strong>{isVla && model.algorithm.includes('pi05') ? 'JAX Orbax / OCDBT' : 'safetensors'}</strong><small>{isVla ? '固定版本 · 全部分片和辅助资源' : 'W [1, 4] · b [1]'}</small></div></div><div className="digest-list"><div><span>权重 SHA256</span><code>{model.weights_sha256 || '验证后生成'}</code></div><div><span>清单 SHA256</span><code>{model.manifest_sha256 || '验证后生成'}</code></div></div>
          {model.status === 'READY' && <div className="model-downloads">{(isVla ? [['manifest.json', '模型清单'], ['validation.json', '验证报告']] : [['weights.safetensors', '下载权重'], ['manifest.json', '模型清单'], ['validation.json', '验证报告']]).map(([file, label]) => <a className="button secondary" key={file} href={`/api/models/${encodeURIComponent(model.id)}/artifacts/${file}`} download>{label}</a>)}</div>}
          {(model.error || model.validation?.error) && <div className="model-error" role="alert"><XCircle size={16}/><span>{model.error || model.validation?.error}</span></div>}
          {model.status === 'VALIDATING' && <div className="model-validation-pending"><LoaderCircle size={15} className="spin"/>正在检查摘要、权重张量与真实前向输出…{isVla && <button className="text-button" disabled={!!validationBusy} onClick={() => void cancelValidation(model.id)}><Square size={12}/>停止验证</button>}</div>}
          {!!model.validation?.golden?.length && <details className="model-evidence"><summary><BookOpenCheck size={14}/>查看 Golden 前向验证 <span>{model.validation.golden.length} 组固定观测</span></summary><div className="table-scroll"><table className="run-table golden-table"><thead><tr><th>固定观测（proprio）</th><th>实际输出（command）</th></tr></thead><tbody>{model.validation.golden.map((sample, i) => <tr key={i}><td className="mono">[{sample.observation.map(value => format(value, 4)).join(', ')}]</td><td className="mono">[{sample.action.map(value => format(value, 6)).join(', ')}]</td></tr>)}</tbody></table></div></details>}
          {(model.validation || model.training) && <details className="model-evidence"><summary><FileCheck2 size={14}/>验证报告与训练来源</summary><pre>{JSON.stringify({validation: model.validation, training: model.training}, null, 2)}</pre></details>}
          <div className="evaluation-launch">
            <div className="evaluation-protocol"><span className="protocol-icon"><ShieldCheck size={19}/></span><div><strong>{isVla ? 'LIBERO-10 固定初态评测' : '固定留出用例评测'}</strong><p>{isVla ? `${episodeCount} 回合 · 每回合最多 520 步 · seeds 42–${41 + episodeCount}` : protocol ? `${protocol.episodes} 回合 · 每回合 ${protocol.max_steps} 步 · seeds ${protocol.seed}–${protocol.seed + protocol.episodes - 1}` : '正在等待服务返回已注册评测协议'}</p><small>{isVla ? '逐回合使用连续初态编号；10 步张开夹爪预热。成功由原生任务判定，用例结果不代表完整套件成绩。' : '协议成功：存活至 200 步。平台协议，非官方 success 指标。'}</small></div></div>
            {isVla && <div className="vla-case-fields"><label className="field">LIBERO-10 任务<select value={selectedTaskId} onChange={e => setTaskId(e.target.value)} disabled={!liberoTasks.length}>{!liberoTasks.length && <option value="">等待任务目录</option>}{liberoTasks.map(task => <option key={task.id} value={task.id}>{task.name}</option>)}</select></label><div className="form-row"><label className="field">起始初始状态编号<input type="number" min={0} max={49} step={1} value={initStateIndex} onChange={e => setInitStateIndex(Number(e.target.value))}/></label><label className="field">评测回合数<input type="number" min={1} max={10} step={1} value={episodeCount} onChange={e => setEpisodeCount(Number(e.target.value))}/></label></div></div>}
            <div className="evaluation-actions"><label className="field">评测画面<select value={captureMode} onChange={e => setCaptureMode(e.target.value as CaptureMode)}><option value="video">视频录制＋预览</option><option value="preview">仅实时预览</option><option value="none">不采集画面</option></select></label><button className="button primary" disabled={!evaluationAllowed || !!evaluating} onClick={() => void startEvaluation()}>{evaluating ? <LoaderCircle size={15} className="spin"/> : <Play size={15}/>} {evaluating ? '正在提交…' : '启动模型评测'}<ArrowUpRight size={14}/></button></div>
            {model.status !== 'READY' && <p className="evaluation-blocked">{model.status === 'REJECTED' ? '当前检查点未通过验证，无法提交评测。' : '等待检查点验证通过后，即可评测。'}</p>}
            {isVla && !validVlaCase && <p className="evaluation-blocked">请选择已注册任务、0–49 的起始初态和 1–10 回合；初态编号 + 回合数不得超过 50。</p>}
          </div>
        </div>}
      </section>
      <section ref={trainingRef} className="section-panel training-monitor"><div className="section-heading"><div><h2><Activity size={18}/>训练运行 <span className="count-badge">{jobs.length}</span></h2><p>训练端通过仿真 RPC 采样，独立更新策略参数</p></div>{jobs.some(active) && <span className="training-live"><span className="live-dot"/> LIVE</span>}</div>
        {!jobs.length ? <div className="learning-empty compact"><Activity size={25}/><strong>等待第一次训练</strong><p>启动后将显示真实日志、迭代回报与生成的模型。</p></div> : <><div className="training-select-row"><label className="field">训练任务<select value={jobId} onChange={e => {setJobId(e.target.value); setJobDetail(null)}}>{jobs.map(item => <option value={item.id} key={item.id}>{item.name || item.id} · {statusNames[item.status]}</option>)}</select></label>{job && <span className={`badge status-${job.status}`}><span className="status-dot"/>{statusNames[job.status]}</span>}</div>{job && <TrainingMonitor key={job.id} job={job} cancelling={cancelling === job.id} onCancel={() => void cancelJob()} onModel={() => job.model_id && selectModel(job.model_id)}/>}</>}
      </section>
    </div><div className="learning-side"><TrainingForm onCreated={trainingCreated} showNotice={showNotice}/><UploadForm onRegistered={registered} showNotice={showNotice}/><div className="learning-scope"><CircleHelp size={16}/><p>右侧训练与上传适用于 MuJoCo 线性控制基线。公开 VLA 使用上方固定版本模型及 LIBERO-10 协议，成绩以实际完成的用例为准。</p></div></div></div>
  </div>
}

function PretrainedCatalog({items, loading, busy, onValidate, onCancel, onSelect}: {items: PretrainedModel[]; loading: boolean; busy: string; onValidate: (item: PretrainedModel) => Promise<void>; onCancel: (id: string) => Promise<void>; onSelect: (id: string) => void}) {
  const labels: Record<PretrainedModel['status'], string> = {NOT_INSTALLED: '权重未完整安装', INSTALLED: '已安装 · 待验证', VALIDATING: '真实前向验证中', READY: '可评测', REJECTED: '验证未通过'}
  const classes: Record<PretrainedModel['status'], string> = {NOT_INSTALLED: 'cancelled', INSTALLED: 'queued', VALIDATING: 'running', READY: 'succeeded', REJECTED: 'failed'}
  const bytes = (size: number) => `${format(size / 1024 ** 3, 2)} GiB`
  return <section className="section-panel pretrained-panel"><div className="section-heading"><div><h2><BrainCircuit size={18}/>公开视觉语言动作模型</h2><p>按官方版本安装；真实前向验证通过后开放评测</p></div><span className="count-badge">{items.length} 个模型</span></div>
    {loading && !items.length ? <div className="learning-empty compact"><LoaderCircle className="spin" size={23}/><strong>正在读取公开模型安装状态…</strong></div> : !items.length ? <div className="learning-empty compact"><strong>公开模型目录暂时不可用</strong><p>等待服务返回目录；没有生成占位模型状态。</p></div> : <div className="pretrained-grid">{items.map(item => {
      const progress = item.total_bytes && item.total_bytes > 0 ? Math.min(1, Math.max(0, item.installed_bytes / item.total_bytes)) : null
      const repositoryUrl = /^https:\/\/(huggingface\.co|github\.com)\//.test(item.repository) ? item.repository : /^[\w.-]+\/[\w.-]+$/.test(item.repository) ? `https://huggingface.co/${item.repository}` : undefined
      return <article key={item.key} className="pretrained-card"><div className="pretrained-card-top"><span className="model-row-icon"><BrainCircuit size={20}/></span><span className={`badge status-${classes[item.status]}`}><span className="status-dot"/>{labels[item.status]}</span></div><h3>{item.name}</h3>{repositoryUrl ? <a href={repositoryUrl} target="_blank" rel="noreferrer" className="pretrained-repository">{item.repository}<ArrowUpRight size={12}/></a> : <span className="pretrained-repository">{item.repository}</span>}<p className="pretrained-access">{item.access_note}</p><div className="pretrained-bytes"><span>已安装文件</span><strong>{bytes(item.installed_bytes)}{item.total_bytes ? ` / ${bytes(item.total_bytes)}` : ''}</strong></div>{progress !== null && <div className="progress-track" role="progressbar" aria-label={`${item.name} 文件安装进度`} aria-valuenow={Math.round(progress * 100)} aria-valuemin={0} aria-valuemax={100}><div style={{width: `${progress * 100}%`}}/></div>}{item.error && <div className="model-error" role="alert"><XCircle size={14}/><span>{item.error}</span></div>}<div className="pretrained-actions">{item.status === 'NOT_INSTALLED' ? <span>等待完整权重与依赖安装</span> : item.status === 'VALIDATING' ? <><span><LoaderCircle size={13} className="spin"/>验证中</span>{item.model_id && <button className="text-button" disabled={!!busy} onClick={() => void onCancel(item.model_id!)}><Square size={12}/>停止验证</button>}</> : item.status === 'READY' && item.model_id ? <button className="button secondary" onClick={() => onSelect(item.model_id!)}>查看模型与评测<ArrowRight size={13}/></button> : <button className="button secondary" disabled={!!busy} onClick={() => void onValidate(item)}>{busy === item.key ? <LoaderCircle size={14} className="spin"/> : <ShieldCheck size={14}/>} {item.status === 'REJECTED' ? '重新验证' : '验证已安装模型'}</button>}</div></article>
    })}</div>}
  </section>
}

function TrainingForm({onCreated, showNotice}: {onCreated: (job: TrainingJob) => void; showNotice: (message: string, error?: boolean) => void}) {
  const [config, setConfig] = useState<TrainingConfig>({name: '倒立摆控制基线', iterations: 10, population: 16, episodes_per_candidate: 2, seed: 42, max_wall_seconds: 600, max_env_steps: 100000})
  const [submitting, setSubmitting] = useState(false)
  const maximumSeed = 99999 - (config.iterations + 3) * config.episodes_per_candidate
  const update = (key: keyof TrainingConfig, value: number | string) => setConfig(previous => ({...previous, [key]: value}))
  const submit = async (event: React.FormEvent) => {
    event.preventDefault(); if (submitting) return
    setSubmitting(true)
    try { onCreated(await api<TrainingJob>('/training/jobs', {method: 'POST', body: JSON.stringify(config)})) }
    catch (error) { showNotice(message(error), true) }
    finally { setSubmitting(false) }
  }
  return <section className="section-panel training-create"><div className="create-heading"><span className="create-icon"><FlaskConical size={20}/></span><div><h2>训练一个真实模型</h2><p>MuJoCo · InvertedPendulum-v5</p></div></div><form onSubmit={event => void submit(event)}><div className="training-method"><span>CEM</span><div><strong>交叉熵方法</strong><small>真实采样、参数更新、导出权重</small></div></div><label className="field">模型名称<input value={config.name} onChange={e => update('name', e.target.value)} maxLength={80} required autoComplete="off"/></label><div className="form-row"><label className="field">迭代次数<input type="number" value={config.iterations} min={1} max={20} step={1} onChange={e => update('iterations', Number(e.target.value))} required/></label><label className="field">每轮候选数<input type="number" value={config.population} min={4} max={32} step={1} onChange={e => update('population', Number(e.target.value))} required/></label></div><div className="form-row"><label className="field">每候选采样回合<input type="number" value={config.episodes_per_candidate} min={1} max={4} step={1} onChange={e => update('episodes_per_candidate', Number(e.target.value))} required/></label><label className="field">训练 Seed<input type="number" value={config.seed} min={0} max={maximumSeed} step={1} onChange={e => update('seed', Number(e.target.value))} required/></label></div><details className="training-budgets"><summary>执行预算 <span>展开配置</span></summary><div className="form-row"><label className="field">时长上限（秒）<input type="number" value={config.max_wall_seconds} min={30} max={3600} step={1} onChange={e => update('max_wall_seconds', Number(e.target.value))} required/></label><label className="field">环境步数上限<input type="number" value={config.max_env_steps} min={1000} max={500000} step={1} onChange={e => update('max_env_steps', Number(e.target.value))} required/></label></div></details><div className="form-info"><ShieldCheck size={15}/><span>训练 seeds 与固定评测用例分离。完成后自动注册并验证检查点。</span></div><button className="button primary launch-button" disabled={submitting} type="submit">{submitting ? <LoaderCircle size={16} className="spin"/> : <Play size={16}/>} {submitting ? '正在提交训练…' : '启动真实训练'}<ArrowRight size={15}/></button></form></section>
}

function UploadForm({onRegistered, showNotice}: {onRegistered: (model: Model) => void; showNotice: (message: string, error?: boolean) => void}) {
  const [name, setName] = useState('导入的控制基线')
  const [file, setFile] = useState<File | null>(null)
  const [uploading, setUploading] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)
  const submit = async (event: React.FormEvent) => {
    event.preventDefault(); if (!file || uploading) return
    if (!file.name.toLowerCase().endsWith('.safetensors') || file.size < 1 || file.size > 1024 * 1024) { showNotice('请选择不超过 1 MiB 的 .safetensors 检查点', true); return }
    setUploading(true)
    try {
      const encoded = await new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onload = () => { const data = reader.result; if (typeof data !== 'string' || !data.includes(',')) reject(new Error('无法编码检查点文件')); else resolve(data.slice(data.indexOf(',') + 1)) }; reader.onerror = () => reject(new Error('无法读取所选检查点')); reader.onabort = () => reject(new Error('文件读取已中断')); reader.readAsDataURL(file) })
      onRegistered(await api<Model>('/models', {method: 'POST', body: JSON.stringify({name, weights_base64: encoded})}))
      setFile(null); if (inputRef.current) inputRef.current.value = ''
    } catch (error) { showNotice(message(error), true) }
    finally { setUploading(false) }
  }
  return <section className="section-panel upload-model"><div className="section-heading"><div><h2><FileUp size={17}/>导入检查点</h2><p>已有线性控制权重也可直接注册</p></div></div><form onSubmit={event => void submit(event)}><label className="field">模型名称<input value={name} onChange={e => setName(e.target.value)} maxLength={80} required autoComplete="off"/></label><label className="checkpoint-picker"><Upload size={22}/><strong>{file ? file.name : '选择 safetensors 文件'}</strong><small>{file ? `${format(file.size / 1024, 1)} KiB` : '最大 1 MiB · W [1,4] / b [1] float32'}</small><input ref={inputRef} type="file" accept=".safetensors" aria-label="选择 safetensors 检查点" onChange={event => setFile(event.target.files?.[0] || null)} disabled={uploading}/></label><button className="button secondary upload-submit" type="submit" disabled={!file || uploading}>{uploading ? <LoaderCircle size={15} className="spin"/> : <FileCheck2 size={15}/>} {uploading ? '正在上传与验证…' : '上传并验证'}</button><p className="upload-note">仅上传文件内容，不提交本机文件路径。</p></form></section>
}

function TrainingMonitor({job, cancelling, onCancel, onModel}: {job: TrainingJob; cancelling: boolean; onCancel: () => void; onModel: () => void}) {
  const [view, setView] = useState<'curve'|'logs'>('curve')
  const progress = Math.min(1, Math.max(0, job.progress || 0))
  const logs = Array.isArray(job.logs) ? job.logs : []
  const events = logs.flatMap(line => { try { const value: unknown = JSON.parse(line); return typeof value === 'object' && value !== null && !Array.isArray(value) ? [value as Record<string, unknown>] : [] } catch { return [] } })
  const liveEpochs = events.filter(event => event.type === 'progress' && numeric(event.iteration)).map(event => ({iteration: event.iteration as number, best_mean_reward: numeric(event.best_mean_reward) ? event.best_mean_reward : undefined, population_mean_reward: numeric(event.population_mean_reward) ? event.population_mean_reward : undefined}))
  const baseline = events.find(event => event.type === 'training_started')?.baseline_mean_reward
  const liveReport: TrainingReport = {...job.report, epochs: job.report?.epochs || liveEpochs, baseline_mean_reward: job.report?.baseline_mean_reward ?? (numeric(baseline) ? baseline : undefined)}
  return <div className="training-detail"><div className="training-meta"><span className="mono">{job.id}</span><span>{time(job.created_at)}</span>{active(job) && <button className="text-button training-cancel" disabled={cancelling} onClick={onCancel}><Square size={12}/>{cancelling ? '正在停止…' : '停止训练'}</button>}</div><div className="training-config-tags"><span>{job.iterations} 次迭代</span><span>{job.population} 候选 / 轮</span><span>{job.episodes_per_candidate} 回合 / 候选</span><span>Seed {job.seed}</span></div><div className="run-progress"><span>训练进度</span><div className="progress-track"><div style={{width: `${progress * 100}%`}}/></div><span className="mono">{format(progress * 100, 0)}%</span></div>{job.error && <div className="model-error" role="alert"><XCircle size={16}/><span>{job.error}</span></div>}{job.model_id && <div className="training-complete"><CheckCircle2 size={20}/><div><strong>训练检查点已注册</strong><p>{job.model_id}</p></div><button className="text-button" onClick={onModel}>查看模型与评测 <ArrowRight size={14}/></button></div>}<div className="training-tabs"><button className={view === 'curve' ? 'active' : ''} onClick={() => setView('curve')}><Activity size={14}/>迭代回报</button><button className={view === 'logs' ? 'active' : ''} onClick={() => setView('logs')}><Terminal size={14}/>训练日志 <span>{logs.length}</span></button></div>{view === 'curve' ? <TrainingCurve report={liveReport}/> : <div className="training-log" tabIndex={0} aria-label="真实训练日志">{logs.length ? logs.slice(-250).map((line, index) => <div key={index}><span>{String(index + Math.max(0, logs.length - 250) + 1).padStart(3, '0')}</span><code>{line}</code></div>) : <p>{active(job) ? '等待训练进程输出日志…' : '这次训练没有日志输出。'}</p>}</div>}{job.report && <details className="model-evidence training-report"><summary><FileCheck2 size={14}/>完整训练报告</summary><pre>{JSON.stringify(job.report, null, 2)}</pre></details>}</div>
}

function TrainingCurve({report}: {report?: TrainingReport | null}) {
  const points = (report?.epochs || []).filter(item => numeric(item.iteration) && (numeric(item.best_mean_reward) || numeric(item.population_mean_reward)))
  if (!points.length) return <div className="learning-empty curve-empty"><Activity size={25}/><strong>等待真实迭代结果</strong><p>首轮采样完成后显示回报曲线，不生成占位数据。</p></div>
  const values = points.flatMap(item => [item.best_mean_reward, item.population_mean_reward]).filter(numeric)
  const min = Math.min(...values), max = Math.max(...values), lower = min === max ? min - 1 : min - (max - min) * .12, upper = min === max ? max + 1 : max + (max - min) * .12
  const first = Math.min(...points.map(item => item.iteration)), last = Math.max(...points.map(item => item.iteration))
  const x = (iteration: number) => first === last ? 350 : 48 + (iteration - first) / (last - first) * 604
  const y = (value: number) => 198 - (value - lower) / (upper - lower) * 166
  return <div className="training-curve"><div className="training-chart-summary"><div><span>初始检查回报</span><strong>{format(report?.baseline_mean_reward)}</strong></div><div><span>训练后检查回报</span><strong>{format(report?.trained_check_mean_reward)}</strong></div><div><span>已记录迭代</span><strong>{points.length}</strong></div></div><svg viewBox="0 0 700 232" className="training-chart" role="img" aria-label={`${points.length} 次真实迭代的历史最佳回报和候选平均回报`}>{[0, 1, 2, 3].map(index => { const value = lower + (upper - lower) * index / 3; return <g key={index}><line x1="48" x2="652" y1={y(value)} y2={y(value)} stroke="#e9edf4" strokeDasharray="4 4"/><text x="38" y={y(value) + 4} textAnchor="end" fontSize="10" fill="#8992a5">{format(value, 0)}</text></g> })}{([{field: 'best_mean_reward', color: '#7b62d9'}, {field: 'population_mean_reward', color: '#489bb3'}] as const).map(({field, color}) => { const valid = points.filter(item => numeric(item[field])); return <g key={field}><polyline fill="none" stroke={color} strokeWidth="2.2" points={valid.map(item => `${x(item.iteration)},${y(item[field]!)}`).join(' ')}/>{valid.map(item => <circle key={item.iteration} cx={x(item.iteration)} cy={y(item[field]!)} r="3.2" fill={color}><title>迭代 {item.iteration}：{format(item[field], 3)}</title></circle>)}</g> })}<text x="48" y="222" fontSize="10" fill="#8992a5">迭代 {first}</text><text x="652" y="222" textAnchor="end" fontSize="10" fill="#8992a5">迭代 {last}</text></svg><div className="chart-legend"><span><i style={{backgroundColor: '#7b62d9'}}/>历史最佳候选回报</span><span><i style={{backgroundColor: '#489bb3'}}/>本轮候选平均回报</span></div><p className="training-chart-note">训练回报用于观察学习过程。模型成绩由独立的固定评测用例产生。</p></div>
}
