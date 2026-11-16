import { useEffect, useRef, useState } from 'react'
import { LoaderCircle, Trash2 } from 'lucide-react'
import type { Run } from '../../shared/api'
import { formatTime } from './run-presentation'

export function DeleteRunDialog({
  run,
  onClose,
  onConfirm,
}: {
  run: Run
  onClose: () => void
  onConfirm: () => Promise<void>
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  const confirm = async () => {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await onConfirm()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : '删除失败，请重试')
      setBusy(false)
    }
  }
  return (
    <dialog
      ref={dialog}
      className="delete-run-dialog"
      aria-labelledby="delete-run-title"
      aria-describedby="delete-run-description"
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) onClose()
      }}
    >
      <h2 id="delete-run-title">
        <Trash2 size={19} />
        删除运行及本地数据
      </h2>
      <p className="delete-run-task">
        {run.task_id}
        <small>
          {formatTime(run.created_at)} · {run.id}
        </small>
      </p>
      <p id="delete-run-description">
        将永久删除这条运行记录，以及对应的日志、录像、预览和结果文件，无法恢复。所属批次会标记数据已清理，不再生成完整汇总成绩。
      </p>
      {error && (
        <p className="delete-run-error" role="alert">
          {error}
        </p>
      )}
      <div className="delete-run-actions">
        <button className="button secondary" autoFocus disabled={busy} onClick={onClose}>
          取消
        </button>
        <button className="button danger" disabled={busy} onClick={() => void confirm()}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <Trash2 size={14} />} {busy ? '正在删除…' : '确认删除'}
        </button>
      </div>
    </dialog>
  )
}
