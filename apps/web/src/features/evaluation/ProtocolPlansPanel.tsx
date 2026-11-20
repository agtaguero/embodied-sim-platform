import { useEffect, useRef, useState } from 'react'
import { ArrowLeft, ArrowRight, Copy, Plus, RefreshCw } from 'lucide-react'
import { api } from '../../shared/api'
import DeleteEvaluationDialog, { DeletedEvaluationNotice, type EvaluationDeleteTarget } from './DeleteEvaluationDialog'
import { navigateWorkspace, registerWorkspaceGuard, workspaceHref } from '../../shared/workspace-navigation'
import { comparisonSourceForView } from './protocol-comparison-state'
import ProtocolPlanEditor from './ProtocolPlanEditor'
import { protocolInfo, planAvailability } from './protocol-plan-status'
import { coverageLabel, displayValue, parameterFields, recordEndpoint } from './protocol-plan-types'
import type { Page, PlanCase, PlanSource, ProtocolSummary, RecordKind, SavedPlan } from './protocol-plan-types'
import './protocol-plans.css'

const size = 12
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败，请重试')
const count = (value: number) => value.toLocaleString('zh-CN')
const time = (value: string) =>
  Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—'
const pageOffset = (value: string | null) =>
  value && /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Math.floor(Number(value) / size) * size : 0

function usePlanResource<T>(path: string, enabled: boolean, revision: number | string = 0) {
  const [state, setState] = useState<{ path: string; data: T | null; loading: boolean; error: string }>({
    path,
    data: null,
    loading: true,
    error: '',
  })
  useEffect(() => {
    if (!enabled || !path) return
    const controller = new AbortController()
    setState((old) => ({ path, data: old.path === path ? old.data : null, loading: true, error: '' }))
    void api<T>(path, { signal: controller.signal })
      .then((data) => {
        if (!controller.signal.aborted) setState({ path, data, loading: false, error: '' })
      })
      .catch((error) => {
        if (!controller.signal.aborted)
          setState((old) => ({
            path,
            data: old.path === path ? old.data : null,
            loading: false,
            error: failure(error),
          }))
      })
    return () => controller.abort()
  }, [path, enabled, revision])
  return state.path === path ? state : { path, data: null, loading: true, error: '' }
}

function draftKey(params: URLSearchParams) {
  const fromSet = params.get('fromSet')
  const source = params.get('fromPlan') || fromSet
  return JSON.stringify([fromSet ? 'task_set' : 'plan', source, source ? null : params.get('protocol')])
}

