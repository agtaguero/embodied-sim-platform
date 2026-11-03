import {useEffect, useRef, useState} from 'react'
import {api} from './api'
import './protocol-comparison.css'

type Progress = {completed_cases: number; finished_cases: number; successes: number; denominator: number; coverage: number; success_rate: number | null}
type Denominators = {protocol_expected_cases: number; reference_selected_cases: number; requested_cases: number; effective_case_denominator: number; requested_base_tasks: number; selected_configurations: number}
type ExecutionChoice = {
  id: string; plan_id: string; plan_name: string; model_id: string; model_name: string; status: string
  protocol: {id: string; sha256: string}; classification: string; capture: boolean; reference_seed?: number | null
  source_kind?: string; created_at: string; denominators: Denominators; progress: Progress; counts: Record<string, number>
}
type Attempt = {ordinal: number; run_id: string; status: string; error?: unknown; run_deleted?: boolean; [key: string]: unknown}
type CaseResult = {execution_status?: string; success?: boolean | number; episodes?: {steps?: number; termination?: unknown}[]; [key: string]: unknown}
type GroupSummary = {id: string; progress: Progress; counts: Record<string, number>; task_failures: number; counted_execution_errors?: number}
type ComparisonCase = {
  case_id: string; task_id: string; configuration_id: string; scenario: Record<string, unknown>; conditions: Record<string, unknown>
  status: string; blockers: {code: string; detail: string}[]; attempts: Attempt[]; result: CaseResult | null
  run_id: string | null; run_deleted: boolean; run_record_available: boolean; error?: unknown; condition_issues: string[]
}
type ComparedExecution = {
  id: string; plan_id: string; plan_name: string; model_id: string; model_name: string
  protocol: {id: string; sha256: string}; classification: string; comparison_scope: string; denominators: Denominators
  conditions_sha256: string; model_identity: unknown; runtime_identity: unknown; implementation_sha256: string
  task_failures: number; counted_execution_errors?: number; native_reference_denominator?: number; results_complete: boolean; progress: Progress; counts: Record<string, number>; case_count: number
  conditions_complete: boolean; condition_issues: string[]; group_summaries: {suites: GroupSummary[]; tasks: GroupSummary[]}
  [key: string]: unknown
}
type ComparisonSnapshot = {
  schema_version: 'protocol-comparison-snapshot.v1'; report_schema_version: 'protocol-execution-comparison.v2'
  id: string; sha256: string; execution_ids: string[]; created_at: string; expires_at: string; download_url: string; bytes: number
  same_conditions: boolean; score_comparison_available: boolean; conditions_complete: boolean
  condition_issues: Record<string, string[]>; differences: {field: string; values: Record<string, unknown>}[]; reasons: string[]
  executions: ComparedExecution[]
  pairwise: {left_execution_id: string; right_execution_id: string; success_rate_difference: number}[]
}
type Page<T> = {items: T[]; total: number}
type CasePage = Page<ComparisonCase> & {offset: number; limit: number}
type AxisPreview = {preview: unknown[]; total: number; sha256: string; truncated: boolean}
const choicePageSize = 10, casePageSize = 20
const statuses: Record<string, string> = {READY: '尚未发起', BLOCKED: '阻塞', queued: '排队中', running: '执行中', succeeded: '执行完成', failed: '执行异常', cancelled: '已取消'}
const classifications: Record<string, string> = {complete: '完整目录', official_subset: '协议子集', custom: '自定义条件'}
const scopes: Record<string, string> = {native_ordered_seed_streams: 'RoboCasa 原生顺序种子流', native_candidate_admitted_slots: 'RoboTwin 原生候选与计分槽位', reference_saved_protocol_cases: '保存的参考协议案例', custom_saved_protocol_cases: '保存的自定义协议案例'}
const denominatorLabels: [keyof Denominators, string][] = [
  ['protocol_expected_cases', '协议完整分母'], ['reference_selected_cases', '所选配置参考分母'],
  ['requested_cases', '实际请求案例'], ['effective_case_denominator', '固定有效分母'],
  ['requested_base_tasks', '基础任务'], ['selected_configurations', '配置数量'],
]
const failure = (error: unknown) => error instanceof Error ? error.message : '请求失败，请重试'
const count = (value: number | undefined) => value == null ? '—' : value.toLocaleString('zh-CN')
const percent = (value: number) => `${(value * 100).toLocaleString('zh-CN', {maximumFractionDigits: 2})}%`
const pretty = (value: unknown) => JSON.stringify(value, (key, item: unknown) => {
  if (/base64/i.test(key) || (typeof item === 'string' && /^data:[^,]*;base64,/i.test(item))) return '[图像内容省略，仅查看证据索引]'
  return item
}, 2)
const show = (value: unknown) => value == null ? '—' : typeof value === 'object' ? pretty(value) : String(value)
const outcome = (item: ComparisonCase) => item.status === 'succeeded' && item.result?.execution_status === 'completed'
  ? item.result.success ? '任务成功' : item.result.native_outcome === 'rollout_error' ? '计分失败（原生动作异常）' : '任务失败（正常结束）'
  : statuses[item.status] || item.status

