import {useEffect, useRef, useState} from 'react'
import {api} from './api'
import {workspaceHref} from './workspace-navigation'
import './RobodojoEvaluationsPanel.css'

const base = '/robodojo-executions'
const encode = encodeURIComponent
const pageSize = 25
const errorText = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试'
const names: Record<string, string> = {ready: '尚未开始', queued: '排队中', running: '执行中', succeeded: '完成',
  failed: '执行失败', cancelled: '已取消', cleaning_up: '正在清理', loading_policy: '加载策略', evaluating: '原生评测',
  finished: '已结束', not_started: '尚未开始', completed: '完成', incomplete: '未完成', execution_failed: '执行异常'}
type Page<T> = {items: T[]; total: number}
type Stream = {stream_id: string; configuration_id: string; eval_seed: number; requested_cases: number; native_cases: number;
  max_steps: number; status: string; phase: string; run_id: string | null; evaluated_cases: number; successes: number;
  task_failures: number; can_execute: boolean; can_resume: boolean; can_cancel: boolean; error: string | null}
type Execution = {id: string; name: string; plan_id: string; created_at: string; classification: string; requested_cases: number;
  protocol_expected_cases: number; streams: Stream[]; results_complete: boolean; deleted?: boolean; deviations: unknown[]}
type Options = {plans: Page<{id: string; name: string; protocol_id: string; archived: boolean}>}
type Attempt = {run_id: string; status: string; created_at: string; error: string | null; run_deleted: boolean}
type Result = {status: string; evaluated_cases: number; successes: number; task_failures: number; video_decode_validated: boolean;
  execution_errors: {count: number; examples: string[]}; cases: {case_id: string; episode_index: number; layout_id: number;
    success: boolean; score: number; videos: Record<string, {size_bytes: number}>; missing_cameras: string[]}[]}

const hasActiveStreams = (execution: Execution) => execution.streams.some(row => row.can_cancel || row.status === 'cleaning_up')
const hasActiveExecutions = (page: Page<Execution>) => page.items.some(hasActiveStreams)

function Pagination({offset, total, loading, onChange}: {
  offset: number; total: number; loading: boolean; onChange: (offset: number) => void
}) {
  if (total <= pageSize && offset === 0) return null
  return <div className="rdj-actions" aria-label="分页">
    <button className="button secondary" disabled={loading || offset === 0} onClick={() => onChange(Math.max(0, offset - pageSize))}>上一页</button>
    <span>第 {Math.floor(offset / pageSize) + 1} 页 · 共 {total} 项</span>
    <button className="button secondary" disabled={loading || offset + pageSize >= total} onClick={() => onChange(offset + pageSize)}>下一页</button>
  </div>
}

function useResource<T>(path: string, active: boolean, revision: string, polling: boolean | ((data: T) => boolean) = false) {
  const [state, setState] = useState<{path: string; data: T | null; loading: boolean; error: string}>({path, data: null, loading: true, error: ''})
  useEffect(() => {
    if (!active || !path) return
    const controller = new AbortController()
    let timer = 0
    setState(old => ({path, data: old.path === path ? old.data : null, loading: true, error: ''}))
    const load = async () => {
      try {
        const data = await api<T>(path, {signal: controller.signal})
        if (!controller.signal.aborted) {
          setState({path, data, loading: false, error: ''})
          if (typeof polling === 'function' ? polling(data) : polling) timer = window.setTimeout(() => void load(), 2500)
        }
      } catch (error) {
        if (!controller.signal.aborted) setState(old => ({...old, loading: false, error: errorText(error)}))
      }
    }
    void load()
    return () => {controller.abort(); window.clearTimeout(timer)}
  }, [path, active, revision, polling])
  return state.path === path ? state : {path, data: null, loading: true, error: ''}
}

