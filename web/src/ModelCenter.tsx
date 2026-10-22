import { useEffect, useRef, useState } from 'react'
import { Activity, ArrowRight, ArrowUpRight, BookOpenCheck, BrainCircuit, CheckCircle2, ChevronRight, CircleHelp, FileCheck2, FileUp, FlaskConical, LoaderCircle, Play, RefreshCw, ShieldCheck, Square, Terminal, Upload, XCircle } from 'lucide-react'
import { api } from './api'
import type { CaptureMode, EvaluationProtocol, Model, Run, TrainingConfig, TrainingJob, TrainingReport } from './api'

const statusNames: Record<Run['status'], string> = {queued: '排队中', running: '训练中', succeeded: '训练完成', failed: '失败', cancelled: '已取消'}
const modelNames: Record<Model['status'], string> = {VALIDATING: '验证中', READY: '可评测', REJECTED: '验证未通过'}
const modelClasses: Record<Model['status'], string> = {VALIDATING: 'running', READY: 'succeeded', REJECTED: 'failed'}
const numeric = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const format = (value: unknown, digits = 2) => numeric(value) ? value.toLocaleString('zh-CN', {maximumFractionDigits: digits}) : '—'
const time = (value?: string) => value && Number.isFinite(new Date(value).getTime()) ? new Date(value).toLocaleString('zh-CN', {month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false}) : '—'
const active = (job: TrainingJob) => job.status === 'queued' || job.status === 'running'
const message = (error: unknown) => error instanceof Error ? error.message : '请求失败，请稍后重试'

