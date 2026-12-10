import { useEffect, useRef, useState } from 'react'
import { LoaderCircle, Trash2 } from 'lucide-react'
import { api } from '../../shared/api'
import { shown } from '../../shared/display'

export type EvaluationDeleteTarget = {
  id: string
  name: string
  path: string
  kind: '方案' | '任务集' | '任务'
  location: string
}
export function DeletedEvaluationNotice({ deletedAt }: { deletedAt?: string | null }) {
  return (
    <p className="tw-warning" role="status">
      此记录已删除{deletedAt ? `（${new Date(deletedAt).toLocaleString('zh-CN')}）` : ''}
      ，仅供查看历史，不能再次启动。已有运行记录和录像仍保留。
    </p>
  )
}

export default function DeleteEvaluationDialog({
  target,
  onClose,
  onDeleted,
}: {
  target: EvaluationDeleteTarget
  onClose: () => void
  onDeleted: () => void
}) {
  const dialog = useRef<HTMLDialogElement>(null),
    action = useRef<AbortController | null>(null)
  const [busy, setBusy] = useState(false),
    [error, setError] = useState('')
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => {
      action.current?.abort()
      element?.close()
    }
  }, [])
  const confirm = async () => {
    if (action.current) return
    const controller = new AbortController()
    action.current = controller
    setBusy(true)
    setError('')
    try {
      const result = await api<{ id: string; deleted: boolean }>(target.path, {
        method: 'DELETE',
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      if (!result.deleted || result.id !== target.id) throw new Error('未确认删除结果，请刷新记录后重试。')
      onDeleted()
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '删除失败，请重试')
    } finally {
      if (!controller.signal.aborted) {
        action.current = null
        setBusy(false)
      }
    }
  }
  return (
    <dialog
      ref={dialog}
      className="delete-run-dialog"
      aria-labelledby="delete-evaluation-title"
      aria-describedby="delete-evaluation-description"
      onCancel={(event) => {
        event.preventDefault()
        if (!action.current) onClose()
      }}
    >
      <h2 id="delete-evaluation-title">
        <Trash2 size={16} />
        删除{target.kind}
      </h2>
      <p className="delete-run-task">
        {shown(target.name)}
        <small>{target.id}</small>
      </p>
      <p id="delete-evaluation-description">
        {target.kind === '方案'
          ? '从方案列表移除。已经冻结的任务可以继续执行，运行记录和录像仍可查看。'
          : '从列表移除。已有运行记录和录像仍可查看。'}
      </p>
      {error && (
        <p className="delete-run-error" role="alert">
          {error}
        </p>
      )}
      <div className="delete-run-actions">
        <button
          className="button secondary"
          autoFocus
          disabled={busy}
          onClick={() => {
            if (!action.current) onClose()
          }}
        >
          取消
        </button>
        <button className="button danger" disabled={busy} onClick={() => void confirm()}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <Trash2 size={14} />} {busy ? '正在删除…' : '确认删除'}
        </button>
      </div>
    </dialog>
  )
}