class SnapshotExpiredError extends Error {
  constructor() {super('比较快照已失效，请点击“更新比较快照”重新生成。')}
}

async function readComparisonResponse<T>(response: Response): Promise<T> {
  if (response.status === 410) throw new SnapshotExpiredError()
  let value: unknown
  try {value = await response.json()} catch {throw new Error(`服务响应无法解析（HTTP ${response.status}）`)}
  if (!response.ok) {
    const error = value as {detail?: unknown; message?: string; error?: string}
    const detail = typeof error.detail === 'string' ? error.detail : Array.isArray(error.detail) ? error.detail.map((item: {msg?: string}) => item.msg).join('；') : error.detail && typeof error.detail === 'object' && 'message' in error.detail && typeof error.detail.message === 'string' ? error.detail.message : ''
    throw new Error(detail || error.message || error.error || `请求失败（HTTP ${response.status}）`)
  }
  return value as T
}

function DifferenceValue({value}: {value: unknown}) {
  if (value && typeof value === 'object' && 'preview' in value && Array.isArray(value.preview) && 'total' in value) {
    const axis = value as AxisPreview
    return <><p>{axis.truncated ? `仅预览前 ${axis.preview.length} / ${count(axis.total)} 项` : `共 ${count(axis.total)} 项`}</p><pre>{pretty(axis.preview)}</pre>{axis.truncated && <small>完整条件可在下方逐案例查看，也可下载完整报告留存。</small>}<details><summary>条件摘要 SHA256</summary><code>{axis.sha256}</code></details></>
  }
  return <pre>{show(value)}</pre>
}

function GroupTable({groups, native = false}: {groups: GroupSummary[]; native?: boolean}) {
  return <div className="pc-table-scroll"><table><thead><tr><th>套件／任务</th><th>固定分母与覆盖</th><th>{native ? '原生计分结果' : '正常完成结果'}</th><th>其他案例状态</th></tr></thead><tbody>{groups.map(group => <tr key={group.id}>
    <td>{group.id}</td><td>固定分母 {count(group.progress.denominator)}<small>{native ? '已计分' : '正常完成'} {count(group.progress.completed_cases)} · 覆盖 {percent(group.progress.coverage)}</small></td>
    <td>任务成功 {count(group.progress.successes)}<small>正常任务失败 {count(group.task_failures)}</small>{native && <small>计分动作异常 {count(group.counted_execution_errors || 0)}</small>}<small>成功率 {group.progress.success_rate === null ? '结果未齐，暂不计算' : percent(group.progress.success_rate)}</small></td>
    <td>异常 {count(group.counts.failed || 0)} · 取消 {count(group.counts.cancelled || 0)}<small>排队 {count(group.counts.queued || 0)} · 执行中 {count(group.counts.running || 0)}</small><small>阻塞 {count(group.counts.BLOCKED || 0)} · 尚未发起 {count(group.counts.READY || 0)}</small></td>
  </tr>)}</tbody></table></div>
}

