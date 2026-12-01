import { useEffect, useRef, useState } from 'react'
import { api } from '../../shared/api'

type Check = { id: string; status: string; error?: string }
type Stream = { stream_id: string; configuration_id: string; can_execute: boolean; run_id: string | null }
type Execution = { id: string; streams: Stream[] }
type Receipt = {
  stage: string
  expires_at?: string
  server_now?: string
  first_action?: { applied_ns: number; width: number; action_sha256: string }
}
const labels: Record<string, string> = {
  queued: '排队等待资源',
  starting: 'K3s 正在分配资源',
  running: '正在准备原生环境',
  evaluating: '正在准备首帧',
  loading_policy: '正在加载模型',
  loading_checkpoint: '正在加载权重',
  compiling_policy: '正在编译策略',
  preparing_scene: '正在准备场景和首帧',
  ready: '已就绪，等待提交',
  submitted: '已提交，等待原生首动作',
  first_action: '仿真器已完成首个策略动作',
  cancelled: '已取消',
  cancelling: '正在回收 GPU',
  expired: '预热已超时',
  failed: '准备或执行失败',
  recovery_required: '等待资源回收',
}
const terminal = new Set(['first_action', 'cancelled', 'expired', 'failed', 'recovery_required', 'succeeded'])
const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))
const timestamp = () => performance.timeOrigin + performance.now()
const errorMessage = (error: unknown) => (error instanceof Error ? error.message : String(error))
const post = <T,>(path: string, body: unknown = {}, headers?: Record<string, string>, keepalive = false) =>
  api<T>(path, { method: 'POST', body: JSON.stringify(body), headers, keepalive })
const seconds = (ms: number) => (ms / 1000).toFixed(2) + ' 秒'

