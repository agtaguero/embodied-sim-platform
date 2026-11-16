import { BenchmarkContext, type BenchmarkContextValue } from './BenchmarkContext'
import { useEffect, useRef, useState } from 'react'
import { api, readJsonResponse } from '../../shared/api'
import {
  attemptReasons,
  candidateHistories,
  comparisonLocation,
  comparisonSources,
  comparisonOutcomes,
  comparisonStatuses,
  comparisonTaskHref,
} from './protocol-comparison-state'
import './task-workspace.css'
import './protocol-comparison.css'

type Progress = {
  completed_cases: number
  finished_cases: number
  successes: number
  denominator: number
  coverage: number
  success_rate: number | null
}
type Denominators = {
  protocol_expected_cases: number
  reference_selected_cases: number
  requested_cases: number
  effective_case_denominator: number
  requested_base_tasks: number
  selected_configurations: number
}
type ExecutionChoice = {
  id: string
  plan_id: string
  plan_name: string
  model_id: string
  model_name: string
  status: string
  protocol: { id: string; sha256: string }
  classification: string
  capture: boolean
  reference_seed?: number | null
  source_kind?: string
  created_at: string
  denominators: Denominators
  progress: Progress
  counts: Record<string, number>
}
type Attempt = {
  ordinal: number
  run_id: string
  status: string
  error?: unknown
  run_deleted?: boolean
  [key: string]: unknown
}
type CaseResult = {
  execution_status?: string
  success?: boolean | number
  episodes?: { steps?: number; native_action_counter?: number; termination?: unknown }[]
  metric?: string
  videos?: Record<string, { url: string; sha256?: string; size_bytes?: number }>
  [key: string]: unknown
}
type GroupSummary = {
  id: string
  progress: Progress
  counts: Record<string, number>
  task_failures: number
  counted_execution_errors?: number
}
type ComparisonCase = {
  case_id: string
  task_id: string
  configuration_id: string
  scenario: Record<string, unknown>
  conditions: Record<string, unknown>
  status: string
  blockers: { code: string; detail: string }[]
  attempts: Attempt[]
  result: CaseResult | null
  run_id: string | null
  run_deleted: boolean
  run_record_available: boolean
  error?: unknown
  condition_issues: string[]
}
type ComparedExecution = {
  benchmark_context?: BenchmarkContextValue | null
  id: string
  plan_id: string
  plan_name: string
  model_id: string
  model_name: string
  protocol: { id: string; sha256: string }
  classification: string
  comparison_scope: string
  denominators: Denominators
  conditions_sha256: string
  model_identity: unknown
  runtime_identity: unknown
  implementation_sha256: string
  task_failures: number
  counted_execution_errors?: number
  native_reference_denominator?: number
  results_complete: boolean
  progress: Progress
  counts: Record<string, number>
  case_count: number
  conditions_complete: boolean
  condition_issues: string[]
  group_summaries: { suites: GroupSummary[]; tasks: GroupSummary[] }
  [key: string]: unknown
}
type ComparisonSnapshot = {
  schema_version: 'protocol-comparison-snapshot.v1'
  report_schema_version: 'protocol-execution-comparison.v2'
  id: string
  sha256: string
  execution_ids: string[]
  created_at: string
  expires_at: string
  download_url: string
  bytes: number
  same_conditions: boolean
  score_comparison_available: boolean
  conditions_complete: boolean
  condition_issues: Record<string, string[]>
  differences: { field: string; values: Record<string, unknown> }[]
  reasons: string[]
  executions: ComparedExecution[]
  pairwise: { left_execution_id: string; right_execution_id: string; success_rate_difference: number }[]
}
type Page<T> = { items: T[]; total: number }
type CasePage = Page<ComparisonCase> & { offset: number; limit: number }
type AxisPreview = { preview: unknown[]; total: number; sha256: string; truncated: boolean }
const choicePageSize = 10,
  casePageSize = 20
const statuses = comparisonStatuses
const classifications: Record<string, string> = {
  complete: '完整目录',
  official_subset: '协议子集',
  custom: '自定义条件',
}
const scopes: Record<string, string> = {
  native_frozen_invocations: '冻结原生调用（整段重试）',
  native_ordered_seed_streams: 'RoboCasa 原生顺序种子流',
  native_candidate_admitted_slots: 'RoboTwin 原生候选与计分槽位',
  reference_saved_protocol_cases: '保存的参考协议案例',
  custom_saved_protocol_cases: '保存的自定义协议案例',
}
const denominatorLabels: [keyof Denominators, string][] = [
  ['protocol_expected_cases', '协议完整分母'],
  ['reference_selected_cases', '所选配置参考分母'],
  ['requested_cases', '实际请求案例'],
  ['effective_case_denominator', '固定有效分母'],
  ['requested_base_tasks', '基础任务'],
  ['selected_configurations', '配置数量'],
]
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败，请重试')
const count = (value: number | undefined) => (value == null ? '—' : value.toLocaleString('zh-CN'))
const percent = (value: number) => `${(value * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}%`
const pretty = (value: unknown) =>
  JSON.stringify(
    value,
    (key, item: unknown) => {
      if (/base64/i.test(key) || (typeof item === 'string' && /^data:[^,]*;base64,/i.test(item)))
        return '[图像内容省略，仅查看证据索引]'
      return item
    },
    2,
  )
const show = (value: unknown) => (value == null ? '—' : typeof value === 'object' ? pretty(value) : String(value))
const outcome = (item: ComparisonCase) =>
  item.status === 'succeeded' && item.result?.execution_status === 'completed'
    ? item.result.success
      ? '任务成功'
      : item.result.native_outcome === 'rollout_error'
        ? '计分失败（原生动作异常）'
        : '任务失败（正常结束）'
    : statuses[item.status] || item.status