export default function ModelCenter({onCreated, showNotice, refreshToken}: {onCreated: (run: Run) => Promise<void>; showNotice: (text: string, error?: boolean) => void; refreshToken: number}) {
  const [models, setModels] = useState<Model[]>([])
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
      setError(errors.join('；')); setLoading(false)
      timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => { disposed = true; controller.abort(); window.clearTimeout(timer) }
  }, [jobId, refreshIndex, refreshToken])

  const model = models.find(item => item.id === modelId)
  const job = (jobDetail?.id === jobId ? jobDetail : null) || jobs.find(item => item.id === jobId)
  const protocol = protocols.find(item => item.task_id === 'InvertedPendulum-v5')
  const refresh = () => setRefreshIndex(value => value + 1)
  const selectModel = (id: string) => { setModelId(id); window.setTimeout(() => detailRef.current?.scrollIntoView({behavior: 'smooth', block: 'nearest'}), 80) }
  const startEvaluation = async () => {
    if (!model || model.status !== 'READY' || evaluating || !protocol) return
    setEvaluating(model.id)
    try {
      const run = await api<Run>('/evaluations', {method: 'POST', body: JSON.stringify({model_id: model.id, capture_mode: captureMode})})
      await onCreated(run)
    } catch (error) { showNotice(message(error), true) }
    finally { setEvaluating('') }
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
    <div className="learning-intro"><span className="learning-icon"><BrainCircuit size={26}/></span><div><div className="learning-eyebrow">REAL CHECKPOINT · REMOTE INFERENCE</div><h2>让学习过程和评测结果连起来</h2><p>在真实 MuJoCo 环境学习连续控制策略，冻结权重，再由独立策略进程完成评测。</p></div><span className="baseline-badge">连续控制基线<span>Linear · tanh / 非 VLA</span></span></div>
    <div className="learning-steps"><div><span>01</span><strong>训练或导入</strong><small>真实 safetensors 权重</small></div><ChevronRight size={16}/><div><span>02</span><strong>隔离验证</strong><small>SHA256 · 张量 · Golden</small></div><ChevronRight size={16}/><div><span>03</span><strong>固定协议评测</strong><small>独立 gRPC · 录像回放</small></div></div>
    {error && <div className="alert error" role="alert"><XCircle size={17}/><div><strong>部分模型数据暂时不可用</strong><p>{error}</p></div><button className="text-button" onClick={refresh}>重新读取</button></div>}
    <div className="learning-grid"><div className="learning-main">
      <section className="section-panel model-registry"><div className="section-heading"><div><h2><BrainCircuit size={18}/>模型中心 <span className="count-badge">{models.length}</span></h2><p>检查点完成受限加载验证后，才可进入评测</p></div><button className="icon-button" aria-label="刷新模型与训练" onClick={refresh}><RefreshCw size={16}/></button></div>
        {loading ? <div className="learning-empty"><LoaderCircle className="spin" size={25}/><strong>正在读取模型目录…</strong></div> : !models.length ? <div className="learning-empty"><FileCheck2 size={29}/><strong>还没有注册模型</strong><p>启动一次真实训练，或上传已有的线性控制检查点。<br/>训练完成后，新权重会自动注册并验证。</p></div> : <div className="model-list">{models.map(item => <button className={`model-row ${item.id === modelId ? 'selected' : ''}`} key={item.id} onClick={() => setModelId(item.id)} aria-pressed={item.id === modelId}><span className="model-row-icon"><BrainCircuit size={18}/></span><span className="model-row-name"><strong>{item.name}</strong><small>{item.algorithm}<i/> {time(item.created_at)}</small></span><span className={`badge status-${modelClasses[item.status]}`}><span className="status-dot"/>{modelNames[item.status]}</span><ChevronRight size={16}/></button>)}</div>}
        {model && <div ref={detailRef} className="model-inspector"><div className="model-detail-title"><div><span>CHECKPOINT DETAILS</span><h3>{model.name}</h3><code>{model.id}</code></div><span className="model-kind-label">连续控制基线</span></div><div className="model-facts"><div><span>算法</span><strong>{model.algorithm}</strong></div><div><span>任务与动作</span><strong>{model.task_id}</strong><small>4 维状态 → 1 维连续动作</small></div><div><span>检查点格式</span><strong>safetensors</strong><small>W [1, 4] · b [1]</small></div></div><div className="digest-list"><div><span>权重 SHA256</span><code>{model.weights_sha256 || '验证后生成'}</code></div><div><span>清单 SHA256</span><code>{model.manifest_sha256 || '验证后生成'}</code></div></div>
          {model.status === 'READY' && <div className="model-downloads">{[['weights.safetensors', '下载权重'], ['manifest.json', '模型清单'], ['validation.json', '验证报告']].map(([file, label]) => <a className="button secondary" key={file} href={`/api/models/${encodeURIComponent(model.id)}/artifacts/${file}`} download>{label}</a>)}</div>}
          {(model.error || model.validation?.error) && <div className="model-error" role="alert"><XCircle size={16}/><span>{model.error || model.validation?.error}</span></div>}
          {model.status === 'VALIDATING' && <div className="model-validation-pending"><LoaderCircle size={15} className="spin"/>正在检查摘要、权重张量与真实前向输出…</div>}
          {!!model.validation?.golden?.length && <details className="model-evidence"><summary><BookOpenCheck size={14}/>查看 Golden 前向验证 <span>{model.validation.golden.length} 组固定观测</span></summary><div className="table-scroll"><table className="run-table golden-table"><thead><tr><th>固定观测（proprio）</th><th>实际输出（command）</th></tr></thead><tbody>{model.validation.golden.map((sample, i) => <tr key={i}><td className="mono">[{sample.observation.map(value => format(value, 4)).join(', ')}]</td><td className="mono">[{sample.action.map(value => format(value, 6)).join(', ')}]</td></tr>)}</tbody></table></div></details>}
          {(model.validation || model.training) && <details className="model-evidence"><summary><FileCheck2 size={14}/>验证报告与训练来源</summary><pre>{JSON.stringify({validation: model.validation, training: model.training}, null, 2)}</pre></details>}
          <div className="evaluation-launch"><div className="evaluation-protocol"><span className="protocol-icon"><ShieldCheck size={19}/></span><div><strong>固定留出用例评测</strong><p>{protocol ? `${protocol.episodes} 回合 · 每回合 ${protocol.max_steps} 步 · seeds ${protocol.seed}–${protocol.seed + protocol.episodes - 1}` : '正在等待服务返回已注册评测协议'}</p><small>协议成功：存活至 200 步。平台协议，非官方 success 指标。</small></div></div><div className="evaluation-actions"><label className="field">评测画面<select value={captureMode} onChange={e => setCaptureMode(e.target.value as CaptureMode)}><option value="video">视频录制＋预览</option><option value="preview">仅实时预览</option><option value="none">不采集画面</option></select></label><button className="button primary" disabled={model.status !== 'READY' || !protocol || !!evaluating} onClick={() => void startEvaluation()}>{evaluating ? <LoaderCircle size={15} className="spin"/> : <Play size={15}/>} {evaluating ? '正在提交…' : '启动模型评测'}<ArrowUpRight size={14}/></button></div>{model.status !== 'READY' && <p className="evaluation-blocked">{model.status === 'REJECTED' ? '当前检查点未通过验证，无法提交评测。' : '等待检查点验证通过后，即可评测。'}</p>}</div>
        </div>}
      </section>
      <section ref={trainingRef} className="section-panel training-monitor"><div className="section-heading"><div><h2><Activity size={18}/>训练运行 <span className="count-badge">{jobs.length}</span></h2><p>训练端通过仿真 RPC 采样，独立更新策略参数</p></div>{jobs.some(active) && <span className="training-live"><span className="live-dot"/> LIVE</span>}</div>
        {!jobs.length ? <div className="learning-empty compact"><Activity size={25}/><strong>等待第一次训练</strong><p>启动后将显示真实日志、迭代回报与生成的模型。</p></div> : <><div className="training-select-row"><label className="field">训练任务<select value={jobId} onChange={e => {setJobId(e.target.value); setJobDetail(null)}}>{jobs.map(item => <option value={item.id} key={item.id}>{item.name || item.id} · {statusNames[item.status]}</option>)}</select></label>{job && <span className={`badge status-${job.status}`}><span className="status-dot"/>{statusNames[job.status]}</span>}</div>{job && <TrainingMonitor key={job.id} job={job} cancelling={cancelling === job.id} onCancel={() => void cancelJob()} onModel={() => job.model_id && selectModel(job.model_id)}/>}</>}
      </section>
    </div><div className="learning-side"><TrainingForm onCreated={trainingCreated} showNotice={showNotice}/><UploadForm onRegistered={registered} showNotice={showNotice}/><div className="learning-scope"><CircleHelp size={16}/><p>当前算法是从真实环境采样学习的线性连续控制基线。它验证模型链路，不代表 VLA 能力或全部 Benchmark 已完成。</p></div></div></div>
  </div>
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
