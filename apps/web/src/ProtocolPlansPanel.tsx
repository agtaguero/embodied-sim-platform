import {useEffect, useRef, useState} from 'react'
import {api} from './api'
import {workspaceHref, navigateWorkspace} from './workspace-navigation'
import './protocol-plans.css'

type Blocker = {code: string; detail: string}
type Configuration = {id: string; task_id: string; groups: Record<string, string>; robot_id: string; max_steps: number | null; episodes: number; eval_seeds: (number | null)[]}
type Protocol = {id: string; name: string; sha256: string; benchmark_id: string; expected_cases: number; blockers: Blocker[]; configurations: Configuration[]}
type Selection = {protocol_id: string; expected_sha256: string; configuration_ids?: string[]; overrides?: Record<string, unknown>}
type Summary = {blockers: Blocker[]; protocol: {id: string; sha256: string}; classification: string; protocol_expected_cases: number; reference_selected_cases: number; requested_cases: number; blocked_cases: number; selected_configurations: number; requested_base_tasks: number; case_set_sha256: string; deviations: {configuration_id: string; field: string; reference: unknown; requested: unknown}[]; incomplete_aggregation_groups: {task_id: string; missing_configuration_ids: string[]}[]}
type Saved = {binding?: {catalog_status: string; planner_status: string}; id: string; name: string; created_at: string; archived: boolean; selection: Selection; plan: Summary; source_plan_id?: string}
type Page<T> = {items: T[]; total: number}
type Case = {case_id: string; task_id: string; configuration_id: string; episode_index: number; eval_seed: number | null; scenario: Record<string, unknown>; blockers: Blocker[]}
const titles: Record<string, string> = {'libero-full130-reference.v1': 'LIBERO · 130 任务参考协议', 'libero-full130-platform-adapter.v2': 'LIBERO · 平台实验适配协议 v2', 'robotwin-easy-hard.v2': 'RoboTwin · Easy / Hard v2 · 原生双臂', 'robocasa-target50-pretrain.v2': 'RoboCasa · 50 任务 / pretrain v2 · 原生顺序流', 'robocasa-target50-target.v2': 'RoboCasa · 50 任务 / target v2 · 迁移测试', 'robocasa-target50-pretrain.v1': 'RoboCasa · pretrain v1 · 历史协议', 'robocasa-target50-target.v1': 'RoboCasa · target v1 · 历史协议', 'robodojo-simulation42.v1': 'RoboDojo · 42 基础任务'}
const kinds: Record<string, string> = {complete: '完整目录', official_subset: '协议子集', custom: '自定义条件'}
const fields = [['episodes', '每配置回合数'], ['max_steps', '评分步数上限'], ['max_time_seconds', '执行时间上限（秒）'], ['warmup_steps', '初始化等待步数'], ['eval_seeds', '评测种子（逗号分隔）'], ['initial_state_indices', '保存初态索引（逗号分隔）'], ['robot_id', '机器人本体'], ['controller', '控制方式']] as const
const failure = (e: unknown) => e instanceof Error ? e.message : '请求失败'
const display = (v: unknown) => v == null ? '待核定' : typeof v === 'object' ? JSON.stringify(v) : String(v)

