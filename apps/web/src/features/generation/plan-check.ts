import { api } from '../../shared/api'

export type GenerationPlanCheck = {
  kind: 'generation_plan_check'
  id: string
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'expired'
  plan_id?: string | null
  error?: string | null
}

export function isGenerationPlanCheck(value: unknown): value is GenerationPlanCheck {
  return typeof value === 'object' && value !== null && 'kind' in value && value.kind === 'generation_plan_check'
}

function nextRead(signal: AbortSignal) {
  return new Promise<void>((resolve, reject) => {
    const stop = () => {
      window.clearTimeout(timer)
      reject(signal.reason)
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener('abort', stop)
      resolve()
    }, 1000)
    if (signal.aborted) stop()
    else signal.addEventListener('abort', stop, { once: true })
  })
}

export async function readCheckedPlan<T>(
  id: string,
  signal: AbortSignal,
  observe: (check: GenerationPlanCheck) => void,
) {
  while (!signal.aborted) {
    const value = await api<GenerationPlanCheck>('/generation-plan-checks/' + encodeURIComponent(id), { signal })
    if (value.id !== id || !isGenerationPlanCheck(value)) throw new Error('生成计划校验回执与原编号不一致')
    if (signal.aborted) break
    observe(value)
    if (value.status === 'succeeded' && value.plan_id) {
      return api<T>('/generation-plans/' + encodeURIComponent(value.plan_id), { signal })
    }
    if (value.status !== 'queued' && value.status !== 'running') throw new Error(value.error || '生成计划校验未完成')
    await nextRead(signal)
  }
  throw signal.reason
}
