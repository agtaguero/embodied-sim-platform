import { ChevronLeft, ChevronRight } from 'lucide-react'

export default function Pagination({
  page,
  total,
  pageSize,
  onPageChange,
  onPageSizeChange,
}: {
  page: number
  total: number
  pageSize: number
  onPageChange: (page: number) => void
  onPageSizeChange?: (size: number) => void
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const current = Math.min(page, pages)
  return (
    <nav className="pagination" aria-label="记录分页">
      <span aria-live="polite">
        共 {total} 条{total > 0 && ` · 第 ${(current - 1) * pageSize + 1}–${Math.min(current * pageSize, total)} 条`}
      </span>
      <div className="pagination-controls">
        {onPageSizeChange && (
          <label>
            每页{' '}
            <select
              aria-label="每页记录数"
              value={pageSize}
              onChange={(event) => onPageSizeChange(Number(event.target.value))}
            >
              {[10, 20, 50].map((size) => (
                <option key={size} value={size}>
                  {size} 条
                </option>
              ))}
            </select>
          </label>
        )}
        <button className="button secondary" disabled={current <= 1} onClick={() => onPageChange(current - 1)}>
          <ChevronLeft size={14} />
          上一页
        </button>
        <span>
          {current} / {pages} 页
        </span>
        <button className="button secondary" disabled={current >= pages} onClick={() => onPageChange(current + 1)}>
          下一页
          <ChevronRight size={14} />
        </button>
      </div>
    </nav>
  )
}
