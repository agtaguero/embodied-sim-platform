import { createContext, useContext, useEffect, useMemo, useSyncExternalStore, type ReactNode } from 'react'
import { workspaceHref } from '../../shared/workspace-navigation'
import { WarmupSession, now, type Reservation, type Selection } from './warmup-session'
import './EvaluationWarmup.css'

const Context = createContext<WarmupSession | null>(null)
const labels: Record<string, string> = {
  checking: '正在核验方案与模型',
  check_queued: '原生预检已入队',
  check_running: '正在执行原生预检',
  freezing: '正在冻结方案',
  queued: '排队等待资源',
  starting: 'K3s 正在分配资源',
  running: '正在准备原生环境',
  evaluating: '正在准备首帧',
  loading_policy: '正在加载模型',
  loading_checkpoint: '正在加载权重',
  compiling_policy: '正在编译策略',
  preparing_scene: '正在准备场景和首帧',
  waiting_for_lease: '正在确认执行器租约',
  ready: '评测已就绪',
  submitted: '已提交，等待原生首动作',
  first_action: '仿真器已完成首个策略动作',
  cancelled: '已取消预热',
  cancelling: '正在回收 GPU',
  expired: '已到期，GPU 已进入回收',
  failed: '准备或执行失败',
  recovery_required: '等待资源回收',
  succeeded: '评测已完成',
}
const names = { libero: 'LIBERO', robotwin: 'RoboTwin', robocasa: 'RoboCasa' }
const seconds = (ms: number) => (ms / 1000).toFixed(2) + ' 秒'
const empty: Reservation[] = []
const unsubscribed = () => () => {}
const noRows = () => empty

export function WarmupProvider({ project, children }: { project: string; children: ReactNode }) {
  const session = useMemo(() => new WarmupSession(project), [project])
  useEffect(() => session.attach(), [session])
  return <Context.Provider value={session}>{children}</Context.Provider>
}

export function useEvaluationWarmups() {
  const session = useContext(Context)
  const rows = useSyncExternalStore(session?.subscribe ?? unsubscribed, session?.snapshot ?? noRows)
  return { session, rows }
}

export function EvaluationWarmup({ benchmark, body, label, selectedAt, idle }: Selection) {
  const session = useContext(Context)
  useEffect(() => {
    session?.begin({ benchmark, body, label, selectedAt, idle })
  }, [session, benchmark, body, label, selectedAt, idle])
  return null
}

export function WarmupNotice() {
  const { session, rows } = useEvaluationWarmups()
  const readyBenchmark = rows.find(
    (row) =>
      row.stage === 'ready' &&
      !row.clicked &&
      !row.cancelling &&
      row.receipt?.expires_at &&
      now() + (row.offset || 0) < Date.parse(row.receipt.expires_at),
  )?.benchmark
  useEffect(() => {
    if (!readyBenchmark) return
    const previous = document.title
    document.title = '评测已就绪 · ' + names[readyBenchmark] + ' | ' + previous
    return () => {
      document.title = previous
    }
  }, [readyBenchmark])
  if (!session || !rows.length) return null
  return (
    <aside className="evaluation-warmups" aria-label="评测准备">
      {rows.map((row) => {
        const deadline = row.receipt?.expires_at && Date.parse(row.receipt.expires_at) - (row.offset || 0)
        const left = deadline ? Math.max(0, Math.ceil((deadline - now()) / 1000)) : 0
        const stage = row.cancelling ? 'cancelling' : row.clicked && row.stage === 'ready' ? 'submitted' : row.stage
        const canSubmit = stage === 'ready' && left > 0
        const first = row.receipt?.first_action
        const applied = first ? first.applied_ns / 1e6 - (row.offset || 0) : undefined
        const title = names[row.benchmark] + ' · ' + row.label
        return (
          <section
            key={row.key}
            className={'evaluation-preparation' + (canSubmit ? ' is-ready' : '')}
            aria-label={title}
          >
            <div className="evaluation-preparation-state">
              <strong>{title}</strong>
              <span role={canSubmit ? 'alert' : 'status'}>
                {stage === 'ready' && !left
                  ? '就绪保留时间已结束'
                  : labels[stage] || (stage.startsWith('check_') ? '正在执行原生预检' : stage)}
              </span>
              {canSubmit ? (
                <span>{left} 秒后释放 GPU</span>
              ) : (
                row.phase !== 'done' &&
                !row.clicked &&
                !row.cancelling && (
                  <small>
                    已等待 {Math.max(0, Math.floor((now() - row.selectedAt) / 1000))} 秒 ·
                    可继续浏览其他任务，就绪时会提醒
                  </small>
                )
              )}
            </div>
            <div className="native-eval-actions">
              {row.streams && row.streams.length > 1 && !row.clicked && row.phase !== 'done' && (
                <label>
                  预热配置{' '}
                  <select
                    value={row.stream}
                    disabled={row.cancelling}
                    onChange={(e) => session.changeStream(row.key, e.target.value)}
                  >
                    {row.streams.map((s) => (
                      <option key={s.stream_id} value={s.stream_id}>
                        {s.configuration_id}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {canSubmit && (
                <button className="button primary" onClick={() => session.submit(row.key)}>
                  提交已就绪评测
                </button>
              )}
              {row.execution && (
                <a
                  className="button secondary"
                  href={workspaceHref('evaluation', row.benchmark, {
                    execution: row.execution,
                    stream: row.stream,
                    attempt: row.run,
                  })}
                >
                  查看任务与录像
                </a>
              )}
              {row.phase !== 'done' && !row.clicked && !row.submitted && (
                <button className="text-button" disabled={row.cancelling} onClick={() => session.cancel(row.key)}>
                  取消预热
                </button>
              )}
              {['cancelled', 'expired', 'failed'].includes(stage) && (
                <button
                  className="button secondary"
                  onClick={() =>
                    session.begin(
                      { benchmark: row.benchmark, body: row.body, label: row.label, idle: row.idle, selectedAt: now() },
                      true,
                    )
                  }
                >
                  重新预热
                </button>
              )}
              {row.phase === 'done' && (
                <button className="text-button" onClick={() => session.dismiss(row.key)}>
                  收起
                </button>
              )}
            </div>
            {applied !== undefined && first && (
              <small className="evaluation-preparation-times">
                选定方案到首动作 {seconds(applied - row.selectedAt)}
                {!!row.clicked && (
                  <>
                    {' '}
                    · 点击提交到首动作 {seconds(applied - row.clicked)}
                    {!!row.observedAt && <> · 浏览器收到首动作回执 {seconds(row.observedAt - row.clicked)}</>}
                  </>
                )}
                {row.rtt !== undefined && <> · 对时误差上限 {seconds(row.rtt / 2 + 1)}</>} · {first.width} 维原生动作
              </small>
            )}
            {row.error && <small role="alert">{row.error}</small>}
          </section>
        )
      })}
    </aside>
  )
}
