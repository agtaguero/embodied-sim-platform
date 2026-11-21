import { Box } from 'lucide-react'
import type { LucideIcon } from 'lucide-react'

export function Empty({ icon: Icon = Box, title, text }: { icon?: LucideIcon; title: string; text?: string }) {
  return (
    <div className="empty-state">
      <span className="empty-icon">
        <Icon size={20} />
      </span>
      <strong>{title}</strong>
      {text && <p>{text}</p>}
    </div>
  )
}
