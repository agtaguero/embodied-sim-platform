import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { Reference } from './ResourceCenter'
import { sameReference } from './generation-navigation'
import type { GenerationNavigation } from './generation-navigation'

type Options = {models: {id: string; name: string}[]; instances: {instance: Reference; name: string; task_name: string; max_steps: number; seed_text: string}[]}
type Attempt = {id: string; ordinal: number; run_id: string; run_status: string; status: string; policy_seed: number; outcome?: string; steps?: number; error?: string; asset_version_id?: string}
type Plan = {id: string; status: string; archived: boolean; reason?: string; request: Record<string, unknown>; conditions: string[]; attempts: Attempt[]; outcomes: Record<string, number>; published_episodes: number; unique_source_families: number; elapsed_seconds: number; reserved_storage_bytes: number; candidate_policy_seeds: number[]; storage_budget_scope: string; reasons?: string[]}
export type RolloutVersion = {id: string; archived: boolean; availability: string; integrity: string; readability: string; task_result: string; notice?: string; descriptor: {files: {path: string; size_bytes: number | null}[]}; rollout_binding?: {report: {outcome: string; steps: number; frames: number; model_id: string; policy_seed: number; snapshot_sha256: string; implementation_sha256: string}}}
const errorMessage = (error: unknown) => error instanceof Error ? error.message : '请求失败'
const names: Record<string, string> = {READY: '已冻结', RUNNING: '采集中', CANCELLING: '停止清理中', CANCELLED: '已停止', COMPLETE: '目标已完成', BUDGET_EXHAUSTED: '预算耗尽', BLOCKED: '需处理', SUCCESS: '任务成功', TASK_FAILURE: '到达时限，任务未成功', EXECUTION_ERROR: '执行异常', PENDING: '等待处理', PUBLISHED: '已发布', DIAGNOSTIC: '仅诊断', queued: '排队', running: '执行', succeeded: '执行完成', failed: '异常', cancelled: '已取消'}
const running = (plan: Plan | null) => !!plan && ['RUNNING', 'CANCELLING'].includes(plan.status)
const mib = (value: number) => `${(value / 1024 ** 2).toFixed(1)} MiB`

