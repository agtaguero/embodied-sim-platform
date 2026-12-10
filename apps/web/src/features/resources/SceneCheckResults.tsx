import { CheckCircle2, CircleAlert, Crosshair, ListPlus } from 'lucide-react'
import type { Inspection } from './AssetPreview'
import type { Reference, Resource } from './ResourceCenter'
import { sameReference } from '../generation/generation-navigation'

export type SceneIssue = {
  message: string
  node_ids: string[]
  constraint?: { kind: string; measured_m: number; required_m: number }
}
type ContactPair = { node_ids: string[]; distance_m: number }
type Contacts = { count: number; min_distance: number | null; pairs?: ContactPair[] }
export type SceneReport = Inspection & {
  resource?: Reference
  report_id?: string
  node_ids?: string[]
  settings?: { seed?: number; seed_text?: string }
  static_check?: { components?: { node_id: string; status: string; error?: string }[] }
  engine_load: Inspection['engine_load'] & { issues?: SceneIssue[] }
  physics: Inspection['physics'] & {
    issues?: SceneIssue[]
    contacts_initial?: Contacts | null
    contacts_final?: Contacts | null
  }
}

export function requestIssue(error: unknown): SceneIssue {
  const detail = error && typeof error === 'object' && 'detail' in error ? error.detail : null
  const ids = detail && typeof detail === 'object' && 'node_ids' in detail ? detail.node_ids : null
  return {
    message: error instanceof Error ? error.message : String(error),
    node_ids: Array.isArray(ids) ? ids.filter((id): id is string => typeof id === 'string') : [],
  }
}

function stageIssues(issues?: SceneIssue[], fallback?: string): SceneIssue[] {
  return issues?.length ? issues : fallback ? [{ message: fallback, node_ids: [] }] : []
}

function reportIssues(report?: SceneReport) {
  if (!report) return []
  const issues: SceneIssue[] = (report.static_check?.components || [])
    .filter((item) => item.status !== 'passed')
    .map((item) => ({ message: item.error || '对象输入检查未通过', node_ids: [item.node_id] }))
  issues.push(
    ...stageIssues(report.engine_load.issues, report.engine_load.diagnosis),
    ...stageIssues(report.physics.issues, report.physics.diagnosis),
  )
  if (!issues.length && report.error)
    issues.push({
      message: typeof report.error === 'string' ? report.error : JSON.stringify(report.error),
      node_ids: report.node_ids || [],
    })
  return issues
}

function checkState(report: SceneReport | undefined, rejection: SceneIssue | undefined, loading: boolean) {
  if (rejection) return 'rejected'
  if (!report) return loading ? 'loading' : 'empty'
  if (report.archived) return 'archived'
  if (report.status === 'queued' || report.status === 'running') return 'running'
  if (report.status === 'cancelled') return 'cancelled'
  if (report.status === 'completed' && report.engine_load.status === 'passed' && report.physics.status === 'passed')
    return 'passed'
  return 'failed'
}

const titles = {
  rejected: '检查未能启动',
  loading: '正在读取检查记录',
  empty: '尚未检查',
  archived: '检查记录已归档',
  running: '物理检查进行中',
  cancelled: '检查已取消',
  passed: '物理检查通过',
  failed: '物理检查未通过',
}

function issueText(issue: SceneIssue) {
  const rule = issue.constraint
  if (!rule) return issue.message
  const label = rule.kind === 'minimum_distance' ? '节点原点间距' : '节点原点高度差'
  return `${label}为 ${Number(rule.measured_m.toPrecision(5))} m，要求至少 ${rule.required_m} m。`
}

export function SceneCheckResults({
  resource,
  report,
  rejection,
  loading,
  pending,
  dirty,
  busy,
  canLocate,
  onLocate,
  onTask,
}: {
  resource: Resource
  report?: SceneReport
  rejection?: SceneIssue
  loading: boolean
  pending: boolean
  dirty: boolean
  busy: boolean
  canLocate: (id: string) => boolean
  onLocate: (id: string) => void
  onTask?: () => void
}) {
  const fixed = report?.resource && sameReference(report.resource, resource) ? report : undefined
  const issues = rejection ? [rejection] : reportIssues(fixed)
  const state = checkState(fixed, rejection, loading)
  const passed = state === 'passed'
  const failed = state === 'failed' || state === 'rejected'
  const links = (ids: string[]) =>
    ids.map((id) =>
      canLocate(id) ? (
        <button
          key={id}
          type="button"
          className="scene-locate"
          aria-label={`定位对象 ${id}`}
          onClick={() => onLocate(id)}
        >
          <Crosshair size={13} />
          {id}
        </button>
      ) : (
        <span key={id} className="registry-section-note">
          {id}（已移除或替换）
        </span>
      ),
    )
  const observations = [
    { label: '初始', pairs: fixed?.physics.contacts_initial?.pairs || [] },
    { label: '结束', pairs: fixed?.physics.contacts_final?.pairs || [] },
  ]
  return (
    <section className="scene-check-results" aria-label="场景物理检查结果">
      <header>
        <div>
          <small>物理检查 · 场景 v{resource.revision}</small>
          <h3 aria-live="polite" data-outcome={passed ? 'passed' : failed ? 'failed' : undefined}>
            {passed ? <CheckCircle2 size={17} /> : failed ? <CircleAlert size={17} /> : null}
            {titles[state]}
          </h3>
        </div>
        <button
          type="button"
          className="button primary"
          disabled={!passed || pending || busy || dirty || !onTask}
          onClick={onTask}
        >
          <ListPlus size={15} />
          用此版本创建任务
        </button>
      </header>
      {dirty && <p>草稿有修改。保存并检查新版本后可创建任务。</p>}
      {!dirty && passed && fixed && (
        <p>
          MuJoCo 已完成 {fixed.physics.completed_steps ?? 0} 步。任务将引用场景 v{resource.revision}。
        </p>
      )}
      {issues.length > 0 && (
        <ul className="scene-issues">
          {issues.map((issue, i) => (
            <li key={i}>
              <span>{issueText(issue)}</span>
              {issue.node_ids.length > 0 && <div>{links(issue.node_ids)}</div>}
            </li>
          ))}
        </ul>
      )}
      {!rejection && observations.some((o) => o.pairs.length) && (
        <details className="scene-contacts">
          <summary>查看接触对象</summary>
          {observations.map(({ label, pairs }) =>
            pairs.map((pair) => (
              <div key={label + '/' + pair.node_ids.join('/')}>
                <span>
                  {label} · 穿透 {Number((-pair.distance_m * 1000).toPrecision(3))} mm
                </span>
                {links(pair.node_ids)}
              </div>
            )),
          )}
        </details>
      )}
    </section>
  )
}
