import type { ReactNode } from 'react'
import './pretrained-install.css'

export function CheckpointPanel({
  benchmark,
  algorithm,
  note,
  refreshing,
  onRefresh,
  children,
}: {
  benchmark: string
  algorithm: string
  note: string
  refreshing: boolean
  onRefresh: () => void
  children: ReactNode
}) {
  return (
    <section className="model-install-panel" aria-label={benchmark + ' 检查点'}>
      <h2>
        {benchmark} · {algorithm} 权重
      </h2>
      <p className="model-install-note">{note}</p>
      {children}
      <button type="button" className="text-button" disabled={refreshing} onClick={onRefresh}>
        刷新权重状态
      </button>
    </section>
  )
}

export function CheckpointCard({ children }: { children: ReactNode }) {
  return <article className="model-install-result">{children}</article>
}