export function RolloutStatus({version, onChanged}: {version: RolloutVersion; onChanged: () => void | Promise<void>}) {
  const [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [frame, setFrame] = useState(0)
  const [preview, setPreview] = useState<{frame: number; agentview_png_base64: string; wrist_png_base64: string} | null>(null)
  useEffect(() => {setFrame(0); setPreview(null); setError('')}, [version.id])
  const showFrame = async (index: number) => {
    setBusy(true); setError('')
    try {setPreview(await api(`/data-asset-versions/${version.id}/rollout-preview?frame=${index}`)); setFrame(index)}
    catch (e) {setError(errorMessage(e))} finally {setBusy(false)}
  }
  const report = version.rollout_binding?.report
  if (!report) return null
  return <section className="registry-section"><h3>真实模型 rollout</h3>
    <p>{names[report.outcome] || report.outcome} · {report.steps} 个动作 / {report.frames} 个观测 · 策略 seed {report.policy_seed}</p>
    <p>文件 {version.availability} · 完整性 {version.integrity} · 格式 {version.readability}</p>
    <p>保存双相机、机器人状态、原始与执行动作、物理判据和 integration state。格式通过不代表成功示范、官方成绩或训练准入。</p>
    {!version.archived && <p><a className="button secondary" href={`/api/data-asset-versions/${version.id}/rollout-download`} download>下载完整数据集 ZIP</a> · 打包时独立核验全部文件，临时副本在下载结束或断开后清理。</p>}
    <div className="generation-actions"><button type="button" className="button secondary" disabled={busy || version.archived} onClick={() => void showFrame(0)}>首帧双相机</button><button type="button" className="button secondary" disabled={busy || version.archived} onClick={() => void showFrame(report.steps)}>末帧双相机</button><label>观测帧编号<input aria-label="Rollout 观测帧编号" type="number" min={0} max={report.steps} value={frame} onChange={e => setFrame(Number(e.target.value))}/></label><button type="button" className="button secondary" disabled={busy || version.archived || !Number.isInteger(frame) || frame < 0 || frame > report.steps} onClick={() => void showFrame(frame)}>预览指定帧</button></div>
    {busy && <p role="status">CPU 文件校验与读回中…</p>}
    {preview && <div><p>第 {preview.frame} / {report.steps} 帧 · 原数组保存模型输入方向；以下展示经 180° 逆转回原生相机方向。</p><div style={{display: 'flex', flexWrap: 'wrap', gap: '1rem'}}><figure><img width={256} height={256} src={`data:image/png;base64,${preview.agentview_png_base64}`} alt={`Rollout 第${preview.frame}帧场景相机`}/><figcaption>场景相机 · 原生显示方向</figcaption></figure><figure><img width={256} height={256} src={`data:image/png;base64,${preview.wrist_png_base64}`} alt={`Rollout 第${preview.frame}帧腕部相机`}/><figcaption>腕部相机 · 原生显示方向</figcaption></figure></div></div>}
    <button type="button" className="button secondary" disabled={busy || version.archived} onClick={() => {setBusy(true); setError(''); void api(`/data-asset-versions/${version.id}/rollout-check`, {method: 'POST'}).then(onChanged).catch(e => setError(errorMessage(e))).finally(() => setBusy(false))}}>{busy ? '独立 CPU 检查中…' : '重新校验与格式读回'}</button>
    {error && <p role="alert" className="generation-error">{error}</p>}
    <details><summary>冻结身份与文件读回</summary><p>模型 {report.model_id}<br/>快照 <code>{report.snapshot_sha256}</code><br/>采集实现 <code>{report.implementation_sha256}</code></p>
      {version.descriptor.files.map(file => <div key={file.path}><a href={`/api/data-asset-versions/${version.id}/rollout-files/${file.path}`} download>{file.path}</a> · {mib(file.size_bytes || 0)}</div>)}
    </details>
  </section>
}

export default function ModelGenerationPanel({showNotice, navigation = null}: {showNotice: (message: string, error?: boolean) => void; navigation?: GenerationNavigation | null}) {
  const [options, setOptions] = useState<Options | null>(null), [error, setError] = useState(''), [busy, setBusy] = useState(false)
  const [modelId, setModelId] = useState(''), [instanceId, setInstanceId] = useState('')
  const [name, setName] = useState('模型采集'), [instruction, setInstruction] = useState('Push the cube to the goal marker.'), [locale, setLocale] = useState('en')
  const [seed, setSeed] = useState(42), [steps, setSteps] = useState(360), [target, setTarget] = useState(1), [candidates, setCandidates] = useState(1)
  const [seconds, setSeconds] = useState(1800), [attemptSeconds, setAttemptSeconds] = useState(600), [storage, setStorage] = useState(2048), [attemptStorage, setAttemptStorage] = useState(512), [free, setFree] = useState(1024), [split, setSplit] = useState('TRAIN')
  const [plan, setPlan] = useState<Plan | null>(null), [history, setHistory] = useState<Plan[]>([]), [preview, setPreview] = useState<{status: string; reasons?: string[]; conditions?: string[]} | null>(null)
  const [version, setVersion] = useState<RolloutVersion | null>(null), [revision, setRevision] = useState(0)
  const keys = useRef(new Map<string, string>())
  const requestedInstance = navigation?.entrypoint.kind === 'model_collection' ? navigation.entrypoint.instance_ref : undefined
  const [entryNotice, setEntryNotice] = useState(navigation ? '正在核对指定固定实例…' : '')
  const selectedReference = useRef<Reference | null>(requestedInstance || null)
  const optionsLoaded = useRef(false)
  useEffect(() => {
    const controller = new AbortController()
    void Promise.all([api<Options>('/model-generation/options', {signal: controller.signal}), api<{items: Plan[]}>('/model-generation/plans', {signal: controller.signal})]).then(([value, plans]) => {
      if (controller.signal.aborted) return
      setOptions(value); setHistory(plans.items); setModelId(current => current || value.models[0]?.id || '')
      const previous = selectedReference.current
      const firstRead = !optionsLoaded.current
      const target = previous ? value.instances.find(item => sameReference(item.instance, previous)) : !navigation && firstRead ? value.instances[0] : undefined
      optionsLoaded.current = true
      selectedReference.current = target?.instance || null
      setInstanceId(target?.instance.version_id || '')
      if (firstRead && target) setSteps(Math.min(360, target.max_steps))
      if (!target) setPreview(null)
      if (firstRead && navigation) setEntryNotice(target ? `已定位 ${navigation.task_name} 的固定实例 ${target.instance.version_id}。请选择模型并核对指令；尚未预检或冻结采集计划。` : `无法定位 ${navigation.task_name} 的有效固定实例${requestedInstance ? `（${requestedInstance.version_id}）` : '：目录未提供已保存实例'}。未自动选择其他任务，请先保存并验证此任务的实例。`)
      else if (previous && !target) setEntryNotice(`无法定位原选固定实例 ${previous.version_id}：实例已移除或完整引用发生变化。已清空选择，请重新核对实例；未替换为其他任务。`)
    }).catch(e => {if (!controller.signal.aborted) setError(errorMessage(e))})
    return () => controller.abort()
  }, [revision]) // Refresh explicitly after availability changes.
  useEffect(() => {
    if (!running(plan)) return
    const controller = new AbortController(); let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const next = await api<Plan>(`/model-generation/plans/${plan!.id}`, {signal: controller.signal})
        if (controller.signal.aborted) return
        setPlan(next); setError(''); if (running(next)) timer = setTimeout(() => void poll(), 1500)
      } catch (e) {if (!controller.signal.aborted) {setError(errorMessage(e)); timer = setTimeout(() => void poll(), 4000)}}
    }
    timer = setTimeout(() => void poll(), 1000)
    return () => {controller.abort(); clearTimeout(timer)}
  }, [plan?.id, plan?.status])
  useEffect(() => {
    if (!navigation) return
    const timer = window.setTimeout(() => document.getElementById('model-generation-entry')?.scrollIntoView({behavior: 'smooth', block: 'start'}), 50)
    return () => window.clearTimeout(timer)
  }, [navigation])
  const selected = options?.instances.find(item => item.instance.version_id === instanceId && selectedReference.current && sameReference(item.instance, selectedReference.current))
  const request = {name, model_id: modelId, instances: selected ? [selected.instance] : [], instruction_text: instruction, instruction_locale: locale, policy_seed: seed, max_steps: steps, capture: true, max_wall_seconds: attemptSeconds, target_episodes: target, max_candidates: candidates, max_total_seconds: seconds, max_storage_bytes: storage * 1024 ** 2, max_attempt_bytes: attemptStorage * 1024 ** 2, minimum_free_bytes: free * 1024 ** 2, split}
  const act = async (callback: () => Promise<void>) => {setBusy(true); setError(''); try {await callback()} catch (e) {setError(errorMessage(e)); showNotice(errorMessage(e), true)} finally {setBusy(false)}}
  const freeze = async () => {
    if (!selected || !modelId) return
    const body = JSON.stringify(request)
    let key = keys.current.get(body); if (!key) {key = crypto.randomUUID(); keys.current.set(body, key)}
    setPlan(await api<Plan>('/model-generation/plans', {method: 'POST', headers: {'Idempotency-Key': key}, body})); setRevision(x => x + 1)
  }
  const operate = async (operation: string) => {setPlan(await api<Plan>(`/model-generation/plans/${plan!.id}/${operation}`, {method: 'POST'})); setRevision(x => x + 1)}
  const loadVersion = async (id: string) => {setVersion(await api<RolloutVersion>(`/data-asset-versions/${id}`))}
  return <section id="model-generation-entry" className="section-panel generation-section generation-entry-target">
    <div className="section-heading"><div><h2>真实模型采集</h2><p>从已保存的 Panda 实例启动已验证模型。成功与正常到达时限的失败回合分别发布；异常和取消仅保留诊断。本地串行。</p></div><button className="text-button" onClick={() => setRevision(x => x + 1)}>刷新模型与实例</button></div>
    <div className="generation-body">
      {entryNotice && <p className="generation-entry-notice" role="status">{entryNotice}</p>}
      {!options && !error && <p role="status">读取可用模型与固定实例…</p>}
      {options && (!options.models.length || !options.instances.length) && <p>需要一个已验证 READY 模型和已验证的固定 Panda 实例。可先在模型管理及任务实例中完成准备。</p>}
      <form className="generation-form-grid model-collection-form" onChange={() => setPreview(null)} onSubmit={event => {event.preventDefault(); void act(freeze)}}>
        <label>计划名称<input aria-label="计划名称" value={name} maxLength={120} required onChange={e => setName(e.target.value)}/></label>
        <label>已验证模型<select aria-label="已验证模型" value={modelId} required onChange={e => {setModelId(e.target.value); setPreview(null)}}><option value="">选择模型</option>{options?.models.map(m => <option key={m.id} value={m.id}>{m.name || m.id}</option>)}</select></label>
        <label className="generation-wide">固定任务实例<select aria-label="固定任务实例" value={instanceId} required onChange={e => {const item = options?.instances.find(x => x.instance.version_id === e.target.value); selectedReference.current = item?.instance || null; setInstanceId(item?.instance.version_id || ''); setEntryNotice(''); if (item) setSteps(item.max_steps); setPreview(null)}}><option value="">选择已保存实例</option>{options?.instances.map(i => <option key={i.instance.version_id} value={i.instance.version_id}>{i.task_name} · {i.name} · 物理 seed {i.seed_text}</option>)}</select></label>
        <label className="generation-wide">指令<textarea aria-label="指令" value={instruction} required maxLength={2000} onChange={e => setInstruction(e.target.value)}/></label>
        <label>指令语言<select aria-label="指令语言" value={locale} onChange={e => setLocale(e.target.value)}><option value="en">英语</option><option value="zh">中文</option><option value="und">未指定</option></select></label>
        <label>数据划分<select aria-label="数据划分" value={split} onChange={e => setSplit(e.target.value)}><option>TRAIN</option><option>DEV</option><option>TEST</option></select></label>
        {([
          ['起始策略 seed', seed, setSeed, 0, 2147483547], ['每回合控制步上限', steps, setSteps, 1, selected?.max_steps || 600],
          ['完整回合目标（包含正常任务失败）', target, setTarget, 1, 100], ['候选尝试上限', candidates, setCandidates, 1, 100],
          ['计划累计时间（秒，含模型加载）', seconds, setSeconds, 10, 86400], ['单回合原生时间（秒）', attemptSeconds, setAttemptSeconds, 10, 7200],
          ['累计 rollout 存储（MiB，含独立副本）', storage, setStorage, 2, 65536], ['单候选 rollout（MiB）', attemptStorage, setAttemptStorage, 1, 16384], ['保留空闲存储（MiB）', free, setFree, 0, 1048576],
        ] as const).map(([label, value, setter, min, max]) => <label key={label}>{label}<input aria-label={label} type="number" value={value} min={min} max={max} step={1} required onChange={e => setter(Number(e.target.value))}/></label>)}
        <div className="generation-wide generation-actions"><button type="button" className="button secondary" disabled={busy || !selected || !modelId} onClick={() => void act(async () => setPreview(await api('/model-generation/preview', {method: 'POST', body: JSON.stringify(request)})))}>预检冻结条件</button><button className="button" disabled={busy || !selected || !modelId}>冻结采集计划</button></div>
      </form>
      {preview && <div><p>{preview.status === 'READY' ? '预检通过；冻结后才能开始采集' : '预检未通过'}</p><ul>{(preview.reasons?.length ? preview.reasons : preview.conditions || []).map(text => <li key={text}>{text}</li>)}</ul></div>}
      {error && <p role="alert" className="generation-error">{error}</p>}
      <label className="model-collection-history">计划历史<select aria-label="计划历史" value={plan?.id || ''} onChange={e => {if (e.target.value) void act(async () => setPlan(await api(`/model-generation/plans/${e.target.value}`)))}}><option value="">选择历史计划</option>{history.map(item => <option key={item.id} value={item.id}>{String(item.request.name)} · {names[item.status] || item.status} · {item.id.slice(0, 8)}</option>)}</select></label>
      {plan && <div><h3>{String(plan.request.name)} · {names[plan.status] || plan.status}</h3><p><code>{plan.id}</code></p>
        <p>已发布 {plan.published_episodes} / {String(plan.request.target_episodes)} · 尝试 {plan.attempts.length} / {String(plan.request.max_candidates)} · 成功 {plan.outcomes.SUCCESS} · 正常失败 {plan.outcomes.TASK_FAILURE} · 异常 {plan.outcomes.EXECUTION_ERROR}</p>
        <p>{plan.unique_source_families} 个物理来源家族 · 累计 {plan.elapsed_seconds.toFixed(1)} 秒 · 已预留 {mib(plan.reserved_storage_bytes)}</p><p>{plan.storage_budget_scope}</p>
        {plan.reason && <p role="status">{plan.reason}</p>}
        <details><summary>冻结条件与候选策略 seed</summary><pre>{JSON.stringify(plan.request, null, 2)}</pre><p>{plan.candidate_policy_seeds.join('、')}</p><ul>{plan.conditions.map(text => <li key={text}>{text}</li>)}</ul></details>
        <div className="generation-actions">{plan.status === 'READY' && !plan.archived && <button className="button" disabled={busy} onClick={() => void act(() => operate('execute'))}>开始真实模型采集</button>}{running(plan) && <button className="button secondary" disabled={busy} onClick={() => void act(() => operate('cancel'))}>取消并保留诊断</button>}{!running(plan) && !['READY', 'COMPLETE'].includes(plan.status) && !plan.archived && <button className="button secondary" disabled={busy} onClick={() => void act(() => operate('resume'))}>恢复剩余预算</button>}{!running(plan) && !plan.archived && <button className="text-button" disabled={busy} onClick={() => void act(() => operate('archive'))}>归档计划</button>}</div>
        <div className="generation-table-scroll"><table className="generation-table"><thead><tr><th>候选 / 策略 seed</th><th>执行 / 结果</th><th>回合 / 数据资产</th></tr></thead><tbody>{plan.attempts.map(item => <tr key={item.id}><td>#{item.ordinal + 1} / {item.policy_seed}<small>{item.run_id}</small></td><td>{names[item.run_status] || item.run_status} · {names[item.status] || item.status}<br/>{names[item.outcome || ''] || item.outcome}{item.error && <p>{item.error}</p>}</td><td>{item.steps !== undefined && `${item.steps} 步`}{item.asset_version_id && <button className="text-button" onClick={() => void act(() => loadVersion(item.asset_version_id!))}>查看发布文件与读回</button>}</td></tr>)}</tbody></table></div>
      </div>}
      {version && <RolloutStatus version={version} onChanged={() => loadVersion(version.id)}/>}
    </div>
  </section>
}
