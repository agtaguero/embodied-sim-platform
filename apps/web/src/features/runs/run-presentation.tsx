import { Ban, Check, Clock3, X } from 'lucide-react'
import type { Run } from '../../shared/api'

export const statusLabels: Record<Run['status'], string> = {
  queued: '排队中',
  running: '运行中',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
}

export const formatTime = (value?: string) =>
  value && Number.isFinite(new Date(value).getTime())
    ? new Date(value).toLocaleString('zh-CN', {
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      })
    : '—'

export const number = (value?: number, digits = 1) =>
  typeof value === 'number' && Number.isFinite(value)
    ? value.toLocaleString('zh-CN', { maximumFractionDigits: digits })
    : '—'

export const isModelEvaluation = (run: Run) =>
  run.purpose === 'model_evaluation' || run.result?.validation_kind === 'model_evaluation'

export const completedCount = (run: Run) => run.completed_episodes ?? run.result?.episodes?.length ?? 0

export const isActive = (run: Pick<Run, 'status'>) => run.status === 'running' || run.status === 'queued'

// Each state carries its own shape as well as colour, so it reads without hue.
const statusIcons: Partial<Record<Run['status'], typeof Check>> = {
  queued: Clock3,
  succeeded: Check,
  failed: X,
  cancelled: Ban,
}

export function Status({ status }: { status: Run['status'] }) {
  const Icon = statusIcons[status]
  return (
    <span className={`badge status-${status}`}>
      {Icon ? <Icon size={12} strokeWidth={3} aria-hidden="true" /> : <span className="status-dot" />}
      {statusLabels[status] || status}
    </span>
  )
}
