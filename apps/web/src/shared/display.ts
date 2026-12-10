/** Server catalogs keep their frozen names; the workbench shows their middle-dot separators as slashes. */
export function shown<T>(value: T): T {
  return (typeof value === 'string' ? value.replace(/\s*·\s*/g, ' / ') : value) as T
}

export const nativeStatusNames: Record<string, string> = {
  ready: '尚未开始',
  unsupported: '模型不支持',
  pending: '尚未开始',
  queued: '排队中',
  running: '执行中',
  succeeded: '完成',
  checking_inputs: '核验评测文件和权重',
  initializing_native: '初始化原生环境',
  failed: '执行失败',
  cancelled: '已取消',
  cleaning_up: '正在清理',
  loading_policy: '加载策略',
  evaluating: '原生评测',
  finished: '已结束',
  not_started: '尚未开始',
  completed: '完成',
  incomplete: '未完成',
  execution_failed: '执行异常',
}
export function executionPhase({ status, phase }: { status: string; phase?: string }) {
  // A remote attempt can advance the run before it publishes a native phase.
  const current = !phase || (phase === 'queued' && status !== 'queued') ? status : phase
  return nativeStatusNames[current] || current
}