class SnapshotExpiredError extends Error {
  constructor() {
    super('比较快照已过期或被清理；不会自动替换报告。请主动生成新的比较快照。')
  }
}

async function readComparisonResponse<T>(response: Response): Promise<T> {
  if (response.status === 410) throw new SnapshotExpiredError()
  return readJsonResponse<T>(response)
}

function DifferenceValue({ value }: { value: unknown }) {
  if (value && typeof value === 'object' && 'preview' in value && Array.isArray(value.preview) && 'total' in value) {
    const axis = value as AxisPreview
    return (
      <>
        <p>
          {axis.truncated ? `仅预览前 ${axis.preview.length} / ${count(axis.total)} 项` : `共 ${count(axis.total)} 项`}
        </p>
        <pre>{pretty(axis.preview)}</pre>
        {axis.truncated && <small>完整条件可在下方逐案例查看，也可下载完整报告留存。</small>}
        <details>
          <summary>条件摘要 SHA256</summary>
          <code>{axis.sha256}</code>
        </details>
      </>
    )
  }
  return <pre>{show(value)}</pre>
}

function GroupTable({ groups, native = false }: { groups: GroupSummary[]; native?: boolean }) {
  return (
    <div className="pc-table-scroll">
      <table>
        <thead>
          <tr>
            <th>套件／任务</th>
            <th>固定分母与覆盖</th>
            <th>{native ? '原生计分结果' : '正常完成结果'}</th>
            <th>其他案例状态</th>
          </tr>
        </thead>
        <tbody>
          {groups.map((group) => (
            <tr key={group.id}>
              <td>{group.id}</td>
              <td>
                固定分母 {count(group.progress.denominator)}
                <small>
                  {native ? '已计分' : '正常完成'} {count(group.progress.completed_cases)} · 覆盖{' '}
                  {percent(group.progress.coverage)}
                </small>
              </td>
              <td>
                任务成功 {count(group.progress.successes)}
                <small>正常任务失败 {count(group.task_failures)}</small>
                {native && <small>计分动作异常 {count(group.counted_execution_errors || 0)}</small>}
                <small>
                  成功率{' '}
                  {group.progress.success_rate === null ? '结果未齐，暂不计算' : percent(group.progress.success_rate)}
                </small>
              </td>
              <td>
                异常 {count(group.counts.failed || 0)} · 取消 {count(group.counts.cancelled || 0)}
                <small>
                  排队 {count(group.counts.queued || 0)} · 执行中 {count(group.counts.running || 0)}
                </small>
                <small>
                  阻塞 {count(group.counts.BLOCKED || 0)} · 尚未发起 {count(group.counts.READY || 0)}
                </small>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function AttemptHistory({ attempts, native }: { attempts: Attempt[]; native: boolean }) {
  const groups = native ? candidateHistories(attempts) : [{ key: 'case', seed: null, attempts }]
  const retries = groups.reduce((total, group) => total + Math.max(0, group.attempts.length - 1), 0)
  return (
    <>
      <strong>
        {native ? `${groups.length} 个候选 · ` : ''}
        {attempts.length} 次尝试 · {retries} 次重试
      </strong>
      {!!attempts.length && (
        <details>
          <summary>{native ? '候选种子与尝试历史' : '全部尝试记录'}</summary>
          {groups.map((group) => (
            <div key={group.key}>
              {native && <strong>候选种子 {show(group.seed)}</strong>}
              <ol>
                {group.attempts.map((attempt, index) => (
                  <li key={attempt.ordinal}>
                    第 {show(attempt.attempt ?? index + 1)} 次 ·{' '}
                    {statuses[String(attempt.status)] || show(attempt.status)}
                    {attempt.outcome != null && (
                      <small>
                        结果：{comparisonOutcomes[String(attempt.outcome)] || show(attempt.outcome)}（
                        {show(attempt.outcome)}）
                      </small>
                    )}
                    {attemptReasons(attempt).map((reason) => (
                      <small className="pc-error" key={reason}>
                        原因：{reason}
                      </small>
                    ))}
                    <small>
                      运行：<code>{show(attempt.run_id)}</code>
                    </small>
                    {attempt.run_deleted === true && <small className="pc-error">此尝试运行已删除，媒体不可用</small>}
                    {attempt.error != null && <p className="pc-error">{show(attempt.error)}</p>}
                  </li>
                ))}
              </ol>
            </div>
          ))}
        </details>
      )}
    </>
  )
}

function CaseTable({
  snapshotId,
  execution,
  expired,
  onExpired,
}: {
  snapshotId: string
  execution: ComparedExecution
  expired: boolean
  onExpired: (value: boolean) => void
}) {
  const [offset, setOffset] = useState(0),
    [revision, setRevision] = useState(0)
  const [page, setPage] = useState<{ key: string; data: CasePage } | null>(null)
  const [loading, setLoading] = useState(true),
    [error, setError] = useState('')
  const requestController = useRef<AbortController | null>(null)
  const requestKey = `${snapshotId}:${execution.id}:${offset}:${revision}`
  useEffect(() => {
    if (expired) {
      setLoading(false)
      return
    }
    const controller = new AbortController()
    requestController.current = controller
    setLoading(true)
    setError('')
    const query = new URLSearchParams({ offset: String(offset), limit: String(casePageSize) })
    void fetch(
      `/api/protocol-comparisons/${encodeURIComponent(snapshotId)}/executions/${encodeURIComponent(execution.id)}/cases?${query}`,
      { signal: controller.signal },
    )
      .then((response) => readComparisonResponse<CasePage>(response))
      .then((value) => {
        if (value.offset !== offset || value.total !== execution.case_count || value.items.length > casePageSize)
          throw new Error('案例分页与快照不一致，请更新比较快照。')
        if (!controller.signal.aborted && requestController.current === controller)
          setPage({ key: requestKey, data: value })
      })
      .catch((reason) => {
        if (!controller.signal.aborted && requestController.current === controller) {
          setError(failure(reason))
          if (reason instanceof SnapshotExpiredError) onExpired(true)
        }
      })
      .finally(() => {
        if (!controller.signal.aborted && requestController.current === controller) setLoading(false)
      })
    return () => {
      controller.abort()
      if (requestController.current === controller) requestController.current = null
    }
  }, [snapshotId, execution.id, execution.case_count, offset, revision, requestKey, expired, onExpired])
  const changePage = (next: number) => {
    requestController.current?.abort()
    requestController.current = null
    setPage(null)
    setError('')
    setLoading(true)
    setOffset(next)
  }
  const items = page?.key === requestKey ? page.data.items : []
  return (
    <section className="pc-case-section" aria-label={`${execution.model_name} 比较案例`} aria-busy={loading}>
      <h5>{execution.model_name} · 全部冻结案例</h5>
      <p>
        <code>{execution.id}</code> · 保留 {count(execution.case_count)} 个案例，固定有效分母{' '}
        {count(execution.progress.denominator)}。每页读取 {casePageSize} 个案例。
      </p>
      {loading && <p role="status">正在读取第 {Math.floor(offset / casePageSize) + 1} 页比较案例…</p>}
      {error && (
        <p className="registry-error" role="alert">
          案例读取失败：{error}
          {!expired && (
            <button
              className="text-button"
              onClick={() => {
                setError('')
                setLoading(true)
                setRevision((old) => old + 1)
              }}
            >
              重试当前页
            </button>
          )}
        </p>
      )}
      {!!items.length && (
        <div className="pc-table-scroll">
          <table className="pc-case-table">
            <thead>
              <tr>
                <th>任务／配置／案例</th>
                <th>保存初态与执行条件</th>
                <th>执行状态与任务结果</th>
                <th>尝试与持久证据</th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.case_id}>
                  <td>
                    <strong>{item.task_id}</strong>
                    <small>{item.configuration_id}</small>
                    <code>{item.case_id}</code>
                  </td>
                  <td>
                    保存初态／槽位：
                    {show(item.scenario.init_state_index ?? item.scenario.slot_index ?? item.scenario.episode_index)}
                    <details>
                      <summary>完整案例条件</summary>
                      <pre>{pretty({ scenario: item.scenario, conditions: item.conditions })}</pre>
                    </details>
                    {!!item.condition_issues.length && (
                      <details>
                        <summary>条件证据缺项（{item.condition_issues.length}）</summary>
                        <ul>
                          {item.condition_issues.map((issue, index) => (
                            <li key={index}>{issue}</li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </td>
                  <td>
                    <strong>{outcome(item)}</strong>
                    <small>账本状态：{statuses[item.status] || item.status}</small>
                    {item.result?.metric && (
                      <small>
                        成功指标：
                        {item.result.metric === 'success_once' ? '回合内曾成功（success_once）' : item.result.metric}
                      </small>
                    )}
                    {item.result?.episodes?.[0] && (
                      <small>
                        控制步数：{show(item.result.episodes[0].steps ?? item.result.episodes[0].native_action_counter)}
                        <br />
                        终止：{show(item.result.episodes[0].termination)}
                      </small>
                    )}
                    {item.error != null && <p className="pc-error">{show(item.error)}</p>}
                    {!!item.blockers.length && (
                      <details>
                        <summary>阻塞原因（{item.blockers.length}）</summary>
                        <ul>
                          {item.blockers.map((blocker, index) => (
                            <li key={index}>{blocker.detail}</li>
                          ))}
                        </ul>
                      </details>
                    )}
                  </td>
                  <td>
                    {execution.comparison_scope === 'native_frozen_invocations' && (
                      <small>按整段原生调用重试；只统计最新尝试。</small>
                    )}
                    <AttemptHistory attempts={item.attempts} native={execution.source_kind === 'robotwin_native'} />
                    {item.run_deleted ? (
                      <small className="pc-error">关联运行已删除，媒体不可用；持久结果仍保留。</small>
                    ) : !item.run_record_available ? (
                      <small>没有关联运行记录；以持久账本为准。</small>
                    ) : (
                      <small>关联运行记录仍在；附件可用性未检查。</small>
                    )}
                    {!item.run_deleted &&
                      Object.entries(item.result?.videos || {}).map(([camera, video]) => (
                        <p key={camera}>
                          <a href={video.url} target="_blank" rel="noreferrer">
                            查看案例录像 · {camera}
                          </a>
                          <small>
                            {count(video.size_bytes)} 字节 · SHA256 <code>{video.sha256 || '未记录'}</code>
                          </small>
                        </p>
                      ))}
                    <details>
                      <summary>结果、来源与证据索引</summary>
                      {item.result ? <pre>{pretty(item.result)}</pre> : <p>尚无持久结果；此案例仍计入固定分母。</p>}
                      <p>
                        关联运行：<code>{item.run_id || '尚无运行'}</code>
                      </p>
                    </details>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!loading && !error && !expired && !items.length && <p className="pc-muted">此执行没有可展示的案例。</p>}
      <div className="protocol-actions">
        <button
          className="button secondary"
          disabled={!offset || expired}
          onClick={() => changePage(Math.max(0, offset - casePageSize))}
        >
          上一页比较案例
        </button>
        <span>
          {execution.case_count ? offset + 1 : 0}–{Math.min(offset + casePageSize, execution.case_count)} /{' '}
          {count(execution.case_count)}
        </span>
        <button
          className="button secondary"
          disabled={offset + casePageSize >= execution.case_count || expired}
          onClick={() => changePage(offset + casePageSize)}
        >
          下一页比较案例
        </button>
      </div>
    </section>
  )
}

function Report({
  report,
  area,
  evidenceId,
  onNavigate,
}: {
  report: ComparisonSnapshot
  area: 'summary' | 'cases'
  evidenceId: string
  onNavigate: (patch: Record<string, string | undefined>) => void
}) {
  const [expired, setExpired] = useState(Date.now() >= Date.parse(report.expires_at))
  const available =
    report.score_comparison_available &&
    report.same_conditions &&
    report.conditions_complete &&
    report.executions.every((item) => item.results_complete && item.progress.success_rate !== null)
  const executionName = (id: string) => {
    const value = report.executions.find((item) => item.id === id)
    return value ? `${value.model_name}（${id}）` : id
  }
  const evidence = report.executions.find((item) => item.id === evidenceId)
  return (
    <div className="pc-report tw-card" aria-label="协议执行比较报告">
      <div className="pc-heading">
        <div>
          <h3>2 · 比较汇总</h3>
          <p>冻结快照 · {new Date(report.created_at).toLocaleString('zh-CN')}</p>
        </div>
        {expired ? (
          <button className="button secondary" disabled>
            快照已失效，请更新后下载
          </button>
        ) : (
          <a
            className="button secondary"
            href={report.download_url}
            download={`protocol-comparison-${report.sha256.slice(0, 12)}.json`}
            onClick={(event) => {
              if (Date.now() >= Date.parse(report.expires_at)) {
                event.preventDefault()
                setExpired(true)
              }
            }}
          >
            下载当前比较 JSON
          </a>
        )}
      </div>
      {expired && (
        <p className="pc-warning" role="alert">
          比较快照已过期或被清理；不会自动替换报告。请主动更新快照。已下载的完整报告可继续留存。
        </p>
      )}
      <p className={available ? 'pc-notice' : 'pc-warning'} role="status">
        <strong>
          {!report.conditions_complete
            ? '条件证据不完整，仅并列展示'
            : report.same_conditions
              ? available
                ? '同条件，结果完整，可查看成功率差值'
                : '同条件，暂不满足分差条件，仅并列展示'
              : '执行条件不同，仅并列展示'}
        </strong>
        <br />
        仅比较已保存的执行结果，不提供官方基准分数或胜负排名。
      </p>
      {!!report.reasons.length && (
        <ul className="pc-reasons">
          {report.reasons.map((reason, index) => (
            <li key={index}>{reason}</li>
          ))}
        </ul>
      )}
      <div className="pc-summary-grid">
        {report.executions.map((item) => (
          <article className="pc-summary" key={item.id}>
            <div className="pc-heading">
              <h4>{item.model_name}</h4>
              <a className="text-button" href={comparisonTaskHref(item)}>
                返回具体任务
              </a>
            </div>
            <p className="pc-muted">{item.plan_name}</p>
            {item.primary_metric === 'success_once' && (
              <p>主指标：回合内曾成功（success_once）；结束时成功另见案例原生指标。</p>
            )}
            {['robotwin_native', 'robocasa_native_stream'].includes(String(item.source_kind)) && (
              <BenchmarkContext value={item.benchmark_context} />
            )}
            <dl className="tw-metrics pc-metrics">
              <div>
                <dt>任务成功 / 固定分母</dt>
                <dd>
                  {count(item.progress.successes)} / {count(item.progress.denominator)}
                </dd>
              </div>
              <div>
                <dt>完成覆盖</dt>
                <dd>{percent(item.progress.coverage)}</dd>
                <small>{count(item.progress.completed_cases)} 个有效结果</small>
              </div>
              <div>
                <dt>执行异常</dt>
                <dd>{count((item.counts.failed || 0) + (item.counted_execution_errors || 0))}</dd>
                <small>含计分动作异常 {count(item.counted_execution_errors || 0)}</small>
              </div>
              <div>
                <dt>案例成功率</dt>
                <dd>
                  {item.results_complete && item.progress.success_rate !== null
                    ? percent(item.progress.success_rate)
                    : '结果未齐'}
                </dd>
              </div>
            </dl>
            <p className="pc-muted">
              正常任务失败 {count(item.task_failures)} · 未形成有效结果{' '}
              {count(Math.max(0, item.progress.denominator - item.progress.completed_cases))} · 取消{' '}
              {count(item.counts.cancelled || 0)} · 阻塞 {count(item.counts.BLOCKED || 0)}
            </p>
            <button className="text-button" onClick={() => onNavigate({ area: 'cases', evidence: item.id })}>
              查看案例证据
            </button>
            <details>
              <summary>分母、状态与冻结身份详情</summary>
              <p>
                模型 <code>{item.model_id}</code>
                <br />
                计划 <code>{item.plan_id}</code>
                <br />
                执行 <code>{item.id}</code>
              </p>
              <p>
                {classifications[item.classification] || item.classification} ·{' '}
                {scopes[item.comparison_scope] || item.comparison_scope}
                <br />
                <code>{item.protocol.id}</code>
              </p>
              {item.source_kind === 'robocasa_native_stream' && (
                <p>
                  每任务每种子参考分母 50 · 所选种子流参考总量 {count(item.native_reference_denominator)}
                  ；自定义种子不改变原协议分母。
                </p>
              )}
              <dl className="pc-stat-list">
                {denominatorLabels.map(([key, label]) => (
                  <div key={key}>
                    <dt>{label}</dt>
                    <dd>{count(item.denominators[key])}</dd>
                  </div>
                ))}
              </dl>
              <p>
                已结束 {count(item.progress.finished_cases)} · 排队 {count(item.counts.queued || 0)} · 执行中{' '}
                {count(item.counts.running || 0)} · 尚未发起 {count(item.counts.READY || 0)}
              </p>
              <pre>
                {pretty({
                  source_kind: item.source_kind,
                  reference_pipeline_conformance: item.reference_pipeline_conformance,
                  protocol: item.protocol,
                  conditions_sha256: item.conditions_sha256,
                  model_identity: item.model_identity,
                  runtime_identity: item.runtime_identity,
                  implementation_sha256: item.implementation_sha256,
                })}
              </pre>
            </details>
            {item.group_summaries && (
              <>
                <details>
                  <summary>套件分组（{item.group_summaries.suites.length}）</summary>
                  <GroupTable groups={item.group_summaries.suites} native={item.source_kind === 'robotwin_native'} />
                </details>
                <details>
                  <summary>任务分组（{item.group_summaries.tasks.length}）</summary>
                  <GroupTable groups={item.group_summaries.tasks} native={item.source_kind === 'robotwin_native'} />
                </details>
              </>
            )}
          </article>
        ))}
      </div>
      {available && !!report.pairwise.length && (
        <div className="pc-pairwise">
          <h4>同条件案例成功率差值</h4>
          <p className="pc-muted">按选择顺序显示左侧减右侧，单位为百分点；不作排名。</p>
          <ul>
            {report.pairwise.map((pair) => (
              <li key={`${pair.left_execution_id}-${pair.right_execution_id}`}>
                {executionName(pair.left_execution_id)} − {executionName(pair.right_execution_id)}：
                <strong>
                  {pair.success_rate_difference > 0 ? '+' : ''}
                  {(pair.success_rate_difference * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 })} 个百分点
                </strong>
              </li>
            ))}
          </ul>
        </div>
      )}
      {!available && (
        <p className="pc-muted">本报告不展示分差。所有未完成、阻塞、异常和取消案例继续保留在完整分母与逐案例表中。</p>
      )}
      <details>
        <summary>报告身份、条件核对与差异</summary>
        <p>
          完整报告版本：<code>{report.report_schema_version}</code>
          <br />
          快照版本：<code>{report.schema_version}</code>
          <br />
          快照 ID：<code>{report.id}</code>
          <br />
          完整报告大小：{count(report.bytes)} 字节
          <br />
          报告 SHA256：<code>{report.sha256}</code>
        </p>
        <p>
          条件证据：{report.conditions_complete ? '完整' : '不完整'} · 条件一致：{report.same_conditions ? '是' : '否'}
        </p>
        {!report.conditions_complete && <pre>{pretty(report.condition_issues)}</pre>}
        {!!report.differences.length && (
          <div className="pc-table-scroll">
            <table>
              <thead>
                <tr>
                  <th>不同条件</th>
                  {report.executions.map((item) => (
                    <th key={item.id}>
                      {item.model_name}
                      <small>{item.id}</small>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {report.differences.map((difference, index) => (
                  <tr key={`${difference.field}-${index}`}>
                    <td>
                      <code>{difference.field}</code>
                    </td>
                    {report.executions.map((item) => (
                      <td key={item.id}>
                        <DifferenceValue value={difference.values[item.id]} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {!report.differences.length && <p>没有记录到条件差异；是否可计算差值仍取决于条件证据与结果完整性。</p>}
      </details>
      <p className="pc-muted">
        刷新或返回此链接会读取同一快照，不自动重算。快照最晚保留至 {new Date(report.expires_at).toLocaleString('zh-CN')}
        ，也可能提前清理，请下载完整报告留存。
      </p>
      <div className="pc-evidence">
        <div className="pc-heading">
          <h3>3 · 按需查看案例证据</h3>
          {area === 'cases' && (
            <button className="text-button" onClick={() => onNavigate({ area: undefined, evidence: undefined })}>
              收起案例证据
            </button>
          )}
        </div>
        {area !== 'cases' ? (
          <p className="pc-muted">在上方选一份执行的“查看案例证据”，再读取该快照的案例分页。</p>
        ) : !evidence ? (
          <p className="pc-warning" role="alert">
            未指定本报告中的执行，请从上方选择案例证据。不会替换成其他执行。
          </p>
        ) : (
          <CaseTable
            key={`${report.id}:${evidence.id}`}
            snapshotId={report.id}
            execution={evidence}
            expired={expired}
            onExpired={setExpired}
          />
        )}
      </div>
    </div>
  )
}

export default function ProtocolComparisonPanel({
  refreshToken = 0,
  planId = '',
  active = true,
  navigation,
  onNavigate,
}: {
  refreshToken?: number
  planId?: string
  active?: boolean
  navigation?: URLSearchParams
  onNavigate?: (values: Record<string, string | undefined>, replace?: boolean) => void
}) {
  const [localNavigation, setLocalNavigation] = useState(new URLSearchParams())
  const [pendingNavigation, setPendingNavigation] = useState<{
    base: string
    planId: string
    params: URLSearchParams
  } | null>(null)
  const navigationKey = navigation?.toString() || ''
  // Hash navigation notifies React on the next event. Keep controlled inputs
  // synchronous until that URL arrives; a different URL always wins.
  const params =
    active && pendingNavigation?.base === navigationKey && pendingNavigation.planId === planId
      ? pendingNavigation.params
      : navigation || localNavigation
  useEffect(() => {
    if (!pendingNavigation) return
    if (!active || pendingNavigation.base !== navigationKey || pendingNavigation.planId !== planId) {
      setPendingNavigation(null)
      return
    }
    // Rejected navigation or a missing URL callback must not leave a local
    // selection behind. Normal hash delivery clears this one-shot fallback.
    const timer = window.setTimeout(
      () => setPendingNavigation((value) => (value === pendingNavigation ? null : value)),
      250,
    )
    return () => window.clearTimeout(timer)
  }, [active, navigationKey, pendingNavigation, planId])
  const route = comparisonLocation(params, planId)
  const rawIds = params.get('executions') || '',
    rawReport = params.get('report') || ''
  const context = `${planId}:${route.source}`
  const previous = useRef({ context, rawIds, rawReport })
  const contextChanged = previous.current.context !== context
  const staleSelection =
    contextChanged && rawIds === previous.current.rawIds && rawReport === previous.current.rawReport
  const idsKey = staleSelection ? '' : route.executionIds.join(',')
  const reportId = staleSelection ? '' : route.reportId
  const requestKey = `${context}:${idsKey}:${reportId}`
  const current = useRef({ active, requestKey })
  current.current = { active, requestKey }
  const [page, setPage] = useState<{ key: string; data: Page<ExecutionChoice> } | null>(null)
  const [revision, setRevision] = useState(0)
  const [resolved, setResolved] = useState<{ key: string; items: ExecutionChoice[]; errors: Record<string, string> }>({
    key: '',
    items: [],
    errors: {},
  })
  const [selectionLoading, setSelectionLoading] = useState(false)
  const [listLoading, setListLoading] = useState(true),
    [listError, setListError] = useState('')
  const [snapshot, setSnapshot] = useState<{ key: string; data: ComparisonSnapshot } | null>(null),
    [reportLoading, setReportLoading] = useState(false),
    [reportError, setReportError] = useState('')
  const reportController = useRef<AbortController | null>(null)
  const [pickerExpanded, setPickerExpanded] = useState(false)
  const showPicker = !reportId || pickerExpanded || !!reportError || !!route.error
  useEffect(() => {
    setPickerExpanded(false)
  }, [reportId])
  const navigate = (patch: Record<string, string | undefined>, replace = false) => {
    if (!current.current.active) return
    const next = new URLSearchParams(params)
    Object.entries(patch).forEach(([key, value]) => (value ? next.set(key, value) : next.delete(key)))
    if (onNavigate) {
      setPendingNavigation({ base: navigationKey, planId, params: next })
      onNavigate(patch, replace)
    } else setLocalNavigation(next)
  }
  useEffect(() => {
    if (!active) return
    previous.current = { context, rawIds, rawReport }
    if (staleSelection)
      navigate(
        { executions: undefined, report: undefined, area: undefined, evidence: undefined, offset: undefined },
        true,
      )
  }, [active, context, rawIds, rawReport, staleSelection])
  const selectionKey = `${context}:${idsKey}`
  useEffect(() => {
    if (!active || route.error) return
    const controller = new AbortController()
    const ids = idsKey ? idsKey.split(',') : []
    setSelectionLoading(!!ids.length)
    setResolved({ key: selectionKey, items: [], errors: {} })
    void Promise.all(
      ids.map(async (id) => {
        try {
          const value = await api<ExecutionChoice>(
            `/protocol-comparison-sources/executions/${encodeURIComponent(id)}`,
            { signal: controller.signal },
          )
          if (value.id !== id || (value.source_kind || 'protocol_cases') !== route.source)
            throw new Error('执行身份或来源与链接不符。')
          return { id, value }
        } catch (error) {
          return { id, error: failure(error) }
        }
      }),
    ).then((results) => {
      if (controller.signal.aborted) return
      setResolved({
        key: selectionKey,
        items: results.flatMap((item) => (item.value ? [item.value] : [])),
        errors: Object.fromEntries(results.filter((item) => item.error).map((item) => [item.id, item.error!])),
      })
      setSelectionLoading(false)
    })
    return () => controller.abort()
  }, [active, selectionKey, route.error, revision, refreshToken])
  const listKey = `${context}:${route.scope}:${route.offset}:${revision}:${refreshToken}`
  useEffect(() => {
    if (route.historical) {
      setListLoading(false)
      setListError('')
      setPage(null)
      return
    }
    if (!active || !showPicker || route.error) return
    const controller = new AbortController()
    setListLoading(true)
    setListError('')
    setPage(null)
    const query = new URLSearchParams({ offset: String(route.offset), limit: String(choicePageSize) })
    if (route.scope === 'current' && planId) query.set('plan_id', planId)
    void api<Page<ExecutionChoice>>(`/protocol-comparison-sources/native/${route.source}?${query}`, {
      signal: controller.signal,
    })
      .then((value) => {
        if (!controller.signal.aborted) setPage({ key: listKey, data: value })
      })
      .catch((error) => {
        if (!controller.signal.aborted) setListError(failure(error))
      })
      .finally(() => {
        if (!controller.signal.aborted) setListLoading(false)
      })
    return () => controller.abort()
  }, [active, showPicker, listKey, route.error])
  useEffect(() => {
    reportController.current?.abort()
    reportController.current = null
    setReportLoading(false)
    setReportError('')
    if (!active || !reportId || route.error) {
      setSnapshot(null)
      return
    }
    const controller = new AbortController()
    reportController.current = controller
    setReportLoading(true)
    void fetch(`/api/protocol-comparisons/${encodeURIComponent(reportId)}`, { signal: controller.signal })
      .then((response) => readComparisonResponse<ComparisonSnapshot>(response))
      .then((value) => {
        if (value.id !== reportId || (idsKey && value.execution_ids.join(',') !== idsKey))
          throw new Error('快照与链接中的执行选择不一致；不会替换报告。')
        if (!controller.signal.aborted && current.current.active && current.current.requestKey === requestKey) {
          setSnapshot({ key: requestKey, data: value })
          if (!idsKey)
            navigate(
              {
                executions: value.execution_ids.join(','),
                ...(!params.has('source')
                  ? { source: String(value.executions[0]?.source_kind || 'protocol_cases') }
                  : {}),
              },
              true,
            )
        }
      })
      .catch((error) => {
        if (!controller.signal.aborted) {
          setSnapshot(null)
          setReportError(failure(error))
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setReportLoading(false)
      })
    return () => {
      controller.abort()
      if (reportController.current === controller) reportController.current = null
    }
  }, [active, requestKey, route.error, refreshToken])
  useEffect(() => () => reportController.current?.abort(), [])
  const selectedIds = idsKey ? idsKey.split(',') : []
  const selected = resolved.key === selectionKey ? resolved.items : []
  const selectionErrors = resolved.key === selectionKey ? resolved.errors : {}
  const listed = page?.key === listKey ? page.data : { items: [], total: 0 }
  const visibleSnapshot = snapshot?.key === requestKey && snapshot.data.id === reportId ? snapshot.data : null
  const toggleId = (id: string) => {
    reportController.current?.abort()
    const next = selectedIds.includes(id)
      ? selectedIds.filter((value) => value !== id)
      : selectedIds.length < 4
        ? [...selectedIds, id]
        : selectedIds
    navigate({ executions: next.join(',') || undefined, report: undefined, area: undefined, evidence: undefined })
  }
  const compare = async () => {
    if (
      !active ||
      route.historical ||
      route.error ||
      selected.length < 2 ||
      selected.length !== selectedIds.length ||
      reportLoading ||
      selectionLoading
    )
      return
    reportController.current?.abort()
    const controller = new AbortController()
    reportController.current = controller
    setReportLoading(true)
    setReportError('')
    try {
      const response = await fetch('/api/protocol-comparisons', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ execution_ids: selectedIds }),
        signal: controller.signal,
      })
      const value = await readComparisonResponse<ComparisonSnapshot>(response)
      if (!controller.signal.aborted && current.current.active && current.current.requestKey === requestKey) {
        setSnapshot({ key: requestKey, data: value })
        navigate({ report: value.id, executions: selectedIds.join(','), area: undefined, evidence: undefined })
      }
    } catch (error) {
      if (!controller.signal.aborted && current.current.requestKey === requestKey) setReportError(failure(error))
    } finally {
      if (reportController.current === controller) {
        setReportLoading(false)
        reportController.current = null
      }
    }
  }
  if (!active) return null
  return (
    <section className="protocol-comparison task-workspace" aria-label="协议执行结果比较">
      <div className="tw-toolbar">
        <div>
          <h2>结果对比</h2>
          <p>选择执行记录 → 比较汇总 → 按需查看案例证据</p>
        </div>
        <span className="badge status-queued">历史快照 · 非官方成绩</span>
      </div>
      <div className="tw-card">
        <div className="pc-heading">
          <h3>1 · 选择执行记录</h3>
          {reportId && (
            <button className="text-button" onClick={() => setPickerExpanded((value) => !value)}>
              {showPicker ? '收起选择' : '调整选择'}
            </button>
          )}
        </div>
        {!showPicker && (
          <div className="pc-heading">
            <p className="pc-muted">
              报告固定包含 {selectedIds.length || visibleSnapshot?.execution_ids.length || '指定'}{' '}
              份执行。调整选择后需主动生成新报告；当前快照保持不变。
            </p>
            <button
              className="button secondary"
              disabled={
                route.historical ||
                selected.length < 2 ||
                selected.length !== selectedIds.length ||
                reportLoading ||
                selectionLoading
              }
              onClick={() => void compare()}
            >
              更新比较快照
            </button>
          </div>
        )}
        {!showPicker && reportLoading && <p role="status">正在恢复指定比较快照…</p>}
        <div aria-label="比较记录选择区" hidden={!showPicker}>
          <p className="pc-muted">选择 2–4 份冻结执行。历史模型无需处于 READY 状态，不启动执行或探测运行环境。</p>
          <div className="pc-picker-controls">
            <label>
              执行来源
              <select
                aria-label="比较执行来源"
                value={route.source}
                onChange={(event) =>
                  navigate({
                    source: event.target.value,
                    executions: undefined,
                    report: undefined,
                    offset: undefined,
                    area: undefined,
                    evidence: undefined,
                  })
                }
              >
                {route.historical && <option value={route.source}>已退役来源（仅历史报告）</option>}
                {Object.entries(comparisonSources).map(([value, item]) => (
                  <option key={value} value={value}>
                    {item.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              记录范围
              <select
                aria-label="比较记录范围"
                value={route.scope}
                onChange={(event) => navigate({ scope: event.target.value, offset: undefined })}
              >
                <option value="current" disabled={!planId}>
                  当前方案
                </option>
                <option value="all">全部方案</option>
              </select>
            </label>
            <button className="button secondary" disabled={listLoading} onClick={() => setRevision((old) => old + 1)}>
              刷新可选执行
            </button>
          </div>
          <p className="pc-muted">同条件差值只描述当前冻结执行；不代表官方成绩、模型路径等价或完整原生验收通过。</p>
          {route.historical && (
            <p className="pc-warning">此来源已退役，仅可读取已有历史报告。请选择新版原生来源创建对比。</p>
          )}
          {route.scope === 'all' && (
            <p className="pc-muted">
              跨方案记录可能采用不同协议、案例范围、初态、种子或捕获条件。只有条件证据齐全且一致、结果完整时才计算差值。
            </p>
          )}
          {route.error && (
            <p className="tw-error" role="alert">
              {route.error}不会自动替换执行或报告。
            </p>
          )}
          {listError && (
            <p className="tw-error" role="alert">
              执行列表读取失败：{listError}
            </p>
          )}
          {listLoading && !route.error && <p role="status">正在读取可选执行…</p>}
          {!route.historical && !listLoading && !listError && !route.error && !listed.items.length && (
            <p className="pc-empty">
              {route.scope === 'current'
                ? '当前方案尚无冻结执行。可切换到全部方案选择历史记录。'
                : '暂无可比较的冻结执行记录。'}
            </p>
          )}
          {!!listed.items.length && (
            <div className="tw-table-scroll">
              <table className="tw-record-table">
                <thead>
                  <tr>
                    <th>选择 / 模型</th>
                    <th>方案与结果</th>
                    <th>记录</th>
                  </tr>
                </thead>
                <tbody>
                  {listed.items.map((item) => {
                    const checked = selectedIds.includes(item.id)
                    return (
                      <tr key={item.id}>
                        <td>
                          <label className="tw-check">
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={!checked && selectedIds.length >= 4}
                              aria-label={`比较选择 ${item.model_name} ${item.id}`}
                              onChange={() => toggleId(item.id)}
                            />
                            <strong>{item.model_name}</strong>
                          </label>
                          <small>{statuses[item.status] || item.status}</small>
                        </td>
                        <td>
                          {item.plan_name}
                          <small>
                            成功 {count(item.progress.successes)} / 固定分母 {count(item.progress.denominator)} · 覆盖{' '}
                            {percent(item.progress.coverage)}
                          </small>
                        </td>
                        <td>
                          <a className="text-button" href={comparisonTaskHref(item)}>
                            查看任务
                          </a>
                          <small>{new Date(item.created_at).toLocaleString('zh-CN')}</small>
                          <details>
                            <summary>记录身份与条件</summary>
                            <p>
                              模型 <code>{item.model_id}</code>
                              <br />
                              方案 <code>{item.plan_id}</code>
                              <br />
                              执行 <code>{item.id}</code>
                            </p>
                            <p>
                              {classifications[item.classification] || item.classification} · {item.protocol.id}
                              <br />
                              图像捕获{item.capture ? '开启' : '关闭'} · 参考种子{' '}
                              {item.reference_seed == null ? '沿用方案' : item.reference_seed}
                            </p>
                          </details>
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          <div className="tw-pagination">
            <button
              className="text-button"
              disabled={!route.offset || listLoading}
              onClick={() => navigate({ offset: String(Math.max(0, route.offset - choicePageSize)) })}
            >
              上一页可选执行
            </button>
            <span>
              {listLoading
                ? '读取中'
                : `${listed.total ? route.offset + 1 : 0}–${Math.min(route.offset + choicePageSize, listed.total)} / ${count(listed.total)} 份执行`}
            </span>
            <button
              className="text-button"
              disabled={route.offset + choicePageSize >= listed.total || listLoading}
              onClick={() => navigate({ offset: String(route.offset + choicePageSize) })}
            >
              下一页可选执行
            </button>
          </div>
          <div className="pc-selected" aria-label="已选比较执行">
            <div className="pc-heading">
              <strong>已选择 {selectedIds.length} / 4 份执行</strong>
              {!!selectedIds.length && (
                <button
                  className="text-button"
                  onClick={() =>
                    navigate({ executions: undefined, report: undefined, area: undefined, evidence: undefined })
                  }
                >
                  清空比较选择
                </button>
              )}
            </div>
            {!!selectedIds.length ? (
              <ol>
                {selectedIds.map((id) => {
                  const item = selected.find((value) => value.id === id)
                  return (
                    <li key={id}>
                      <span>
                        {item
                          ? `${item.model_name} · ${item.plan_name}`
                          : selectionLoading
                            ? '正在恢复指定执行…'
                            : '指定执行无法恢复'}
                        <small>
                          <code>{id}</code>
                        </small>
                        {selectionErrors[id] && (
                          <small className="pc-error" role="alert">
                            {selectionErrors[id]} 不会替换为其他记录，请移除或刷新后重试。
                          </small>
                        )}
                        {item && (
                          <a className="text-button" href={comparisonTaskHref(item)}>
                            返回具体任务
                          </a>
                        )}
                      </span>
                      <button className="text-button" aria-label={`移除比较 ${id}`} onClick={() => toggleId(id)}>
                        移除
                      </button>
                    </li>
                  )
                })}
              </ol>
            ) : (
              <p className="pc-muted">请勾选至少两份执行。</p>
            )}
            <p className="pc-muted">
              翻页和切换记录范围保留选择；切换方案或来源清空选择与报告。选择与快照保存在链接中，可刷新或后退恢复。
            </p>
          </div>
          <div className="tw-actions">
            <button
              className="button primary"
              disabled={
                route.historical ||
                !!route.error ||
                selected.length < 2 ||
                selected.length !== selectedIds.length ||
                reportLoading ||
                selectionLoading
              }
              onClick={() => void compare()}
            >
              {reportId ? '更新比较快照' : '生成比较报告'}
            </button>
            <span>
              {reportLoading
                ? '正在读取并核对执行结果…'
                : selectedIds.length < 2
                  ? `还需选择 ${2 - selectedIds.length} 份执行`
                  : '仅在主动生成时创建新快照'}
            </span>
          </div>
          {reportError && (
            <p className="tw-error" role="alert">
              比较报告读取或生成失败：{reportError}。当前链接保留，不自动生成替代报告。
            </p>
          )}
        </div>
      </div>
      {visibleSnapshot && (
        <Report
          key={visibleSnapshot.id}
          report={visibleSnapshot}
          area={route.area}
          evidenceId={route.evidenceId}
          onNavigate={navigate}
        />
      )}
    </section>
  )
}
