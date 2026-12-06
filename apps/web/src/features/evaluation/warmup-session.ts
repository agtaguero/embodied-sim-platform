import { api } from '../../shared/api'

export const warmupBases = {
  libero: '/libero-executions',
  robotwin: '/robotwin-serial-executions',
  robocasa: '/robocasa-serial-executions',
} as const
export type WarmBenchmark = keyof typeof warmupBases
export type Selection = {
  benchmark: WarmBenchmark
  body: string
  label: string
  selectedAt: number
  idle: number
}
type Check = { id: string; status: string; error?: string }
type Stream = {
  stream_id: string
  configuration_id: string
  can_execute: boolean
  run_id?: string
  results_complete?: boolean
}
type Execution = { id: string; streams: Stream[] }
type Receipt = {
  stage: string
  expires_at?: string
  ready_at?: string
  server_now?: string
  first_action?: { applied_ns: number; width: number }
}
type Phase = 'check' | 'freeze' | 'prepare' | 'observe' | 'done'
export type Reservation = Selection & {
  key: string
  phase: Phase
  stage: string
  check?: string
  execution?: string
  streams?: Stream[]
  stream?: string
  run?: string
  cancelling?: boolean
  clicked?: number
  submitted?: boolean
  offset?: number
  rtt?: number
  receipt?: Receipt
  observedAt?: number
  error?: string
}
const slot = 'sim-platform.evaluation.preparations.v1'
const terminal = new Set(['first_action', 'cancelled', 'expired', 'failed', 'recovery_required', 'succeeded'])
const ended = new Set(['SUCCEEDED', 'FAILED', 'EXPIRED', 'CANCELLED', 'RECOVERY_REQUIRED'])
export const now = () => performance.timeOrigin + performance.now()
const wait = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms))
const post = <T>(path: string, body: unknown = {}, headers?: Record<string, string>) =>
  api<T>(path, { method: 'POST', body: JSON.stringify(body), headers })
const streamPath = (row: Reservation) =>
  warmupBases[row.benchmark] + '/' + encodeURIComponent(row.execution!) + '/streams/' + encodeURIComponent(row.stream!)
const statusPath = (row: Reservation) => streamPath(row) + '/attempts/' + encodeURIComponent(row.run!) + '?warmup=true'
const message = (err: unknown) => (err instanceof Error ? err.message : String(err))
const retryable = (err: unknown) => {
  const status = (err as { status?: number } | null)?.status
  return !status || status === 408 || status === 429 || status >= 500
}

export function forgetWarmups() {
  try {
    window.sessionStorage.removeItem(slot)
  } catch {
    /* Storage can be disabled. */
  }
}

function validDraft(body: unknown) {
  if (typeof body !== 'string') return false
  try {
    const draft = JSON.parse(body)
    return typeof draft?.plan_id === 'string' && typeof draft.model_id === 'string' && typeof draft.name === 'string'
  } catch {
    return false
  }
}

function restored(project: string): Reservation[] {
  try {
    const data = JSON.parse(window.sessionStorage.getItem(slot) || 'null')
    if (data?.project !== project || !Array.isArray(data.rows)) return []
    return data.rows.filter(
      (row: Reservation) =>
        row &&
        Object.hasOwn(warmupBases, row.benchmark) &&
        validDraft(row.body) &&
        typeof row.label === 'string' &&
        Number.isFinite(row.selectedAt) &&
        typeof row.key === 'string' &&
        ['check', 'freeze', 'prepare', 'observe', 'done'].includes(row.phase),
    )
  } catch {
    return []
  }
}

