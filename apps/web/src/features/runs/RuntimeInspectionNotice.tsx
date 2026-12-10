import type { RuntimeInspection } from '../../shared/api'

export default function RuntimeInspectionNotice({
  status,
  busy,
  onCheck,
}: {
  status?: RuntimeInspection
  busy: boolean
  onCheck: () => void
}) {
  const checking = busy || !!status?.refreshing
  const checked = !!status?.checked_at
  return (
    <div className="notice-banner" role="status">
      <span>
        <strong>
          {checking
            ? '正在探测运行时'
            : status?.state === 'error'
              ? '运行时探测未完成'
              : checked
                ? '上次运行时探测'
                : '运行时尚未探测'}
        </strong>
        {status?.task_id && (
          <span>
            任务 {status.task_id} · {status.phase}
          </span>
        )}
        {(status?.error || checked) && (
          <span>
            {status?.error && `：${status.error}`}
            {checked &&
              `${status?.error ? '，' : ' '}${new Date(status!.checked_at!).toLocaleString('zh-CN', { hour12: false })}${status?.stale ? '，显示保留结果' : ''}`}
          </span>
        )}
      </span>
      <button className="button secondary compact" disabled={checking} onClick={onCheck}>
        {checking ? '探测中…' : '探测运行时'}
      </button>
    </div>
  )
}