function PreparedStream({
  path,
  selectedAt,
  idle,
  onOpen,
}: {
  path: string
  selectedAt: number
  idle: number
  onOpen: () => void
}) {
  const [state, setState] = useState<Receipt>({ stage: 'queued' })
  const [error, setError] = useState('')
  const [observedAt, setObservedAt] = useState(0)
  const clock = useRef({ roundTrip: Infinity, offset: 0 })
  const session = useRef<{ run: string; clicked: number; submitted: boolean; closing: boolean } | null>(null)
  const [round, setRound] = useState(0)
  const release = useRef<() => Promise<void>>(async () => {})
  useEffect(() => {
    let visible = true,
      prepared = false,
      releasing: Promise<void> | undefined
    const current = { run: '', clicked: 0, submitted: false, closing: false }
    session.current = current
    setState({ stage: 'queued' })
    setError('')
    setObservedAt(0)
    clock.current = { roundTrip: Infinity, offset: 0 }
    const cancel = async () => {
      if (current.submitted || current.clicked) return
      current.closing = true
      if (!prepared) return
      if (!releasing)
        releasing = post<Execution>(path + '/cancel', {}, undefined, true)
          .then(() => {
            if (visible) setState({ stage: 'cancelled' })
          })
          .catch((e) => {
            releasing = undefined
            if (visible) setError(errorMessage(e))
          })
      await releasing
    }
    release.current = cancel
    const leave = () => {
      void cancel()
    }
    window.addEventListener('pagehide', leave)
    async function monitor() {
      try {
        const record = await post<Execution>(path + '/execute?warmup=prepare')
        const stream = record.streams.find((s) => path.endsWith('/' + encodeURIComponent(s.stream_id)))
        prepared = true
        if (!visible || current.closing) {
          await cancel()
          return
        }
        if (!stream?.run_id) throw new Error('未找到此配置的预热尝试')
        current.run = stream.run_id
        while (visible && !current.closing) {
          const start = timestamp()
          const row = await api<Receipt>(path + '/attempts/' + current.run + '?warmup=true', { cache: 'no-store' })
          const end = timestamp()
          if (!visible || current.closing) break
          if (row.server_now && end - start < clock.current.roundTrip) {
            clock.current = { roundTrip: end - start, offset: Date.parse(row.server_now) - (start + end) / 2 }
          }
          setState(row)
          if (row.first_action) setObservedAt(end)
          if (terminal.has(row.stage)) break
          await wait(current.clicked ? 200 : 800)
        }
      } catch (e) {
        if (visible) setError(errorMessage(e))
      }
    }
    // Avoid dispatching a write during React's discarded development mount.
    void Promise.resolve().then(() => {
      if (visible) return monitor()
    })
    return () => {
      visible = false
      window.removeEventListener('pagehide', leave)
      void cancel()
    }
  }, [path, round])
  async function submit() {
    const current = session.current
    if (!current || !current.run || current.clicked || current.closing) return
    if (deadline && timestamp() >= deadline) {
      setState({ stage: 'expired' })
      return
    }
    current.clicked = timestamp()
    setState({ stage: 'submitted' })
    setError('')
    try {
      const query = new URLSearchParams({ warmup: 'submit', run_id: current.run })
      if (Number.isFinite(clock.current.roundTrip)) {
        query.set('click_ms', String(current.clicked + clock.current.offset))
        query.set('selection_to_click_ms', String(current.clicked - selectedAt))
        query.set('clock_error_ms', String(clock.current.roundTrip / 2 + 1))
      }
      const receipt = await post<Receipt>(path + '/execute?' + query)
      current.submitted = true
      if (session.current === current) setState(receipt)
    } catch (e) {
      if (session.current !== current) return
      // A lost HTTP response can follow a committed click. Read the same fenced attempt.
      try {
        const status = await api<Receipt>(path + '/attempts/' + current.run + '?warmup=true', { cache: 'no-store' })
        current.submitted = ['submitted', 'first_action'].includes(status.stage)
        if (!current.submitted) current.clicked = 0
        setState(status)
      } catch {
        /* Retain the original click until the attempt can be observed. */
      }
      setError(errorMessage(e))
    }
  }
  const first = state.first_action
  const click = session.current?.clicked || 0
  const deadline = state.expires_at && new Date(state.expires_at).getTime() - clock.current.offset
  const expired = !!deadline && state.stage === 'ready' && timestamp() >= deadline
  return (
    <section className="native-eval-progress" aria-label="评测预热进度">
      <p role="status">
        {(expired ? labels.expired : labels[state.stage]) || state.stage}
        {state.stage === 'ready' && !expired && deadline
          ? ' · ' + Math.max(0, Math.ceil((deadline - Date.now()) / 1000)) + ' 秒后释放 GPU'
          : ''}
      </p>
      {!terminal.has(state.stage) && state.stage !== 'submitted' && <p>提交前最多保留就绪资源 {idle} 秒。</p>}
      <div className="native-eval-actions">
        <button
          className="button primary"
          disabled={state.stage !== 'ready' || expired || !!click}
          onClick={() => void submit()}
        >
          提交已就绪评测
        </button>
        {!terminal.has(state.stage) && !click && (
          <button
            className="button secondary"
            onClick={() => {
              setState({ stage: 'cancelling' })
              void release.current()
            }}
          >
            取消预热
          </button>
        )}
        <button className="button secondary" onClick={onOpen}>
          查看任务与录像
        </button>
      </div>
      {first && (
        <p>
          选定方案到首动作 {seconds(first.applied_ns / 1e6 - clock.current.offset - selectedAt)}
          {click > 0 && (
            <>
              {' '}
              · 点击提交到首动作 {seconds(first.applied_ns / 1e6 - clock.current.offset - click)}
              {observedAt > click && <> · 浏览器收到首动作回执 {seconds(observedAt - click)}</>}
            </>
          )}
          {' · 对时误差上限 '}
          {seconds(clock.current.roundTrip / 2 + 1)}
          {' · '}
          {first.width} 维原生动作
        </p>
      )}
      {error && <p role="alert">{error}</p>}
      {['cancelled', 'expired', 'failed'].includes(state.stage) && <p>重新选择方案可重新预热。</p>}
      {error && !session.current?.clicked && !session.current?.run && (
        <button className="button secondary" onClick={() => setRound(round + 1)}>
          重试准备
        </button>
      )}
    </section>
  )
}

