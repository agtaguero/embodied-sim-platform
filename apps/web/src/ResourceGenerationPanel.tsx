import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { Reference, Resource } from './ResourceCenter'
import { DatasetDetail } from './GenerationCenter'
import { sameReference } from './generation-navigation'
import './resource-generation.css'

type Option = {instance: Reference; task: Reference; name: string; task_name: string; seed_text: string; snapshot_sha256: string; max_steps: number}
type Options = {items: Option[]; recipe_id: string; limits: {max_instances: number; max_steps: number}}
type Plan = {id: string; status: string; reasons: string[]; sha256: string}
type Job = {id: string; status: string; accepted_episodes: number; requested_episodes: number; rejected_candidates: number; attempted_candidates: number; dataset_id?: string; error?: string; stopped_reason?: string}
type Props = {resource: Resource; busy: boolean; onBusy: (value: boolean) => void; showNotice: (message: string, error?: boolean) => void; onChanged: () => void}
const failure = (error: unknown) => error instanceof Error ? error.message : '请求失败'
const active = (job: Job | null) => !!job && ['queued', 'running'].includes(job.status)
const labels: Record<string, string> = {queued: '排队中', running: '生成中', succeeded: '已完成', partial: '部分完成', failed: '失败', cancelled: '已取消', interrupted: '已中断'}