export default function ProtocolPlansPanel({
  active = true,
  navigation,
  refreshToken = 0,
}: {
  active?: boolean
  navigation?: URLSearchParams
  refreshToken?: number
  onNavigate?: (values: Record<string, string | undefined>) => void
}) {
  const params = navigation || new URLSearchParams(),
    locationKey = params.toString()
  const [deleteTarget, setDeleteTarget] = useState<EvaluationDeleteTarget | null>(null)
  useEffect(() => setDeleteTarget(null), [active, locationKey])
  const page = params.get('page') === 'new' ? 'new' : params.get('plan') || params.get('set') ? 'detail' : 'list'
  const kind: RecordKind = params.get('set') || params.get('kind') === 'task_set' ? 'task_set' : 'plan'
  const id = params.get('plan') || params.get('set') || ''
  const filter = ['active', 'archived', 'all'].includes(params.get('filter') || '') ? params.get('filter')! : 'active'
  const offset = pageOffset(params.get('offset'))
  const fromPlan = params.get('fromPlan') || '',
    fromSet = params.get('fromSet') || ''
  const sourceId = fromPlan || fromSet,
    sourceKind: RecordKind = fromSet ? 'task_set' : 'plan'
  const preferredProtocol = sourceId ? undefined : params.get('protocol') || undefined
  const editorKey = draftKey(params)
  const [revision, setRevision] = useState(0),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [notice, setNotice] = useState('')
  const [dirty, setDirty] = useState(false)
  const dirtyRef = useRef(dirty)
  dirtyRef.current = dirty
  const action = useRef<AbortController | null>(null)
  const resourceRevision = `${refreshToken}:${revision}`
  const retry = () => setRevision((old) => old + 1)
  const list = usePlanResource<Page<SavedPlan>>(
    `${recordEndpoint(kind)}?offset=${offset}&limit=${size}${filter === 'all' ? '' : `&archived=${filter === 'archived'}`}`,
    active && page === 'list',
    resourceRevision,
  )
  const detail = usePlanResource<SavedPlan>(
    id ? `${recordEndpoint(kind)}/${encodeURIComponent(id)}` : '',
    active && page === 'detail',
    resourceRevision,
  )
  const catalog = usePlanResource<{ items: ProtocolSummary[] }>(
    '/evaluation-protocols',
    active && page === 'new',
    resourceRevision,
  )
  const source = usePlanResource<SavedPlan>(
    sourceId ? `${recordEndpoint(sourceKind)}/${encodeURIComponent(sourceId)}` : '',
    active && page === 'new',
    resourceRevision,
  )
  const go = (values: Record<string, string | undefined> = {}) => navigateWorkspace('evaluation', 'protocols', values)
  const back = () => go({ kind })
  const askDelete = (record: SavedPlan) =>
    setDeleteTarget({
      id: record.id,
      name: record.name,
      kind: kind === 'plan' ? '方案' : '任务集',
      path: `${recordEndpoint(kind)}/${encodeURIComponent(record.id)}`,
      location: locationKey,
    })
  const deleted = () => {
    setDeleteTarget(null)
    setNotice('已删除记录；已有运行记录和录像保留。')
    setRevision((value) => value + 1)
    if (page === 'detail') go({ kind, filter })
    else if (offset && list.data?.items.length === 1) go({ kind, filter, offset: String(Math.max(0, offset - size)) })
  }

  useEffect(() => {
    if (page !== 'new') setDirty(false)
    setError('')
  }, [page, editorKey, id])
  useEffect(
    () => () => {
      action.current?.abort()
      action.current = null
      setBusy(false)
    },
    [active, id, page],
  )
  useEffect(
    () =>
      registerWorkspaceGuard((hash) => {
        if (page !== 'new' || !dirtyRef.current || !hash.startsWith('#/evaluation/protocols')) return true
        const next = new URLSearchParams(hash.split('?')[1] || '')
        if (next.get('page') === 'new' && draftKey(next) === editorKey) return true
        return window.confirm('新方案草稿尚未保存。离开此编辑器会放弃草稿，是否继续？')
      }),
    [active, page, editorKey],
  )
  useEffect(() => {
    if (!dirty) return
    const unload = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', unload)
    return () => window.removeEventListener('beforeunload', unload)
  }, [dirty])

  const archive = async (record: SavedPlan) => {
    if (action.current || record.deleted) return
    const controller = new AbortController()
    action.current = controller
    setBusy(true)
    setError('')
    try {
      await api(`${recordEndpoint(kind)}/${encodeURIComponent(record.id)}/archive`, {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({ archived: !record.archived }),
      })
      if (controller.signal.aborted) return
      setNotice(record.archived ? '已解除归档；执行仍需核对当前资格。' : '已归档，固定内容和历史记录继续保留。')
      setRevision((old) => old + 1)
    } catch (error) {
      if (!controller.signal.aborted) setError(failure(error))
    } finally {
      if (action.current === controller) {
        action.current = null
        setBusy(false)
      }
    }
  }
  const onSaved = (record: SavedPlan, savedKind: RecordKind) => {
    dirtyRef.current = false
    setDirty(false)
    setRevision((old) => old + 1)
    setNotice(
      savedKind === 'plan' ? '已保存新的固定方案；可选择模型并检查执行资格。' : '任务集已保存，可用于创建新方案。',
    )
    go(savedKind === 'plan' ? { plan: record.id } : { set: record.id })
  }
  return (
    <section className="protocol-workspace" aria-label="评测方案工作区">
      <div className="pp-toolbar">
        <div>
          {page === 'list' ? (
            <>
              <h2>方案与任务集</h2>
              <p>方案固定一次评测的协议、范围和参数；任务集用于复用这些选择。</p>
            </>
          ) : (
            <button className="text-button" onClick={back}>
              <ArrowLeft size={16} />
              返回{kind === 'task_set' ? '任务集' : '方案列表'}
            </button>
          )}
        </div>
        {page !== 'new' && (
          <button className="button primary" onClick={() => go({ page: 'new' })}>
            <Plus size={16} />
            新建评测方案
          </button>
        )}
      </div>
      {notice && page !== 'new' && (
        <p className="pp-notice" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="pp-error" role="alert">
          {error}
        </p>
      )}
      {page === 'list' && (
        <>
          <div className="pp-list-controls">
            <nav aria-label="方案目录类型">
              {(
                [
                  ['plan', '评测方案'],
                  ['task_set', '可复用任务集'],
                ] as const
              ).map(([value, label]) => (
                <button key={value} aria-pressed={kind === value} onClick={() => go({ kind: value })}>
                  {label}
                </button>
              ))}
            </nav>
            <label>
              记录状态
              <select
                aria-label="方案记录状态"
                value={filter}
                onChange={(event) => go({ kind, filter: event.target.value })}
              >
                <option value="active">未归档</option>
                <option value="archived">已归档</option>
                <option value="all">全部</option>
              </select>
            </label>
            <button
              className="button secondary"
              aria-label="刷新方案列表"
              onClick={() => setRevision((old) => old + 1)}
            >
              <RefreshCw size={15} />
            </button>
          </div>
          {list.error ? (
            <p className="pp-error" role="alert">
              方案目录读取失败：{list.error}
            </p>
          ) : list.loading ? (
            <p className="pp-loading" role="status">
              正在读取目录…
            </p>
          ) : !list.data?.items.length ? (
            <div className="pp-empty">
              <h3>
                {offset
                  ? '此页没有记录'
                  : filter === 'archived'
                    ? '暂无已归档记录'
                    : kind === 'plan'
                      ? '尚无评测方案'
                      : '尚无可复用任务集'}
              </h3>
              <p>
                {kind === 'plan'
                  ? '选择协议和评测范围，确认后保存为固定方案。'
                  : '新建时将选择保存为任务集，之后可复用到新的评测方案。'}
              </p>
              {offset > 0 && (
                <button className="button secondary" onClick={() => go({ kind, filter })}>
                  返回第一页
                </button>
              )}
            </div>
          ) : (
            <div className="pp-table-scroll">
              <table className="pp-record-table">
                <thead>
                  <tr>
                    <th>名称 / 协议</th>
                    <th>覆盖范围</th>
                    <th>状态</th>
                    <th>保存时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {list.data.items.map((record) => {
                    const info = protocolInfo(record.plan.protocol.id),
                      availability = planAvailability(record)
                    return (
                      <tr key={record.id}>
                        <td>
                          <button
                            className="text-button pp-record-name"
                            onClick={() => go(kind === 'plan' ? { plan: record.id } : { set: record.id })}
                          >
                            {record.name}
                          </button>
                          <small>{info.title}</small>
                        </td>
                        <td>
                          {coverageLabel(record.plan)}
                          <small>
                            {count(record.plan.requested_base_tasks)} 任务 · {count(record.plan.requested_cases)} 案例
                          </small>
                        </td>
                        <td>
                          <span className={`pp-status ${availability.canExecute ? 'current' : 'restricted'}`}>
                            {kind === 'task_set' && availability.canExecute ? '固定任务集' : availability.label}
                          </span>
                        </td>
                        <td>{time(record.created_at)}</td>
                        <td>
                          <button
                            className="text-button"
                            onClick={() => go(kind === 'plan' ? { plan: record.id } : { set: record.id })}
                          >
                            查看详情
                            <ArrowRight size={14} />
                          </button>
                          {!record.deleted && (
                            <button
                              className="text-button delete-run-button"
                              aria-label={`删除${kind === 'plan' ? '方案' : '任务集'} ${record.name}`}
                              disabled={busy}
                              onClick={() => askDelete(record)}
                            >
                              删除
                            </button>
                          )}
                        </td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
          <div className="pp-pagination">
            <button
              className="button secondary"
              disabled={!offset || list.loading}
              onClick={() => go({ kind, filter, offset: String(Math.max(0, offset - size)) })}
            >
              上一页
            </button>
            <span>
              共 {list.data?.total ?? 0} 条 · 第 {Math.floor(offset / size) + 1} 页
            </span>
            <button
              className="button secondary"
              disabled={list.loading || offset + size >= (list.data?.total || 0)}
              onClick={() => go({ kind, filter, offset: String(offset + size) })}
            >
              下一页
            </button>
          </div>
        </>
      )}
      {page === 'detail' &&
        (detail.error ? (
          <p className="pp-error" role="alert">
            指定记录读取失败：{detail.error}
            <button className="text-button" onClick={retry}>
              重新读取固定方案
            </button>
          </p>
        ) : !detail.data ? (
          <p className="pp-loading" role="status">
            正在读取固定快照…
          </p>
        ) : (
          <ProtocolPlanDetails
            key={`${kind}:${id}`}
            record={detail.data}
            kind={kind}
            active={active}
            busy={busy || detail.loading}
            refreshToken={resourceRevision}
            onArchive={() => void archive(detail.data!)}
            onDelete={() => askDelete(detail.data!)}
            onCopy={() => go({ page: 'new', [kind === 'plan' ? 'fromPlan' : 'fromSet']: id })}
          />
        ))}
      {active && deleteTarget?.location === locationKey && (
        <DeleteEvaluationDialog
          key={deleteTarget.path}
          target={deleteTarget}
          onClose={() => setDeleteTarget(null)}
          onDeleted={deleted}
        />
      )}
      {page === 'new' && (
        <>
          {(catalog.error || (sourceId && source.error)) && (
            <p className="pp-error" role="alert">
              {catalog.error || source.error}
              <button className="text-button" onClick={retry}>
                重新读取协议与来源
              </button>
              <button
                className="text-button"
                onClick={() => {
                  retry()
                  go({ page: 'new' })
                }}
              >
                从新方案重新开始
              </button>
            </p>
          )}
          {source.data?.deleted ? (
            <p className="pp-warning" role="status">
              来源记录已删除，不能再复制创建。请返回列表选择其他方案。
            </p>
          ) : !catalog.data || (sourceId && !source.data) ? (
            <p className="pp-loading" role="status">
              正在读取协议与来源…
            </p>
          ) : (
            <ProtocolPlanEditor
              key={editorKey}
              catalog={catalog.data.items}
              preferredProtocol={preferredProtocol}
              source={sourceId ? source.data! : undefined}
              sourceKind={sourceKind}
              active={active}
              onSaved={onSaved}
              onCancel={back}
              onDirtyChange={setDirty}
            />
          )}
        </>
      )}
    </section>
  )
}

function ProtocolPlanDetails({
  record,
  kind,
  active,
  busy,
  refreshToken = 0,
  onArchive,
  onCopy,
  onDelete,
}: {
  record: SavedPlan
  kind: RecordKind
  active: boolean
  busy: boolean
  refreshToken?: number | string
  onArchive: () => void
  onCopy: () => void
  onDelete: () => void
}) {
  const [tab, setTab] = useState<'overview' | 'cases' | 'evidence'>('overview'),
    [offset, setOffset] = useState(0)
  const [caseRevision, setCaseRevision] = useState(0)
  const cases = usePlanResource<Page<PlanCase>>(
    `${recordEndpoint(kind)}/${encodeURIComponent(record.id)}/cases?offset=${offset}&limit=25`,
    active && tab === 'cases',
    `${refreshToken}:${caseRevision}`,
  )
  const info = protocolInfo(record.plan.protocol.id),
    availability = planAvailability(record)
  const source: PlanSource | undefined =
    record.source ||
    (record.source_plan_id
      ? { kind: 'plan', id: record.source_plan_id }
      : record.source_task_set_id
        ? { kind: 'task_set', id: record.source_task_set_id }
        : undefined)
  return (
    <article className="pp-detail" aria-label="固定方案详情">
      <div className="pp-detail-heading">
        <div>
          <span className="pp-kicker">{kind === 'plan' ? '已保存方案 · 只读快照' : '可复用任务集 · 只读快照'}</span>
          <h2>{record.name}</h2>
          <p>
            {info.title} · {time(record.created_at)}
          </p>
        </div>
        <span className={`pp-status ${availability.canExecute ? 'current' : 'restricted'}`}>
          {kind === 'task_set' && availability.canExecute ? '固定任务集' : availability.label}
        </span>
      </div>
      {source && (
        <p className="pp-note" aria-label="固定记录来源">
          来源{source.kind === 'task_set' ? '任务集' : '方案'}：
          <a
            href={workspaceHref('evaluation', 'protocols', {
              [source.kind === 'task_set' ? 'set' : 'plan']: source.id,
            })}
          >
            {source.name || source.id}
          </a>
          。本记录独立保存，来源保持不变。
        </p>
      )}
      {record.deleted && <DeletedEvaluationNotice deletedAt={record.deleted_at} />}
      <div className="pp-actions">
        {!record.deleted && (
          <button className="button danger-outline" disabled={busy} onClick={onDelete}>
            删除{kind === 'plan' ? '方案' : '任务集'}
          </button>
        )}
        {kind === 'plan' && availability.canExecute && availability.view && (
          <a className="button primary" href={workspaceHref('evaluation', availability.view, { plan: record.id })}>
            选择模型并检查执行资格
            <ArrowRight size={15} />
          </a>
        )}
        {!record.deleted && (
          <button
            className={`button ${kind === 'task_set' ? 'primary' : 'secondary'}`}
            disabled={busy || !info.canCreatePlan}
            onClick={onCopy}
          >
            <Copy size={15} />
            {kind === 'plan' ? '复制并调整' : '用此任务集新建方案'}
          </button>
        )}
        {kind === 'plan' && info.view && comparisonSourceForView(info.view) && (
          <a
            className="button secondary"
            href={workspaceHref('evaluation', 'comparisons', {
              plan: record.id,
              source: comparisonSourceForView(info.view),
            })}
          >
            查看结果对比
          </a>
        )}
      </div>
      <p
        className={availability.canExecute ? 'pp-note' : 'pp-warning'}
        role={availability.canExecute ? undefined : 'status'}
      >
        {kind === 'task_set' && availability.canExecute
          ? '任务集用于复用范围和参数。创建新方案后，再绑定模型检查执行资格。'
          : availability.reason}
      </p>
      <nav className="pp-detail-tabs" aria-label="方案详情区域">
        {(
          [
            ['overview', '范围与参数'],
            ['cases', '案例清单'],
            ['evidence', '身份与管理'],
          ] as const
        ).map(([value, label]) => (
          <button key={value} aria-pressed={tab === value} onClick={() => setTab(value)}>
            {label}
          </button>
        ))}
      </nav>
      {tab === 'overview' && (
        <>
          <div className="pp-metrics">
            {[
              ['基础任务', record.plan.requested_base_tasks],
              ['配置', record.plan.selected_configurations],
              ['计划案例', record.plan.requested_cases],
              ['协议完整案例', record.plan.protocol_expected_cases],
            ].map(([label, value]) => (
              <div key={label}>
                <span>{label}</span>
                <strong>{count(Number(value))}</strong>
              </div>
            ))}
          </div>
          <dl className="pp-facts">
            <div>
              <dt>协议性质</dt>
              <dd>{info.label}</dd>
            </div>
            <div>
              <dt>覆盖范围</dt>
              <dd>{coverageLabel(record.plan)}</dd>
            </div>
            <div>
              <dt>参数设置</dt>
              <dd>
                {record.plan.deviations.length ? `已调整 · ${record.plan.deviations.length} 处差异` : '沿用协议参数'}
              </dd>
            </div>
            <div>
              <dt>适用模型</dt>
              <dd>{info.modelScope}</dd>
            </div>
          </dl>
          <p className="pp-note">{info.reason}</p>
          {!!record.plan.incomplete_aggregation_groups.length && (
            <p className="pp-warning">
              {record.plan.incomplete_aggregation_groups.length} 个任务未选全配对配置，不能计算完整参考指标。
            </p>
          )}
          <details className="pp-config-summary">
            <summary>查看已固定参数（按配置）</summary>
            <div className="pp-table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>配置</th>
                    {parameterFields
                      .filter(([key]) => key !== 'initial_state_indices')
                      .map(([key, label]) => (
                        <th key={key}>{key === 'eval_seeds' && info.view === 'simpler' ? '策略 RNG' : label}</th>
                      ))}
                  </tr>
                </thead>
                <tbody>
                  {record.plan.configurations?.map((item) => (
                    <tr key={item.id}>
                      <td>{item.task_id}</td>
                      {parameterFields
                        .filter(([key]) => key !== 'initial_state_indices')
                        .map(([key]) => (
                          <td key={key}>{displayValue(item[key])}</td>
                        ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
          {!!record.plan.deviations.length && (
            <details>
              <summary>参数差异与参考值</summary>
              <div className="pp-table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>配置</th>
                      <th>参数</th>
                      <th>参考值</th>
                      <th>当前值</th>
                    </tr>
                  </thead>
                  <tbody>
                    {record.plan.deviations.map((row, index) => (
                      <tr key={index}>
                        <td>{row.configuration_id}</td>
                        <td>
                          {row.field === 'eval_seeds' && info.view === 'simpler'
                            ? '策略 RNG'
                            : parameterFields.find(([key]) => key === row.field)?.[1] || row.field}
                        </td>
                        <td>{displayValue(row.reference)}</td>
                        <td>{displayValue(row.requested)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </details>
          )}
        </>
      )}
      {tab === 'cases' && (
        <>
          <p className="pp-note">这是保存时固定的案例清单。每个案例的执行资格与结果需在执行页面查看。</p>
          {cases.error ? (
            <p className="pp-error" role="alert">
              {cases.error}
              <button className="text-button" onClick={() => setCaseRevision((value) => value + 1)}>
                重新读取案例清单
              </button>
            </p>
          ) : cases.loading ? (
            <p role="status">正在读取案例…</p>
          ) : (
            <div className="pp-table-scroll">
              <table>
                <thead>
                  <tr>
                    <th>任务 / 配置</th>
                    <th>回合</th>
                    <th>种子与初态</th>
                    <th>执行资格</th>
                  </tr>
                </thead>
                <tbody>
                  {cases.data?.items.map((item) => (
                    <tr key={item.case_id}>
                      <td>
                        {item.task_id}
                        <small>{item.configuration_id}</small>
                      </td>
                      <td>{item.episode_index + 1}</td>
                      <td>
                        {item.scenario.kind === 'valid_seed_slots'
                          ? '有效种子由原生筛选确定'
                          : item.scenario.native_episode_id != null
                            ? `原生 episode ID ${item.scenario.native_episode_id}`
                            : item.scenario.init_state_index != null
                              ? `保存初态 ${item.scenario.init_state_index}`
                              : '按协议场景规则生成'}
                        <small>
                          {item.scenario.kind === 'native_episode_ids' ? '策略 RNG（非环境 seed）' : '种子'}：
                          {item.eval_seed ?? '执行时绑定'}
                        </small>
                      </td>
                      <td>在执行页核对</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <div className="pp-pagination">
            <button
              className="button secondary"
              disabled={!offset || cases.loading}
              onClick={() => setOffset((old) => Math.max(0, old - 25))}
            >
              上一页案例
            </button>
            <span>
              {cases.data?.total ? offset + 1 : 0}–{Math.min(offset + 25, cases.data?.total || 0)} /{' '}
              {cases.data?.total || 0}
            </span>
            <button
              className="button secondary"
              disabled={cases.loading || offset + 25 >= (cases.data?.total || 0)}
              onClick={() => setOffset((old) => old + 25)}
            >
              下一页案例
            </button>
          </div>
        </>
      )}
      {tab === 'evidence' && (
        <>
          <dl className="pp-facts pp-identities">
            <div>
              <dt>记录 ID</dt>
              <dd>
                <code>{record.id}</code>
              </dd>
            </div>
            <div>
              <dt>协议版本</dt>
              <dd>
                <code>{record.plan.protocol.id}</code>
              </dd>
            </div>
            <div>
              <dt>协议摘要</dt>
              <dd>
                <code>{record.plan.protocol.sha256}</code>
              </dd>
            </div>
            <div>
              <dt>案例集合摘要</dt>
              <dd>
                <code>{record.plan.case_set_sha256}</code>
              </dd>
            </div>
            {source?.plan_sha256 && (
              <div>
                <dt>来源方案摘要</dt>
                <dd>
                  <code>{source.plan_sha256}</code>
                </dd>
              </div>
            )}
            <div>
              <dt>协议目录身份</dt>
              <dd>{identityLabel(record.binding?.catalog_status)}</dd>
            </div>
            <div>
              <dt>规划器身份</dt>
              <dd>{identityLabel(record.binding?.planner_status)}</dd>
            </div>
          </dl>
          <p className="pp-note">固定快照不会被编辑或自动升级。复制并调整会按当前规划器产生新方案；原记录继续保留。</p>
          <div className="pp-actions">
            <a
              className="button secondary"
              href={`/api${recordEndpoint(kind)}/${encodeURIComponent(record.id)}/export`}
              download
            >
              下载固定案例报告
            </a>
            {!record.deleted && (
              <button className="button secondary" disabled={busy} onClick={onArchive}>
                {record.archived ? '解除归档' : '归档记录'}
              </button>
            )}
          </div>
          <details>
            <summary>保存时的协议声明与约束</summary>
            <p>下列是规划声明，不是当前运行故障。</p>
            <ul>
              {record.plan.blockers.map((item, index) => (
                <li key={index}>{item.detail}</li>
              ))}
            </ul>
          </details>
        </>
      )}
    </article>
  )
}
function identityLabel(value: string | undefined) {
  return value === 'current'
    ? '与当前一致'
    : value === 'changed'
      ? '已变化'
      : value === 'unavailable'
        ? '当前不可用'
        : '尚未核对'
}