// One authenticated workbench tab owns the browser commands. The server owns admission,
// timing, execution and expiry. Only replayable identifiers and display state are kept here.
export class WarmupSession {
  private rows: Reservation[]
  private listeners = new Set<() => void>()
  private monitors = new Map<string, object>()
  private sending = new Set<string>()
  private active = false
  constructor(private project: string) {
    this.rows = restored(project)
  }
  snapshot = () => this.rows
  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }
  private publish(rows: Reservation[], persist = true) {
    this.rows = rows
    if (persist) {
      try {
        if (rows.length) window.sessionStorage.setItem(slot, JSON.stringify({ project: this.project, rows }))
        else forgetWarmups()
      } catch {
        /* The live workbench still owns this preparation. */
      }
    }
    this.listeners.forEach((listener) => listener())
  }
  private patch(key: string, fields: Partial<Reservation>, persist = true) {
    this.publish(
      this.rows.map((row) => (row.key === key ? { ...row, ...fields } : row)),
      persist,
    )
  }
  private get(key: string) {
    return this.rows.find((row) => row.key === key)
  }
  attach() {
    this.active = true
    this.rows.forEach((row) => this.monitor(row.key))
    return () => {
      this.active = false
      this.monitors.clear()
    }
  }
  begin(selection: Selection, force = false) {
    const current = this.rows.find(
      (row) =>
        row.benchmark === selection.benchmark &&
        row.body === selection.body &&
        ((!row.cancelling && row.phase !== 'done') || (!force && row.selectedAt === selection.selectedAt)),
    )
    if (current) return current.key
    const row: Reservation = { ...selection, key: crypto.randomUUID(), phase: 'check', stage: 'checking' }
    this.publish([...this.rows.filter((r) => r.phase !== 'done' || r.benchmark !== row.benchmark), row])
    this.monitor(row.key)
    return row.key
  }
  cancel(key: string) {
    const row = this.get(key)
    if (!row || row.clicked || row.phase === 'done') return
    this.patch(key, { cancelling: true, error: '' })
    this.monitor(key)
  }
  dismiss(key: string) {
    if (this.get(key)?.phase === 'done') this.publish(this.rows.filter((r) => r.key !== key))
  }
  changeStream(key: string, stream: string) {
    const row = this.get(key)
    if (
      !row ||
      !row.execution ||
      row.stream === stream ||
      row.clicked ||
      row.cancelling ||
      !row.streams?.some((item) => item.stream_id === stream)
    )
      return
    this.cancel(key)
    const next: Reservation = {
      benchmark: row.benchmark,
      body: row.body,
      label: row.label,
      idle: row.idle,
      key: crypto.randomUUID(),
      selectedAt: now(),
      phase: 'prepare',
      stage: 'queued',
      execution: row.execution,
      streams: row.streams,
      stream,
    }
    this.publish([...this.rows, next])
    this.monitor(next.key)
  }
  submit(key: string) {
    const row = this.get(key)
    if (!row || !row.run || row.stage !== 'ready' || row.cancelling || row.clicked || !row.receipt?.expires_at) return
    const clicked = now()
    if (clicked + (row.offset || 0) >= Date.parse(row.receipt.expires_at)) return
    this.patch(key, { clicked, error: '' })
    void this.sendClick(this.get(key)!)
  }
  private async sendClick(row: Reservation) {
    if (this.sending.has(row.key)) return
    this.sending.add(row.key)
    try {
      const query = new URLSearchParams({ warmup: 'submit', run_id: row.run! })
      if (row.rtt !== undefined && row.clicked) {
        query.set('click_ms', String(row.clicked + (row.offset || 0)))
        query.set('selection_to_click_ms', String(row.clicked - row.selectedAt))
        query.set('clock_error_ms', String(row.rtt / 2 + 1))
      }
      await post<Receipt>(streamPath(row) + '/execute?' + query)
      if (this.active && this.get(row.key)?.phase === 'observe') this.patch(row.key, { submitted: true })
    } catch (error) {
      // Reconcile a lost response against this attempt. Never create an alternative attempt.
      if (this.active && this.get(row.key)?.phase === 'observe') {
        this.patch(row.key, {
          error: message(error),
          ...(!retryable(error) && { clicked: undefined, submitted: false }),
        })
      }
    } finally {
      this.sending.delete(row.key)
    }
  }
  private monitor(key: string) {
    if (!this.active || this.monitors.has(key) || this.get(key)?.phase === 'done') return
    const ticket = {}
    this.monitors.set(key, ticket)
    const live = () => this.active && this.monitors.get(key) === ticket
    const update = (fields: Partial<Reservation>, persist = true) => {
      if (live()) this.patch(key, fields, persist)
    }
    const run = async () => {
      while (live()) {
        const row = this.get(key)
        if (!row || row.phase === 'done') break
        const base = warmupBases[row.benchmark]
        const payload = JSON.parse(row.body)
        try {
          if (
            row.cancelling &&
            ((row.phase === 'check' && row.check) || row.phase === 'freeze' || (row.phase === 'observe' && row.run))
          ) {
            if (row.phase === 'check' && row.check) {
              await post(base + '/preview?release_check=' + encodeURIComponent(row.check), payload, {
                'Idempotency-Key': row.key,
              })
            } else if (row.run) {
              const status = await api<Receipt>(statusPath(row), { cache: 'no-store' })
              if (status.stage === 'submitted' || terminal.has(status.stage)) {
                update({ cancelling: false, ...this.received(row, status, now(), now(), false) })
                continue
              }
              await post(streamPath(row) + '/cancel?run_id=' + encodeURIComponent(row.run))
            }
            update({ phase: 'done', stage: 'cancelled', cancelling: false, error: '' })
            continue
          }
          if (row.phase === 'check') {
            const check = row.check
              ? await api<Check>(base + '/checks/' + encodeURIComponent(row.check))
              : await post<Check>(base + '/preview', payload, { Prefer: 'respond-async', 'Idempotency-Key': row.key })
            if (!live()) break
            if (check.id && this.get(key)?.cancelling) {
              update({ check: check.id })
              continue
            }
            if (!check.status || check.status === 'SUCCEEDED')
              update({ check: check.id, phase: 'freeze', stage: 'freezing', error: '' })
            else if (ended.has(check.status))
              update({ phase: 'done', stage: 'failed', error: check.error || '原生预检未通过' })
            else {
              update({ check: check.id, stage: 'check_' + check.status.toLowerCase(), error: '' })
              await wait(900)
            }
          } else if (row.phase === 'freeze') {
            const execution = await post<Execution>(
              base + (row.check ? '?check_id=' + encodeURIComponent(row.check) : ''),
              payload,
              { 'Idempotency-Key': row.key + '-freeze' },
            )
            if (!live()) break
            if (this.get(key)?.cancelling) {
              update({ phase: 'done', stage: 'cancelled', cancelling: false })
              continue
            }
            if (execution.streams.length && execution.streams.every((s) => s.results_complete)) {
              update({ execution: execution.id, phase: 'done', stage: 'succeeded', error: '' })
              continue
            }
            const streams = execution.streams.filter((s) => !s.results_complete && (s.can_execute || s.run_id))
            if (!streams.length) {
              update({ phase: 'done', stage: 'failed', error: '所选模型没有可执行的配置' })
              continue
            }
            update({
              execution: execution.id,
              streams,
              stream: streams[0].stream_id,
              phase: 'prepare',
              stage: 'queued',
              error: '',
            })
          } else if (row.phase === 'prepare') {
            const execution = await post<Execution>(streamPath(row) + '/execute?warmup=prepare')
            const stream = execution.streams.find((s) => s.stream_id === row.stream)
            if (stream?.results_complete) {
              update({ phase: 'done', stage: 'succeeded', cancelling: false, error: '' })
              continue
            }
            if (!stream?.run_id) {
              update({ phase: 'done', stage: 'failed', error: '未找到此配置的预热尝试' })
              continue
            }
            update({ run: stream.run_id, phase: 'observe', error: '' })
          } else {
            const start = now()
            const receipt = await api<Receipt>(statusPath(row), { cache: 'no-store' })
            if (!live()) break
            const current = this.get(key)!
            const fields = this.received(current, receipt, start, now(), true)
            update(
              fields,
              receipt.stage !== current.stage || !current.receipt || fields.rtt !== current.rtt || !!current.error,
            )
            // The same recorded click can be reconciled after a reload before the POST returned.
            if (receipt.stage === 'ready' && current.clicked && !current.submitted && !current.cancelling)
              void this.sendClick(this.get(key)!)
            if (terminal.has(receipt.stage) || this.get(key)?.cancelling) continue
            await wait(current.clicked ? 200 : 800)
          }
        } catch (error) {
          if (!live()) break
          if (!retryable(error)) {
            update({ stage: 'failed', phase: 'done', cancelling: false, error: message(error) })
            continue
          }
          update({ error: '连接暂时中断，正在恢复同一次预热。' })
          await wait(1800)
        }
      }
      if (live()) this.monitors.delete(key)
    }
    void Promise.resolve().then(run)
  }
  private received(
    row: Reservation,
    receipt: Receipt,
    start: number,
    end: number,
    calibrate: boolean,
  ): Partial<Reservation> {
    const fields: Partial<Reservation> = {
      receipt,
      stage: receipt.stage,
      error: '',
      phase: terminal.has(receipt.stage) ? 'done' : 'observe',
      submitted: row.submitted || receipt.stage === 'submitted' || !!receipt.first_action,
      offset: row.offset,
      rtt: row.rtt,
    }
    if (calibrate && !row.clicked && receipt.server_now && end - start < (row.rtt ?? Infinity)) {
      fields.rtt = end - start
      fields.offset = Date.parse(receipt.server_now) - (start + end) / 2
    }
    if (receipt.first_action) fields.observedAt = row.observedAt || end
    return fields
  }
}