export default function RobodojoEvaluationsPanel({active, navigation, onNavigate, refreshToken}: {
  active: boolean; navigation: URLSearchParams; onNavigate: (patch: Record<string, string | undefined>) => void; refreshToken: number
}) {
  const id = navigation.get('execution') || ''
  const creating = !id && (navigation.get('page') === 'new' || navigation.has('plan'))
  const scope = `${active}:${navigation.toString()}`
  const [revision, setRevision] = useState(0), [planId, setPlanId] = useState(navigation.get('plan') || '')
  const [name, setName] = useState('RoboDojo 原生评测'), [asset, setAsset] = useState('assets')
  const [wall, setWall] = useState('3600'), [busy, setBusy] = useState(''), [error, setError] = useState('')
  const [preview, setPreview] = useState<{key: string; count: number; classification: string} | null>(null)
  const pending = useRef<AbortController | null>(null), key = useRef({body: '', value: ''})
  const currentScope = useRef(scope); currentScope.current = scope
  useEffect(() => {
    setBusy(''); setError('')
    if (navigation.has('plan')) setPlanId(navigation.get('plan')!)
    return () => {pending.current?.abort(); pending.current = null}
  }, [scope])
  const [planOffset, setPlanOffset] = useState(0)
  const [listOffset, setListOffset] = useState(0)
  const [attemptOffset, setAttemptOffset] = useState(0)
  const stamp = `${refreshToken}:${revision}`
  const options = useResource<Options>(`${base}/options?offset=${planOffset}&limit=${pageSize}`, active && creating, stamp)
  const records = useResource<Page<Execution>>(`${base}?offset=${listOffset}&limit=${pageSize}`, active && !creating && !id, stamp, hasActiveExecutions)
  const detail = useResource<Execution>(id ? `${base}/${encode(id)}` : '', active && !!id, stamp, hasActiveStreams)
  const stream = detail.data?.streams.find(row => row.stream_id === navigation.get('stream')) || detail.data?.streams[0]
  const streamPath = stream ? `${base}/${encode(id)}/streams/${encode(stream.stream_id)}` : ''
  const history = useResource<Page<Attempt>>(streamPath ? `${streamPath}/attempts?offset=${attemptOffset}&limit=${pageSize}` : '', active && !!stream, stamp, !!detail.data && hasActiveStreams(detail.data))
  useEffect(() => setAttemptOffset(0), [streamPath])
  const runId = navigation.get('attempt') || stream?.run_id || ''
  const attemptPath = streamPath && runId ? streamPath + '/attempts/' + encode(runId) : ''
  const attempt = useResource<{phase: string; result: Result | null}>(attemptPath, active && !!attemptPath, stamp,
    !!stream && ['queued', 'running', 'cleaning_up'].includes(stream.status))
  const body = JSON.stringify({plan_id: planId, name: name.trim(), asset_component: asset})
  const validPreview = preview?.key === body ? preview : null

  async function action<T>(label: string, path: string, payload: unknown, done: (data: T) => void, idempotency?: string) {
    if (pending.current) return
    const controller = new AbortController(), origin = currentScope.current
    pending.current = controller; setBusy(label); setError('')
    try {
      const data = await api<T>(path, {method: 'POST', body: JSON.stringify(payload), signal: controller.signal,
        headers: idempotency ? {'Idempotency-Key': idempotency} : undefined})
      if (!controller.signal.aborted && origin === currentScope.current) {done(data); setRevision(v => v + 1)}
    } catch (error) {
      if (!controller.signal.aborted && origin === currentScope.current) setError(errorText(error))
    } finally {
      if (pending.current === controller) {pending.current = null; setBusy('')}
    }
  }
  const check = () => {
    setPreview(null)
    void action<{requested_cases: number; classification: string}>('正在核验当前安装…', base + '/preview', JSON.parse(body), data =>
      setPreview({key: body, count: data.requested_cases, classification: data.classification}))
  }
  const create = () => {
    if (!validPreview) return
    if (key.current.body !== body) key.current = {body, value: crypto.randomUUID()}
    void action<{id: string}>('正在冻结任务…', base, JSON.parse(body), data => onNavigate({execution: data.id, page: undefined,
      plan: undefined, stream: undefined, attempt: undefined}), key.current.value)
  }
  const execute = (row: Stream, method: 'execute' | 'resume' | 'cancel') => {
    if (method === 'cancel') {pending.current?.abort(); pending.current = null; setBusy('')}
    if (method !== 'cancel' && (!Number.isInteger(Number(wall)) || Number(wall) < 1 || Number(wall) > 86400)) {
      setError('墙钟预算须为1–86400秒的整数'); return
    }
    void action(method === 'cancel' ? '正在请求停止…' : '正在核验并入队…',
      `${base}/${encode(id)}/streams/${encode(row.stream_id)}/${method}`,
      method === 'cancel' ? {} : {wall_seconds: Number(wall)}, () => {})
  }
  const issues = [error, options.error, records.error, detail.error, history.error, attempt.error].filter(Boolean)
  return <section className="rdj-workspace" aria-label="RoboDojo评测">
    <header className="rdj-heading"><div><p className="rdj-eyebrow">原生评测 · arx_x5 双臂 · Pi05</p><h2>RoboDojo 任务</h2></div>
      <div className="rdj-actions"><button className="button secondary" onClick={() => setRevision(v => v + 1)}>刷新</button>
        <button className="button secondary" onClick={() => onNavigate({page: 'list', execution: undefined, plan: undefined, stream: undefined, attempt: undefined})}>任务列表</button>
        <button className="button primary" onClick={() => onNavigate({page: 'new', execution: undefined, plan: undefined, stream: undefined, attempt: undefined})}>新建任务</button></div></header>
    <p className="rdj-note">当前接入固定 seed 0 检查点。原生流程与模型闭环仍在验收，不提供官方成绩。
      官方参考为42个基础任务、54个配置、3个seed共6,300例；当前子集与预算差异单独记录。</p>
    {issues.map((issue, i) => <p key={i} className="alert error" role="alert">{issue}</p>)}
    {busy && <p role="status">{busy}</p>}
    {creating ? <article className="rdj-card"><h3>绑定固定方案</h3>
      <p>先在<a href={workspaceHref('evaluation', 'protocols', {page: 'new'})}>评测方案</a>中选择 RoboDojo、任务范围和 seed 0，再核验当前安装。</p>
      <div className="rdj-form"><label>任务名称<input disabled={!!busy} value={name} maxLength={160} onChange={e => setName(e.target.value)}/></label>
        <label>固定方案<select disabled={!!busy} value={planId} onChange={e => setPlanId(e.target.value)}><option value="">请选择</option>
          {planId && !options.data?.plans.items.some(row => row.id === planId) && <option value={planId}>{planId}</option>}
          {options.data?.plans.items.filter(row => row.protocol_id === 'robodojo-simulation42.v1' && !row.archived).map(row => <option key={row.id} value={row.id}>{row.name}</option>)}</select></label>
        <label>已安装资产范围<select disabled={!!busy} value={asset} onChange={e => setAsset(e.target.value)}><option value="assets">完整官方资产</option>
          <option value="assets-stack-bowls-seed0">stack_bowls · seed 0 最小组件</option></select></label></div>
      {options.data && <Pagination offset={planOffset} total={options.data.plans.total} loading={!!busy || options.loading} onChange={setPlanOffset}/>}
      <div className="rdj-actions"><button className="button secondary" disabled={!!busy || !planId || !name.trim()} onClick={check}>核验安装与方案</button>
        <button className="button primary" disabled={!!busy || !validPreview} onClick={create}>冻结并创建任务</button></div>
      {validPreview && <p role="status">当前输入核验通过：{validPreview.count}例 · {validPreview.classification === 'custom' ? '自定义方案' : '官方范围子集'}。原生验收仍待执行。</p>}
    </article> : !id ? <><div className="rdj-grid">{records.loading && !records.data && <p role="status">正在读取任务…</p>}
      {records.data?.items.map(row => <article className="rdj-card" key={row.id}><h3>{row.name}</h3><p>{row.requested_cases}例 · {row.results_complete ? '执行完成' : '未完成'}</p>
        <button className="button secondary" onClick={() => onNavigate({execution: row.id, page: undefined, plan: undefined, stream: undefined, attempt: undefined})}>查看进度与证据</button></article>)}
      {records.data?.total === 0 && <p>尚无新任务。创建固定方案后开始原生验证。</p>}</div>
      {records.data && <Pagination offset={listOffset} total={records.data.total} loading={records.loading} onChange={setListOffset}/>}</> : <>
      {detail.loading && !detail.data && <p role="status">正在读取冻结任务…</p>}
      {detail.data && <><article className="rdj-card"><h3>{detail.data.name}</h3><p>{detail.data.classification === 'custom' ? '自定义方案' : '官方范围子集'} · {detail.data.requested_cases}例</p>
        <p><a href={workspaceHref('evaluation', 'protocols', {plan: detail.data.plan_id})}>查看锁定协议、条件和方案差异</a></p>
        <p className="rdj-note">重试将从所选配置首例重新执行，重新加载策略。旧尝试保留供诊断，不计入新尝试的汇总。</p>
        <label className="rdj-budget">每次调用墙钟预算（秒）<input type="number" min="1" max="86400" step="1" value={wall} onChange={e => setWall(e.target.value)}/></label>
        <div className="rdj-grid">{detail.data.streams.map(row => <article className="rdj-stream" key={row.stream_id}>
          <h4>{row.configuration_id}</h4><p>seed {row.eval_seed} · {row.requested_cases} / 原生 {row.native_cases}例 · 步数上限 {row.max_steps}</p>
          <p role="status">{names[row.status] || row.status} · {names[row.phase] || row.phase}</p><p>已记录 {row.evaluated_cases}例：成功 {row.successes}，任务失败 {row.task_failures}</p>
          {row.error && <p className="alert error">{row.error}</p>}<div className="rdj-actions">
            {row.can_execute && <button disabled={!!busy} className="button primary" onClick={() => execute(row, 'execute')}>执行此配置</button>}
            {row.can_resume && <button disabled={!!busy} className="button primary" onClick={() => execute(row, 'resume')}>从首例重试</button>}
            {row.can_cancel && <button className="button secondary" onClick={() => execute(row, 'cancel')}>停止</button>}
            <button className="button secondary" onClick={() => onNavigate({stream: row.stream_id, attempt: undefined})}>查看尝试</button></div></article>)}</div></article>
        {stream && <article className="rdj-card"><h3>{stream.configuration_id} · 尝试与案例证据</h3><div className="rdj-actions">
          {history.data?.items.map(row => <button className="button secondary" key={row.run_id} aria-pressed={runId === row.run_id}
            onClick={() => onNavigate({attempt: row.run_id})}>{names[row.status] || row.status} · {new Date(row.created_at).toLocaleString()}</button>)}</div>
          {history.data && <Pagination offset={attemptOffset} total={history.data.total} loading={history.loading} onChange={setAttemptOffset}/>}
          {attempt.data?.result ? <><p>原生结果：{names[attempt.data.result.status] || attempt.data.result.status} · 执行异常 {attempt.data.result.execution_errors.count}次（与任务失败分开）</p>
            {attempt.data.result.cases.some(row => Object.keys(row.videos).length > 0) && !attempt.data.result.video_decode_validated &&
              <p className="rdj-note">录像已按案例登记；完整解码校验尚未通过，不能作为已验收证据。</p>}
            {attempt.data.result.cases.length === 0 && <p>此次尚未产出原生案例结果或录像。</p>}
            {attempt.data.result.execution_errors.examples.length > 0 && <details><summary>查看执行异常详情</summary>
              {attempt.data.result.execution_errors.examples.map((text, i) => <p className="alert error" key={i}>{text}</p>)}</details>}
            {attempt.data.result.cases.map(row => <article className="rdj-case" key={row.case_id}><h4>案例 {row.episode_index + 1} · {row.success ? '任务成功' : '任务失败'}</h4>
              <p>原生布局索引 {row.layout_id} · 原生得分 {row.score}</p><div className="rdj-videos">{Object.keys(row.videos).map(camera => <figure key={camera}>
                <video controls preload="none" src={`/api${attemptPath}/cases/${encode(row.case_id)}/videos/${encode(camera)}`}/><figcaption>{camera}</figcaption></figure>)}</div>
              {row.missing_cameras.length > 0 && <p>缺少录像：{row.missing_cameras.join('、')}</p>}</article>)}</> : <p>本次尚无已发布结果。正在执行或清理时可查看上方阶段；完成后会显示案例、布局与三相机录像。</p>}</article>}</>}
    </>}
  </section>
}