export default function ResourceGenerationPanel({resource, busy, onBusy, showNotice, onChanged}: Props) {
  const [options, setOptions] = useState<Options | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [target, setTarget] = useState(1)
  const [steps, setSteps] = useState(360)
  const [seconds, setSeconds] = useState(180)
  const [capacity, setCapacity] = useState(128)
  const [split, setSplit] = useState('TRAIN')
  const [plan, setPlan] = useState<Plan | null>(null)
  const [job, setJob] = useState<Job | null>(null)
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const [dataset, setDataset] = useState('')
  const [revision, setRevision] = useState(0)
  const keys = useRef(new Map<string, string>())
  const boundTask = resource.data.task as Reference | undefined
  const matchesResource = (item: Option) => sameReference(item.instance, resource) && !!boundTask && sameReference(item.task, boundTask)
  const current = options?.items.find(matchesResource)
  const available = current ? options!.items.filter(item => sameReference(item.task, current.task)) : []
  useEffect(() => {
    const controller = new AbortController()
    setOptions(null); setSelected([])
    void api<Options>('/resource-generation/options', {signal: controller.signal}).then(value => {
      if (controller.signal.aborted) return
      setOptions(value)
      const initial = value.items.find(matchesResource)
      if (initial) {setSelected([initial.instance.version_id]); setSteps(initial.max_steps || 360)}
    }).catch(err => {if (!controller.signal.aborted) setError(failure(err))})
    return () => controller.abort()
  }, [resource.kind, resource.resource_id, resource.version_id, resource.content_sha256])
  useEffect(() => {
    if (!active(job)) return
    const controller = new AbortController(); let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const value = await api<Job>(`/generations/${encodeURIComponent(job!.id)}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        setJob(value); setPollError('')
        if (active(value)) timer = setTimeout(() => void poll(), 2000)
      } catch (err) {if (!controller.signal.aborted) setPollError(failure(err))}
    }
    timer = setTimeout(() => void poll(), 1500)
    return () => {controller.abort(); clearTimeout(timer)}
  }, [job?.id, revision])
  const post = async <T,>(path: string, body: unknown) => {
    const serialized = JSON.stringify(body), signature = path + serialized
    let key = keys.current.get(signature)
    if (!key) {key = crypto.randomUUID(); keys.current.set(signature, key)}
    const result = await api<T>(path, {method: 'POST', headers: {'Idempotency-Key': key}, body: serialized})
    keys.current.delete(signature)
    return result
  }
  const act = async (action: () => Promise<void>) => {
    onBusy(true); setError('')
    try {await action()} catch (err) {setError(failure(err)); showNotice(failure(err), true)} finally {onBusy(false)}
  }
  return <section className="registry-panel resource-generation" aria-label="固定实例数据生成">
    <div className="registry-panel-header"><h3>从固定实例生成示范</h3><span className="registry-chip">MuJoCo · Panda 专家</span></div>
    <div className="registry-panel-body">
      <p>恢复选定实例的初态快照，执行真实推物控制。成功轨迹包含逐步状态、动作和相机图像，经过检查后发布为数据集并关联数据资产。</p>
      {error && <p className="registry-error" role="alert">{error}</p>}
      {!options ? <p role="status">正在读取已采样实例…</p> : !current ? <p>此版本没有与当前完整引用匹配的本机原生采样凭据。请检查实例版本和内容摘要，或重新采样后选择对应实例。</p> : <>
        <form onSubmit={event => {event.preventDefault(); void act(async () => {
          const result = await post<Plan>('/generation-plans', {recipe_id: options.recipe_id, resource_instances: available.filter(item => selected.includes(item.instance.version_id)).map(item => item.instance), target_episodes: target, max_candidates: selected.length, max_steps: steps, max_wall_seconds: seconds, max_bytes: capacity * 1024 ** 2, seed: 0, split})
          setPlan(result); setJob(null); setDataset('')
        })}}>
          <fieldset disabled={busy || !!plan}><legend>同一任务版本的固定实例 · {current.task_name}</legend>
            <div className="resource-generation-options">{available.map(item => <label key={item.instance.version_id}>
              <input type="checkbox" checked={selected.includes(item.instance.version_id)} disabled={!selected.includes(item.instance.version_id) && selected.length >= options.limits.max_instances} onChange={event => {
                const next = event.target.checked ? [...selected, item.instance.version_id] : selected.filter(id => id !== item.instance.version_id)
                setSelected(next); setTarget(value => Math.min(value, Math.max(1, next.length)))
              }}/><span>{item.name}<small>种子 {item.seed_text} · 快照 {item.snapshot_sha256.slice(0, 12)}</small></span>
            </label>)}</div>
            <p className="registry-section-note">每个实例最多产生一条候选。实例种子和物理初态保持不变；重复物理初态不能充当新示范。</p>
            <div className="registry-form">
              <label>目标成功条数<input type="number" min={1} max={Math.max(1, selected.length)} required value={target} onChange={event => setTarget(Number(event.target.value))}/></label>
              <label>每条控制步数上限<input type="number" min={1} max={current.max_steps || options.limits.max_steps} required value={steps} onChange={event => setSteps(Number(event.target.value))}/></label>
              <label>作业时间上限（秒）<input type="number" min={10} max={86400} required value={seconds} onChange={event => setSeconds(Number(event.target.value))}/></label>
              <label>数据容量上限（MiB）<input type="number" min={1} max={8192} required value={capacity} onChange={event => setCapacity(Number(event.target.value))}/></label>
              <label>数据划分<select aria-label="数据划分" value={split} onChange={event => setSplit(event.target.value)}><option value="TRAIN">训练集</option><option value="DEV">开发集</option></select></label>
            </div>
            <button className="button secondary" type="submit" disabled={!selected.length}>检查并冻结生成计划</button>
          </fieldset>
        </form>
        {plan && <div className="resource-generation-result"><h4>生成计划 · {plan.status === 'READY' ? '可执行' : '被阻止'}</h4><code>{plan.id}</code>{plan.reasons?.map((reason, index) => <p className="registry-error" key={index}>{reason}</p>)}
          <div className="registry-actions"><button className="button primary" disabled={busy || plan.status !== 'READY' || !!job} onClick={() => void act(async () => {setJob(await post<Job>('/generations', {plan_id: plan.id})); showNotice('固定实例生成作业已提交')})}>开始原生生成</button>
            <button className="button secondary" disabled={busy || active(job)} onClick={() => void act(async () => {await api(`/resource-generation/plans/${encodeURIComponent(plan.id)}`, {method: 'DELETE'}); setPlan(null); showNotice('计划已归档；已有作业和数据仍保留引用')})}>归档计划并解除表单锁定</button></div>
        </div>}
      </>}
      {job && <div className="resource-generation-result" aria-label="固定实例生成结果"><h4>{labels[job.status] || job.status}</h4><code>{job.id}</code><p>成功 {job.accepted_episodes} / {job.requested_episodes} · 已尝试 {job.attempted_candidates} · 未通过 {job.rejected_candidates}</p>{job.error && <p className="registry-error">{job.error}</p>}{job.stopped_reason && <p>停止原因：{job.stopped_reason}</p>}
        {pollError && <p className="registry-error" role="alert">状态读取失败：{pollError}。作业可能仍在运行。</p>}
        <div className="registry-actions">
          <button className="button secondary" disabled={busy} onClick={() => void act(async () => {setJob(await api<Job>(`/generations/${encodeURIComponent(job.id)}`)); setRevision(value => value + 1)})}>刷新作业状态</button>
          {active(job) && <button className="button secondary" disabled={busy} onClick={() => void act(async () => {setJob(await post<Job>(`/generations/${encodeURIComponent(job.id)}/cancel`, {}))})}>停止生成</button>}
          {plan && ['partial', 'failed', 'interrupted', 'cancelled'].includes(job.status) && <button className="button secondary" disabled={busy} onClick={() => void act(async () => {setJob(await post<Job>(`/generations/${encodeURIComponent(job.id)}/retry`, {}))})}>继续未完成候选</button>}
          {job.dataset_id && <button className="button secondary" onClick={() => setDataset(job.dataset_id!)}>查看数据、图像与导出</button>}
        </div>
      </div>}
      <p className="registry-section-note">离开此页面后，可在「数据生成」查看作业，在「数据集」查看发布结果。未通过任务判据的候选保留原因，不计入成功示范。</p>
      {dataset && <DatasetDetail key={dataset} id={dataset} onClose={() => setDataset('')} onDeleted={() => {setDataset(''); onChanged()}}/>}
    </div>
  </section>
}