function CaseTable({snapshotId, execution, expired, onExpired}: {snapshotId: string; execution: ComparedExecution; expired: boolean; onExpired: (value: boolean) => void}) {
  const [offset, setOffset] = useState(0), [revision, setRevision] = useState(0)
  const [page, setPage] = useState<{key: string; data: CasePage} | null>(null)
  const [loading, setLoading] = useState(true), [error, setError] = useState('')
  const requestController = useRef<AbortController | null>(null)
  const requestKey = `${snapshotId}:${execution.id}:${offset}:${revision}`
  useEffect(() => {
    if (expired) {setLoading(false); return}
    const controller = new AbortController()
    requestController.current = controller
    setLoading(true); setError('')
    const query = new URLSearchParams({offset: String(offset), limit: String(casePageSize)})
    void fetch(`/api/protocol-comparisons/${encodeURIComponent(snapshotId)}/executions/${encodeURIComponent(execution.id)}/cases?${query}`, {signal: controller.signal})
      .then(response => readComparisonResponse<CasePage>(response)).then(value => {
        if (value.offset !== offset || value.total !== execution.case_count || value.items.length > casePageSize) throw new Error('案例分页与快照不一致，请更新比较快照。')
        if (!controller.signal.aborted && requestController.current === controller) setPage({key: requestKey, data: value})
      }).catch(reason => {
        if (!controller.signal.aborted && requestController.current === controller) {
          setError(failure(reason))
          if (reason instanceof SnapshotExpiredError) onExpired(true)
        }
      }).finally(() => {
        if (!controller.signal.aborted && requestController.current === controller) setLoading(false)
      })
    return () => {controller.abort(); if (requestController.current === controller) requestController.current = null}
  }, [snapshotId, execution.id, execution.case_count, offset, revision, requestKey, expired, onExpired])
  const changePage = (next: number) => {
    requestController.current?.abort(); requestController.current = null
    setPage(null); setError(''); setLoading(true); setOffset(next)
  }
  const items = page?.key === requestKey ? page.data.items : []
  return <section className="pc-case-section" aria-label={`${execution.model_name} 比较案例`} aria-busy={loading}>
    <h5>{execution.model_name} · 全部冻结案例</h5>
    <p><code>{execution.id}</code> · 保留 {count(execution.case_count)} 个案例，固定有效分母 {count(execution.progress.denominator)}。每页读取 {casePageSize} 个案例。</p>
    {loading && <p role="status">正在读取第 {Math.floor(offset / casePageSize) + 1} 页比较案例…</p>}
    {error && <p className="registry-error" role="alert">案例读取失败：{error}{!expired && <button className="text-button" onClick={() => {setError(''); setLoading(true); setRevision(old => old + 1)}}>重试当前页</button>}</p>}
    {!!items.length && <div className="pc-table-scroll"><table className="pc-case-table"><thead><tr><th>任务／配置／案例</th><th>保存初态与执行条件</th><th>执行状态与任务结果</th><th>尝试与持久证据</th></tr></thead><tbody>{items.map(item => <tr key={item.case_id}>
      <td><strong>{item.task_id}</strong><small>{item.configuration_id}</small><code>{item.case_id}</code></td>
      <td>保存初态／槽位：{show(item.scenario.init_state_index ?? item.scenario.slot_index)}<details><summary>完整案例条件</summary><pre>{pretty({scenario: item.scenario, conditions: item.conditions})}</pre></details>{!!item.condition_issues.length && <details><summary>条件证据缺项（{item.condition_issues.length}）</summary><ul>{item.condition_issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul></details>}</td>
      <td><strong>{outcome(item)}</strong><small>账本状态：{item.status}</small>{item.result?.episodes?.[0] && <small>控制步数：{show(item.result.episodes[0].steps)}<br/>终止：{show(item.result.episodes[0].termination)}</small>}{item.error != null && <p className="pc-error">{show(item.error)}</p>}
        {!!item.blockers.length && <details><summary>阻塞原因（{item.blockers.length}）</summary><ul>{item.blockers.map((blocker, index) => <li key={index}>{blocker.detail}</li>)}</ul></details>}</td>
      <td><strong>{item.attempts.length} 次尝试{item.attempts.length > 1 ? ` · ${item.attempts.length - 1} 次重试` : ''}</strong>
        {item.run_deleted ? <small className="pc-error">关联运行已删除，媒体不可用；持久结果仍保留。</small> : !item.run_record_available ? <small>没有关联运行记录；以持久账本为准。</small> : <small>关联运行记录仍在；附件可用性未检查。</small>}
        <details><summary>结果、来源与证据索引</summary>{item.result ? <pre>{pretty(item.result)}</pre> : <p>尚无持久结果；此案例仍计入固定分母。</p>}<p>关联运行：<code>{item.run_id || '尚无运行'}</code></p></details>
        {!!item.attempts.length && <details><summary>全部尝试记录</summary><ol>{item.attempts.map(attempt => <li key={attempt.ordinal}>第 {attempt.ordinal} 次 · {statuses[attempt.status] || attempt.status}<br/><code>{attempt.run_id}</code>{attempt.run_deleted && <small className="pc-error">此尝试运行已删除，媒体不可用</small>}{attempt.error != null && <p className="pc-error">{show(attempt.error)}</p>}</li>)}</ol></details>}
      </td>
    </tr>)}</tbody></table></div>}
    {!loading && !error && !expired && !items.length && <p className="pc-muted">此执行没有可展示的案例。</p>}
    <div className="protocol-actions"><button className="button secondary" disabled={!offset || expired} onClick={() => changePage(Math.max(0, offset - casePageSize))}>上一页比较案例</button><span>{execution.case_count ? offset + 1 : 0}–{Math.min(offset + casePageSize, execution.case_count)} / {count(execution.case_count)}</span><button className="button secondary" disabled={offset + casePageSize >= execution.case_count || expired} onClick={() => changePage(offset + casePageSize)}>下一页比较案例</button></div>
  </section>
}

function Report({report}: {report: ComparisonSnapshot}) {
  const [expired, setExpired] = useState(false)
  const available = report.score_comparison_available && report.same_conditions && report.conditions_complete && report.executions.every(item => item.results_complete && item.progress.success_rate !== null)
  const executionName = (id: string) => {
    const value = report.executions.find(item => item.id === id)
    return value ? `${value.model_name}（${id}）` : id
  }
  return <div className="pc-report" aria-label="协议执行比较报告">
    <div className="pc-heading"><h4>执行结果比较快照</h4>{expired ? <button className="button secondary" disabled>快照已失效，请更新后下载</button> : <a className="button secondary" href={report.download_url} download={`protocol-comparison-${report.sha256.slice(0, 12)}.json`} onClick={event => {if (Date.now() >= Date.parse(report.expires_at)) {event.preventDefault(); setExpired(true)}}}>下载当前比较 JSON</a>}</div>
    {expired && <p className="pc-warning" role="alert">比较快照已失效，请点击“更新比较快照”重新生成。已下载的完整报告可继续留存。</p>}
    <p className={available ? 'pc-notice' : 'pc-warning'} role="status"><strong>{!report.conditions_complete ? '条件证据不完整，仅并列展示' : report.same_conditions ? available ? '同条件，结果完整，可查看成功率差值' : '同条件，结果未齐，仅并列展示' : '执行条件不同，仅并列展示'}</strong><br/>仅比较已保存的执行结果，不提供官方基准分数或胜负排名。</p>
    {!!report.reasons.length && <ul className="pc-reasons">{report.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul>}
    <p className="pc-muted">这是手动生成的固定快照。执行进度或关联运行记录变化后，点击“更新比较快照”；分页与下载始终使用同一份报告。页面快照临时保存，最晚保留至 {new Date(report.expires_at).toLocaleString('zh-CN')}，也可能提前清理，请及时下载完整报告留存。</p>
    <details><summary>报告身份、条件证据与差异</summary><p>完整报告版本：<code>{report.report_schema_version}</code><br/>快照版本：<code>{report.schema_version}</code><br/>快照 ID：<code>{report.id}</code><br/>生成时间：{new Date(report.created_at).toLocaleString('zh-CN')}<br/>完整报告大小：{count(report.bytes)} 字节<br/>报告 SHA256：<code>{report.sha256}</code></p>
      <p>条件证据：{report.conditions_complete ? '完整' : '不完整'} · 条件一致：{report.same_conditions ? '是' : '否'}</p>
      {!report.conditions_complete && <pre>{pretty(report.condition_issues)}</pre>}
      {!!report.differences.length && <div className="pc-table-scroll"><table><thead><tr><th>不同条件</th>{report.executions.map(item => <th key={item.id}>{item.model_name}<small>{item.id}</small></th>)}</tr></thead><tbody>{report.differences.map((difference, index) => <tr key={`${difference.field}-${index}`}><td><code>{difference.field}</code></td>{report.executions.map(item => <td key={item.id}><DifferenceValue value={difference.values[item.id]}/></td>)}</tr>)}</tbody></table></div>}
      {!report.differences.length && <p>没有记录到条件差异；是否可计算差值仍取决于条件证据与结果完整性。</p>}
    </details>
    <div className="pc-summary-grid">{report.executions.map(item => <article className="pc-summary" key={item.id}>
      <h5>{item.model_name}</h5><p>模型 <code>{item.model_id}</code><br/>计划 {item.plan_name}<br/><code>{item.plan_id}</code><br/>执行 <code>{item.id}</code></p>
      <p>{classifications[item.classification] || item.classification} · {scopes[item.comparison_scope] || item.comparison_scope}<br/><code>{item.protocol.id}</code></p>
      {item.source_kind === 'robocasa_native_stream' && <p>每任务每种子参考分母 50 · 所选种子流参考总量 {count(item.native_reference_denominator)}；自定义种子不改变原协议分母。</p>}
      <dl className="pc-stat-list">{denominatorLabels.map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{count(item.denominators[key])}</dd></div>)}</dl>
      <div className="pc-progress"><strong>有效结果覆盖率 {percent(item.progress.coverage)}</strong><span>{count(item.progress.completed_cases)} / {count(item.progress.denominator)} {item.source_kind === 'robotwin_native' ? '已计分' : '正常完成'}</span><strong>案例成功率 {item.results_complete && item.progress.success_rate !== null ? percent(item.progress.success_rate) : '结果未齐，暂不计算'}</strong></div>
      <dl className="pc-stat-list">{[
        ['任务成功', item.progress.successes], ['正常任务失败', item.task_failures], ...(item.source_kind === 'robotwin_native' ? [['计分动作异常', item.counted_execution_errors || 0]] : []),
        ['已结束案例', item.progress.finished_cases], ['未形成有效结果', Math.max(0, item.progress.denominator - item.progress.completed_cases)],
        ['执行异常', item.counts.failed || 0], ['已取消', item.counts.cancelled || 0], ['排队中', item.counts.queued || 0], ['执行中', item.counts.running || 0],
        ['阻塞', item.counts.BLOCKED || 0], ['尚未发起', item.counts.READY || 0],
      ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{count(Number(value))}</dd></div>)}</dl>
      <details><summary>冻结配置与来源身份</summary><pre>{pretty({source_kind: item.source_kind, reference_pipeline_conformance: item.reference_pipeline_conformance, protocol: item.protocol, conditions_sha256: item.conditions_sha256, model_identity: item.model_identity, runtime_identity: item.runtime_identity, implementation_sha256: item.implementation_sha256})}</pre></details>
      {item.group_summaries && <><details><summary>套件分组（{item.group_summaries.suites.length}）</summary><GroupTable groups={item.group_summaries.suites} native={item.source_kind === 'robotwin_native'}/></details><details><summary>任务分组（{item.group_summaries.tasks.length}）</summary><GroupTable groups={item.group_summaries.tasks} native={item.source_kind === 'robotwin_native'}/></details></>}
    </article>)}</div>
    {available && !!report.pairwise.length && <div className="pc-pairwise"><h5>同条件案例成功率差值</h5><p className="pc-muted">按选择顺序显示左侧减右侧，单位为百分点；不作排名。</p><ul>{report.pairwise.map(pair => <li key={`${pair.left_execution_id}-${pair.right_execution_id}`}>{executionName(pair.left_execution_id)} − {executionName(pair.right_execution_id)}：<strong>{pair.success_rate_difference > 0 ? '+' : ''}{(pair.success_rate_difference * 100).toLocaleString('zh-CN', {maximumFractionDigits: 2})} 个百分点</strong></li>)}</ul></div>}
    {!available && <p className="pc-muted">本报告不展示分差。所有未完成、阻塞、异常和取消案例继续保留在完整分母与逐案例表中。</p>}
    {report.executions.map(item => <CaseTable key={`${report.id}:${item.id}`} snapshotId={report.id} execution={item} expired={expired} onExpired={setExpired}/>)}
  </div>
}

export default function ProtocolComparisonPanel({planId = '', active = true, navigation, onNavigate}: {planId?: string; active?: boolean; navigation?: URLSearchParams; onNavigate?: (values: Record<string, string | undefined>) => void}) {
  const [source, setSource] = useState<'protocol_cases' | 'robotwin_native' | 'robocasa_native_stream'>('protocol_cases')
  const [scope, setScope] = useState<'current' | 'all'>(planId ? 'current' : 'all'), [offset, setOffset] = useState(0)
  const [page, setPage] = useState<Page<ExecutionChoice>>({items: [], total: 0}), [revision, setRevision] = useState(0)
  const [selected, setSelected] = useState<ExecutionChoice[]>([])
  const [listLoading, setListLoading] = useState(true), [listError, setListError] = useState('')
  const [snapshot, setSnapshot] = useState<ComparisonSnapshot | null>(null), [reportLoading, setReportLoading] = useState(false), [reportError, setReportError] = useState('')
  const locationKey = navigation?.toString()
  useEffect(() => {if (!active) return; const source = navigation?.get('source'); if (source === 'protocol_cases' || source === 'robotwin_native' || source === 'robocasa_native_stream') setSource(source)}, [active, locationKey])
  useEffect(() => {setScope(planId ? 'current' : 'all')}, [planId])
  const reportController = useRef<AbortController | null>(null)
  const invalidateReport = () => {
    reportController.current?.abort(); reportController.current = null
    setSnapshot(null); setReportError(''); setReportLoading(false)
  }
  useEffect(() => () => reportController.current?.abort(), [])
  useEffect(() => {invalidateReport(); setOffset(0)}, [planId])
  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    setListLoading(true); setListError(''); setPage({items: [], total: 0})
    const query = new URLSearchParams({offset: String(offset), limit: String(choicePageSize)})
    if (scope === 'current' && planId) query.set('plan_id', planId)
    void api<Page<ExecutionChoice>>(`${source === 'robocasa_native_stream' ? '/protocol-comparison-sources/robocasa-native' : source === 'robotwin_native' ? '/protocol-comparison-sources/robotwin-native' : '/protocol-executions'}?${query}`, {signal: controller.signal}).then(value => {
      if (!controller.signal.aborted) setPage(value)
    }).catch(error => {if (!controller.signal.aborted) setListError(failure(error))})
      .finally(() => {if (!controller.signal.aborted) setListLoading(false)})
    return () => controller.abort()
  }, [active, planId, scope, source, offset, revision])
  const toggle = (item: ExecutionChoice) => {
    invalidateReport()
    setSelected(previous => previous.some(value => value.id === item.id) ? previous.filter(value => value.id !== item.id) : previous.length < 4 ? [...previous, item] : previous)
  }
  const compare = async () => {
    if (selected.length < 2 || selected.length > 4 || reportLoading) return
    invalidateReport()
    const controller = new AbortController()
    reportController.current = controller; setReportLoading(true)
    try {
      const response = await fetch('/api/protocol-comparisons', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({execution_ids: selected.map(item => item.id)}), signal: controller.signal})
      const value = await readComparisonResponse<ComparisonSnapshot>(response)
      if (!controller.signal.aborted && reportController.current === controller) setSnapshot(value)
    } catch (error) {if (!controller.signal.aborted) setReportError(failure(error))}
    finally {if (reportController.current === controller) {setReportLoading(false); reportController.current = null}}
  }
  return <section className="protocol-comparison" aria-label="协议执行结果比较">
    <div className="pc-heading"><div><h3>协议执行结果比较</h3><p>选择 2–4 份冻结执行，检查条件与完整分母，再并列查看结果。</p></div><span className="badge status-queued">只读历史快照 · 非官方成绩</span></div>
    <p className="pc-muted">历史模型无需处于 READY 状态。这里仅查询已保存的执行和结果，不启动执行或探测运行环境。</p>
    <div className="pc-picker-controls"><label>执行来源<select aria-label="比较执行来源" value={source} onChange={event => {invalidateReport(); setSource(event.target.value as typeof source); onNavigate?.({source: event.target.value}); setOffset(0)}}><option value="protocol_cases">冻结协议案例（LIBERO）</option><option value="robotwin_native">RoboTwin 原生双臂槽位</option><option value="robocasa_native_stream">RoboCasa 原生厨房顺序流</option></select></label><label>比较记录范围<select aria-label="比较记录范围" value={scope} onChange={event => {invalidateReport(); setScope(event.target.value as 'current' | 'all'); setOffset(0)}}><option value="current" disabled={!planId}>当前计划</option><option value="all">全部计划</option></select></label><button className="button secondary" disabled={listLoading} onClick={() => setRevision(old => old + 1)}>刷新可选执行</button></div>
    {scope === 'all' && <p className="pc-warning">全部计划中的执行可能具有不同协议、案例范围、初态、种子或捕获条件。允许选择后并列展示，只有条件证据齐全且一致、结果完整时才计算差值。</p>}
    {listError && <p className="registry-error" role="alert">执行列表读取失败：{listError}</p>}
    {listLoading && <p role="status">正在读取可选执行…</p>}
    {!listLoading && !listError && !page.items.length && <p className="pc-empty">{scope === 'current' ? '当前计划尚无冻结执行。可切换到全部计划选择历史记录。' : '暂无可比较的冻结执行记录。'}</p>}
    <div className="pc-choices">{page.items.map(item => {
      const checked = selected.some(value => value.id === item.id)
      return <label className={`pc-choice${checked ? ' is-selected' : ''}`} key={item.id}><input type="checkbox" checked={checked} disabled={!checked && selected.length >= 4} aria-label={`比较选择 ${item.model_name} ${item.id}`} onChange={() => toggle(item)}/><span>
        <strong>{item.model_name}</strong><small>来源：{item.source_kind === 'robocasa_native_stream' ? 'RoboCasa 原生厨房顺序流' : item.source_kind === 'robotwin_native' ? 'RoboTwin 原生双臂槽位' : '冻结协议案例'}</small><small>模型 <code>{item.model_id}</code> · {statuses[item.status] || item.status}</small><small>计划 {item.plan_name} · <code>{item.plan_id}</code></small><small>执行 <code>{item.id}</code></small>
        <small>{classifications[item.classification] || item.classification} · {item.protocol.id} · 固定分母 {count(item.progress.denominator)} · 结果覆盖 {percent(item.progress.coverage)}</small>
        <small>图像捕获{item.capture ? '开启' : '关闭'} · 参考种子 {item.reference_seed == null ? '沿用计划' : item.reference_seed} · {new Date(item.created_at).toLocaleString('zh-CN')}</small>
      </span></label>
    })}</div>
    <div className="protocol-actions"><button className="text-button" disabled={!offset || listLoading} onClick={() => setOffset(old => Math.max(0, old - choicePageSize))}>上一页可选执行</button><span>{listLoading ? '读取中' : `${page.total ? offset + 1 : 0}–${Math.min(offset + choicePageSize, page.total)} / ${count(page.total)} 份执行`}</span><button className="text-button" disabled={offset + choicePageSize >= page.total || listLoading} onClick={() => setOffset(old => old + choicePageSize)}>下一页可选执行</button></div>
    <div className="pc-selected" aria-label="已选比较执行"><div className="pc-heading"><strong>已选择 {selected.length} / 4 份执行</strong>{!!selected.length && <button className="text-button" onClick={() => {invalidateReport(); setSelected([])}}>清空比较选择</button>}</div>
      {!!selected.length ? <ol>{selected.map(item => <li key={item.id}><span>{item.model_name} · {item.plan_name}<small><code>{item.id}</code>{scope === 'current' && item.plan_id !== planId && ' · 来自其他计划，仍保留在选择中'}</small></span><button className="text-button" aria-label={`移除比较 ${item.id}`} onClick={() => toggle(item)}>移除</button></li>)}</ol> : <p className="pc-muted">请从上方勾选至少两份执行。</p>}
      <p className="pc-muted">翻页和切换记录范围会保留选择。选择变更后需重新生成报告；切换上方保存的计划将重置比较视图。</p>
    </div>
    <div className="protocol-actions"><button className="button primary" disabled={selected.length < 2 || selected.length > 4 || reportLoading} onClick={() => void compare()}>{snapshot ? '更新比较快照' : '生成比较报告'}</button><span>{reportLoading ? '正在读取并核对执行结果…' : selected.length < 2 ? `还需选择 ${2 - selected.length} 份执行` : '不会自动轮询或重新计算报告'}</span></div>
    {reportError && <p className="registry-error" role="alert">比较报告生成失败：{reportError}。请检查选择后重试。</p>}
    {snapshot && <Report key={snapshot.id} report={snapshot}/>}
  </section>
}