export function EvaluationWarmup({
  base,
  body,
  selectedAt,
  idle,
  onOpen,
}: {
  base: string
  body: string
  selectedAt: number
  idle: number
  onOpen: (id: string) => void
}) {
  const [status, setStatus] = useState('正在核验方案与模型')
  const [frozen, setFrozen] = useState<Execution | null>(null)
  const [stream, setStream] = useState('')
  const [error, setError] = useState('')
  const [cancelled, setCancelled] = useState(false)
  const stop = useRef<() => void>(() => {})
  useEffect(() => {
    let active = true,
      checkId = '',
      checkDone = false
    const selection = crypto.randomUUID()
    const payload = JSON.parse(body)
    const withdraw = async () => {
      if (checkId && !checkDone) {
        await post(
          base + '/preview?release_check=' + encodeURIComponent(checkId),
          payload,
          { 'Idempotency-Key': selection },
          true,
        )
      }
    }
    stop.current = () => {
      active = false
      setCancelled(true)
      void withdraw().catch((e) => setError(errorMessage(e)))
    }
    async function prepare() {
      try {
        const receipt = await post<Check>(base + '/preview', payload, {
          Prefer: 'respond-async',
          'Idempotency-Key': selection,
        })
        if ('status' in receipt) {
          checkId = receipt.id
          let row = receipt
          while (active && !['SUCCEEDED', 'FAILED', 'EXPIRED', 'CANCELLED', 'RECOVERY_REQUIRED'].includes(row.status)) {
            setStatus('原生预检 · ' + (labels[row.status.toLowerCase()] || row.status))
            await wait(900)
            if (active) row = await api<Check>(base + '/checks/' + checkId)
          }
          if (!active) {
            await withdraw()
            return
          }
          checkDone = true
          if (row.status !== 'SUCCEEDED') throw new Error(row.error || '预检未通过')
        }
        if (!active) return
        setStatus('正在冻结方案')
        const execution = await post<Execution>(base + (checkId ? '?check_id=' + checkId : ''), payload, {
          'Idempotency-Key': crypto.randomUUID(),
        })
        if (!active) return
        const eligible = execution.streams.filter((s) => s.can_execute)
        if (!eligible.length) throw new Error('所选模型没有可执行的配置')
        setStream(eligible[0].stream_id)
        setFrozen({ ...execution, streams: eligible })
      } catch (e) {
        if (active) setError(errorMessage(e))
      }
    }
    void Promise.resolve().then(() => {
      if (active) return prepare()
    })
    const leave = () => {
      active = false
      void withdraw().catch(() => {})
    }
    window.addEventListener('pagehide', leave)
    return () => {
      window.removeEventListener('pagehide', leave)
      leave()
    }
  }, [base, body])
  if (error) return <p role="alert">{error}</p>
  if (cancelled) return <p role="status">已取消准备</p>
  if (!frozen)
    return (
      <div role="status">
        {status}{' '}
        <button className="button secondary" onClick={() => stop.current()}>
          取消预热
        </button>
      </div>
    )
  return (
    <>
      {frozen.streams.length > 1 && (
        <label>
          预热配置{' '}
          <select value={stream} onChange={(e) => setStream(e.target.value)}>
            {frozen.streams.map((s) => (
              <option key={s.stream_id} value={s.stream_id}>
                {s.configuration_id}
              </option>
            ))}
          </select>
        </label>
      )}
      <PreparedStream
        key={stream}
        path={base + '/' + encodeURIComponent(frozen.id) + '/streams/' + encodeURIComponent(stream)}
        selectedAt={selectedAt}
        idle={idle}
        onOpen={() => onOpen(frozen.id)}
      />
    </>
  )
}
