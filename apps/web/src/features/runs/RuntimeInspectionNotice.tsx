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
            ? '正在检查运行环境'
            : status?.state === 'error'
              ? '环境检查未完成'
              : checked
                ? '上次环境检查'
                : '运行环境尚未检查'}
        </strong>
        <span className="banner-separator">·</span>
        <span>
          {status?.error && `${status.error}；`}
          {checked
            ? `${new Date(status!.checked_at!).toLocaleString('zh-CN', { hour12: false })}${status?.stale ? '，展示保留结果' : ''}；提交运行时仍会校验。`
            : '未知不代表未安装。检查解释器、资产与渲染设备后可创建运行。'}
        </span>
      </span>
      <button className="button secondary" disabled={checking} onClick={onCheck}>
        {checking ? '检查中…' : '检查运行环境'}
      </button>
    </div>
  )
}