export default function ProtocolPlansPanel({active = true, navigation, onNavigate}: {active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const [catalog, setCatalog] = useState<Protocol[]>([]), [protocol, setProtocol] = useState<Protocol | null>(null)
  const [mode, setMode] = useState('complete'), [selected, setSelected] = useState<string[]>([]), [query, setQuery] = useState('')
  const [values, setValues] = useState<Record<string, string>>({}), [name, setName] = useState('我的评测任务集')
  const [preview, setPreview] = useState<Summary | null>(null), [saved, setSaved] = useState<Saved | null>(null)
  const [history, setHistory] = useState<Page<Saved>>({items: [], total: 0}), [historyOffset, setHistoryOffset] = useState(0)
  const [sets, setSets] = useState<Saved[]>([]), [setId, setSetId] = useState(''), [historyId, setHistoryId] = useState('')
  const [cases, setCases] = useState<Page<Case>>({items: [], total: 0}), [offset, setOffset] = useState(0)
  const [busy, setBusy] = useState(''), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const requestKey = useRef({body: '', key: ''})
  const savedRequest = useRef<AbortController | null>(null)
  useEffect(() => () => savedRequest.current?.abort(), [active])
  const invalidate = () => {setPreview(null); setSaved(null); setNotice('')}
  const act = async (label: string, work: () => Promise<void>) => {setBusy(label); setError(''); try {await work()} catch (e) {setError(failure(e))} finally {setBusy('')}}
  const loadProtocol = async (id: string, selection?: Selection, signal?: AbortSignal) => {
    const p = await api<Protocol>(`/evaluation-protocols/${encodeURIComponent(id)}`, {signal})
    if (signal?.aborted) return
    if (selection && selection.expected_sha256 !== p.sha256) throw new Error('保存的协议身份与当前目录不同，不能自动升级；请另建计划。')
    setProtocol(p); setSelected(selection?.configuration_ids || p.configurations.map(c => c.id)); setQuery('')
    const overrides = selection?.overrides || {}; setValues(Object.fromEntries(Object.entries(overrides).map(([k, v]) => [k, Array.isArray(v) ? v.join(',') : String(v)])))
    setMode(Object.keys(overrides).length ? 'custom' : selection?.configuration_ids?.length && selection.configuration_ids.length !== p.configurations.length ? 'subset' : 'complete')
    invalidate()
  }
  const refreshLists = async () => {
    const [h, s] = await Promise.all([api<Page<Saved>>(`/protocol-plans?offset=${historyOffset}&limit=20`), api<Page<Saved>>('/protocol-task-sets?limit=50')])
    setHistory(h); setSets(s.items)
  }
  useEffect(() => {
    if (!active || catalog.length) return
    let alive = true
    void act('读取协议', async () => {
      const v = await api<{items: Protocol[]}>('/evaluation-protocols'); if (!alive) return
      // Prefer the current platform adapter only when the server advertises it.
      // Saved plans still load their exact protocol ID and frozen digest.
      const preferred = 'libero-full130-platform-adapter.v2'
      const current = v.items.filter(item => item.id !== 'libero-full130-platform-adapter.v1')
      const items = [...current.filter(item => item.id === preferred), ...current.filter(item => item.id !== preferred)]
      setCatalog(items); if (items.length && !navigation?.get('plan')) await loadProtocol(items[0].id); await refreshLists()
    })
    return () => {alive = false}
  }, [active])
  useEffect(() => {if (!active) return; void api<Page<Saved>>(`/protocol-plans?offset=${historyOffset}&limit=20`).then(setHistory).catch(e => setError(failure(e)))}, [active, historyOffset])
  useEffect(() => {
    if (!active) return
    setCases({items: [], total: 0}); if (!saved) return
    const controller = new AbortController()
    void api<Page<Case>>(`/protocol-plans/${saved.id}/cases?offset=${offset}&limit=25`, {signal: controller.signal}).then(setCases).catch(e => {if (!controller.signal.aborted) setError(failure(e))})
    return () => controller.abort()
  }, [active, saved?.id, offset])
  const selection = (): Selection => {
    if (!protocol) throw new Error('请选择协议')
    const overrides: Record<string, unknown> = {}
    if (mode === 'custom') for (const [key, value] of Object.entries(values)) {
      if (!value.trim()) continue
      if (key === 'robot_id' || key === 'controller') overrides[key] = value.trim()
      else if (key === 'eval_seeds' || key === 'initial_state_indices') {
        const parts = value.split(',').map(s => s.trim()); if (parts.some(s => !/^\d+$/.test(s))) throw new Error('种子与初态索引请填写以逗号分隔的非负整数')
        overrides[key] = parts.map(Number)
      } else {if (!/^\d+$/.test(value.trim())) throw new Error('数值条件必须为非负整数'); overrides[key] = Number(value)}
    }
    return {protocol_id: protocol.id, expected_sha256: protocol.sha256, ...(mode === 'complete' ? {} : {configuration_ids: selected}), ...(Object.keys(overrides).length ? {overrides} : {})}
  }
  const openSaved = async (id: string) => {
    savedRequest.current?.abort()
    const controller = new AbortController(); savedRequest.current = controller
    setSaved(null); setPreview(null); setProtocol(null); setError(''); appliedPlan.current = ''
    try {
      const v = await api<Saved>(`/protocol-plans/${encodeURIComponent(id)}`, {signal: controller.signal})
      if (controller.signal.aborted) return
      try {await loadProtocol(v.selection.protocol_id, v.selection, controller.signal)} catch (e) {
        if (controller.signal.aborted) return
        setProtocol(null); setSelected([]); setNotice(`已读取历史快照。${failure(e)}`)
      }
      if (controller.signal.aborted) return
      appliedPlan.current = v.id; setName(v.name); setSaved(v); setPreview(v.plan); setOffset(0); onNavigate?.({plan: v.id})
    } catch (e) {if (!controller.signal.aborted) throw e}
    finally {if (savedRequest.current === controller) savedRequest.current = null}
  }
  const requestedPlan = navigation?.get('plan') || ''
  const appliedPlan = useRef('')
  useEffect(() => {
    if (!active) return
    if (!requestedPlan) {if (appliedPlan.current) {appliedPlan.current = ''; setSaved(null); setPreview(null)} return}
    if (requestedPlan === appliedPlan.current || !catalog.length) return
    void act('读取指定计划', () => openSaved(requestedPlan))
  }, [active, requestedPlan, catalog.length])
  const persist = async (kind: 'plan' | 'set') => {
    const body = JSON.stringify({name, selection: selection()})
    if (requestKey.current.body !== kind + body) requestKey.current = {body: kind + body, key: crypto.randomUUID()}
    const v = await api<Saved>(kind === 'plan' ? '/protocol-plans' : '/protocol-task-sets', {method: 'POST', headers: {'Idempotency-Key': requestKey.current.key}, body})
    setPreview(v.plan); if (kind === 'plan') {setSaved(v); setOffset(0); appliedPlan.current = v.id; onNavigate?.({plan: v.id})}
    setNotice(kind === 'plan' ? '已保存固定协议与全部案例；可前往对应执行页面预览真实执行资格。' : '任务集已保存，可在后续计划中复用。'); await refreshLists()
  }
  const visible = protocol?.configurations.filter(c => `${c.id} ${Object.values(c.groups).join(' ')}`.toLowerCase().includes(query.toLowerCase())) || []
  return <section id="protocol-plans" className="section-panel protocol-plans" aria-label="版本化评测协议与任务集">
    <div className="section-heading"><div><h2>版本化评测协议与任务集</h2><p>固定协议、覆盖范围与案例分母，保存完整目录、子集或自定义条件。</p></div><span className="badge status-queued">计划工作台</span></div>
    <div className="protocol-body">
      <p className="protocol-note">先保存固定计划，再绑定模型与真实执行。LIBERO 在独立执行页绑定模型；RoboTwin v2 与 RoboCasa v2 分别前往 π0.5 的专属原生工作台。RoboCasa target 使用 pretrain checkpoint 做迁移测试。完整目录表示协议覆盖范围，不代表官方排行榜成绩。</p>
      {error && <p className="registry-error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
      <fieldset disabled={!!busy}><legend>计划范围</legend><div className="protocol-form">
        <label>版本化协议<select aria-label="版本化协议" value={protocol?.id || ''} onChange={e => void act('读取协议', () => loadProtocol(e.target.value))}><option value="" disabled>请选择协议版本</option>{catalog.map(p => <option key={p.id} value={p.id}>{titles[p.id] || p.name} · {p.expected_cases.toLocaleString()} 案例</option>)}</select></label>
        <label>覆盖方式<select aria-label="覆盖方式" value={mode} onChange={e => {setMode(e.target.value); invalidate()}}><option value="complete">完整协议目录</option><option value="subset">选择协议子集</option><option value="custom">自定义评测条件</option></select></label>
        <label>计划／任务集名称<input maxLength={100} value={name} onChange={e => setName(e.target.value)}/></label>
        <label>复用最近的任务集<select aria-label="复用最近的任务集" value={setId} onChange={e => setSetId(e.target.value)}><option value="">选择已保存任务集</option>{sets.map(s => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
      </div><button className="button secondary" disabled={!setId} onClick={() => void act('读取任务集', async () => {const s = await api<Saved>(`/protocol-task-sets/${setId}`); await loadProtocol(s.selection.protocol_id, s.selection); setName(s.name); setNotice('已读取固定版本任务集，请预览或保存为新的计划。')})}>应用任务集</button>
      {mode !== 'complete' && <div className="protocol-selection"><label>筛选任务或分组<input value={query} onChange={e => setQuery(e.target.value)} placeholder="任务名称、套件、难度…"/></label><div className="protocol-actions"><span>已选 {selected.length} / {protocol?.configurations.length || 0} 个配置</span><button className="text-button" onClick={() => {setSelected([...new Set([...selected, ...visible.map(c => c.id)])]); invalidate()}}>选中筛选结果</button><button className="text-button" onClick={() => {setSelected([]); invalidate()}}>清空选择</button></div><div className="protocol-choices">{visible.map(c => <label key={c.id}><input type="checkbox" checked={selected.includes(c.id)} onChange={e => {setSelected(old => e.target.checked ? [...old, c.id] : old.filter(id => id !== c.id)); invalidate()}}/><span>{c.task_id}<small>{Object.entries(c.groups).map(([k,v]) => `${k}: ${v}`).join(' · ')} · {c.robot_id} · {display(c.max_steps)} 步</small></span></label>)}</div></div>}
      {mode === 'custom' && <div className="protocol-form protocol-overrides">{fields.filter(([key]) => key !== 'initial_state_indices' || protocol?.benchmark_id === 'libero').map(([key, label]) => <label key={key}>{label}<input value={values[key] || ''} placeholder="留空沿用协议" onChange={e => {setValues(old => ({...old, [key]: e.target.value})); invalidate()}}/></label>)}</div>}
      <div className="protocol-actions"><button className="button primary" disabled={!protocol || (mode !== 'complete' && !selected.length)} onClick={() => void act('预览案例', async () => {setSaved(null); setPreview(await api<Summary>('/protocol-plans/preview', {method: 'POST', body: JSON.stringify(selection())}))})}>预览案例计划</button><button className="button secondary" disabled={!protocol || !preview || !name.trim()} onClick={() => void act('保存计划', () => persist('plan'))}>保存评测计划</button><button className="button secondary" disabled={!protocol || !preview || !name.trim()} onClick={() => void act('保存任务集', () => persist('set'))}>保存为任务集</button>{busy && <span role="status">{busy}…</span>}</div>
      </fieldset>
      {preview && <div className="protocol-preview" aria-label="协议案例预览"><h3>{kinds[preview.classification] || preview.classification}{saved ? ` · ${saved.archived ? '已归档' : '已保存'}` : ' · 预览'}</h3><div className="protocol-metrics">{[['协议完整分母', preview.protocol_expected_cases], ['所选配置参考分母', preview.reference_selected_cases], ['实际请求案例', preview.requested_cases], ['规划快照待适配', preview.blocked_cases]].map(([label, value]) => <div key={label}><span>{label}</span><strong>{Number(value).toLocaleString()}</strong></div>)}</div><p>{preview.requested_base_tasks} 个基础任务 · {preview.selected_configurations} 个配置；{saved ? '此处为不可变的规划快照，实时执行资格与结果见独立执行页面。' : '保存计划后，可独立绑定模型并检查真实执行资格。'}</p>
        <details><summary>协议身份与待满足条件</summary><code>{preview.protocol.id}<br/>{preview.protocol.sha256}</code><ul>{preview.blockers.map(b => <li key={b.code}>{b.detail}</li>)}</ul><p>案例集合摘要：<code>{preview.case_set_sha256}</code></p></details>
        {!!preview.incomplete_aggregation_groups.length && <p role="status">{preview.incomplete_aggregation_groups.length} 个基础任务未选全配对配置，不能计算其完整参考指标。</p>}
        {!!preview.deviations.length && <details><summary>自定义条件差异（{preview.deviations.length}）</summary><div className="protocol-scroll"><table><thead><tr><th>配置</th><th>条件</th><th>参考值</th><th>请求值</th></tr></thead><tbody>{preview.deviations.map((d, i) => <tr key={i}><td>{d.configuration_id}</td><td>{fields.find(([key]) => key === d.field)?.[1] || d.field}</td><td>{display(d.reference)}</td><td>{display(d.requested)}</td></tr>)}</tbody></table></div></details>}
        {saved && <><p>计划 <code>{saved.id}</code>{saved.source_plan_id && <> · 来源 <code>{saved.source_plan_id}</code></>}</p><div className="protocol-actions"><a className="button secondary" href={`/api/protocol-plans/${saved.id}/export`} download>下载完整案例报告</a><button className="button secondary" disabled={!!busy} onClick={() => void act('复制计划', async () => {const v = await api<Saved>(`/protocol-plans/${saved.id}/copy`, {method: 'POST', body: JSON.stringify({name: `${name.slice(0,96)}（副本）`})}); await openSaved(v.id); await refreshLists()})}>复制为新计划</button><button className="button secondary" disabled={!!busy || saved.archived} onClick={() => void act('归档计划', async () => {setSaved(await api<Saved>(`/protocol-plans/${saved.id}/archive`, {method: 'POST', body: JSON.stringify({archived: true})})); await refreshLists()})}>归档计划</button>{saved.archived && <button className="button secondary" disabled={!!busy} onClick={() => void act('解除归档', async () => {setSaved(await api<Saved>(`/protocol-plans/${saved.id}/archive`, {method: 'POST', body: JSON.stringify({archived: false})})); await refreshLists()})}>解除归档</button>}</div>
          <details><summary>查看已保存案例（{preview.requested_cases.toLocaleString()}）</summary><div className="protocol-scroll"><table><thead><tr><th>配置</th><th>回合</th><th>种子／初态</th><th>状态</th></tr></thead><tbody>{cases.items.map(c => <tr key={c.case_id}><td>{c.configuration_id}</td><td>{c.episode_index + 1}</td><td>{c.scenario.kind === 'valid_seed_slots' ? '有效种子待原生筛选' : c.scenario.init_state_index != null ? `保存初态 ${c.scenario.init_state_index}` : '实际布局待核定'}<small>评测种子：{display(c.eval_seed)}</small></td><td>等待适配<details><summary>原因</summary>{c.blockers.map((b, i) => <p key={i}>{b.detail}</p>)}</details></td></tr>)}</tbody></table></div><div className="protocol-actions"><button className="button secondary" disabled={offset === 0} onClick={() => setOffset(old => Math.max(0, old - 25))}>上一页案例</button><span>{cases.total ? offset + 1 : 0}–{Math.min(offset + 25, cases.total)} / {cases.total}</span><button className="button secondary" disabled={offset + 25 >= cases.total} onClick={() => setOffset(old => old + 25)}>下一页案例</button></div></details>
        </>}
      </div>}
      {saved && <div className="protocol-note" aria-label="固定计划执行入口"><p>执行使用此计划的固定身份和原始分母；切换页面不会启动模型或仿真。</p><div className="protocol-actions"><button className="button primary" onClick={() => navigateWorkspace('evaluation', saved.plan.protocol.id.startsWith('robotwin-') ? 'robotwin' : saved.plan.protocol.id.startsWith('robocasa-') ? 'robocasa' : 'libero', {plan: saved.id})}>使用此计划进入执行</button><a className="button secondary" href={workspaceHref('evaluation', 'comparisons', {plan: saved.id, source: saved.plan.protocol.id.startsWith('robotwin-') ? 'robotwin_native' : saved.plan.protocol.id.startsWith('robocasa-') ? 'robocasa_native_stream' : 'protocol_cases'})}>比较此计划的结果</a></div></div>}
      <details className="protocol-history"><summary>读取已保存的评测计划</summary><div className="protocol-form"><label>计划历史<select aria-label="计划历史" value={historyId} onChange={e => setHistoryId(e.target.value)}><option value="">选择计划</option>{history.items.map(s => <option key={s.id} value={s.id}>{s.name} · {s.archived ? '已归档' : '已保存'} · {s.id}</option>)}</select></label></div><div className="protocol-actions"><button className="button secondary" disabled={!!busy || !historyId} onClick={() => void act('读取计划', () => openSaved(historyId))}>读取计划</button><button className="text-button" disabled={historyOffset === 0 || !!busy} onClick={() => setHistoryOffset(old => Math.max(0, old - 20))}>上一页历史</button><span>{history.total} 份计划</span><button className="text-button" disabled={historyOffset + 20 >= history.total || !!busy} onClick={() => setHistoryOffset(old => old + 20)}>下一页历史</button></div></details>
    </div>
  </section>
}
