import { useCallback, useEffect, useRef, useState } from 'react'
import { fetchApi, readJsonResponse } from '../../shared/api'
import { LoaderCircle, Upload } from 'lucide-react'
import type { GenerationNavigation } from '../generation/generation-navigation'
import { dataReturnParams } from './data-workspace-state'
import { navigateWorkspace, useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import { shown } from '../../shared/display'

const importPhases: Record<string, string> = {
  QUEUED: '等待 CPU 资源',
  STARTING: '正在启动校验容器',
  RUNNING: '正在检查轨迹',
  FINALIZING: '正在发布数据集并登记资产',
  RECOVERY_REQUIRED: '正在恢复作业',
  CANCELLING: '正在取消',
}

function trialImportId(location: unknown) {
  return typeof location === 'string'
    ? /^\/api\/dataset-imports\/(import-[a-f0-9]{64})$/.exec(location)?.[1]
    : undefined
}

type ImportCommand = {
  importId: string
  task: string
  revision: number
  action: 'cancel' | 'retry'
}

function importCommand(
  receipt: {
    id: string
    status: string
    task_id?: string
    task_revision?: number
    task_status?: string
    task_action?: string
    cleanup_pending?: boolean
    dataset_id?: string
  },
  canRetry: boolean,
): ImportCommand | null {
  const { task_id: task, task_revision: revision, task_action: action, task_status: state } = receipt
  if (
    typeof task !== 'string' ||
    !/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/.test(task) ||
    typeof revision !== 'number' ||
    !Number.isSafeInteger(revision) ||
    revision < 1 ||
    receipt.cleanup_pending !== false ||
    receipt.dataset_id ||
    !state
  )
    return null
  if (
    (action === 'cancel' && receipt.status === state && ['QUEUED', 'STARTING', 'RUNNING'].includes(state)) ||
    (canRetry &&
      action === 'retry' &&
      receipt.status === 'FAILED' &&
      ['FAILED', 'EXPIRED', 'CANCELLED'].includes(state))
  )
    return { importId: receipt.id, task, revision, action }
  return null
}

export default function DataImportPanel({
  navigation,
  showNotice,
  singleImportTrial = false,
  canRetryImport = false,
}: {
  navigation?: GenerationNavigation | null
  showNotice: (text: string, error?: boolean) => void
  singleImportTrial?: boolean
  canRetryImport?: boolean
}) {
  const route = useWorkspaceRoute()
  const [file, setFile] = useState<File | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [submissionError, setSubmissionError] = useState(''),
    [phase, setPhase] = useState(''),
    [command, setCommand] = useState<ImportCommand | null>(null),
    [retry, setRetry] = useState(0),
    [pendingReceipt, setPendingReceipt] = useState(''),
    [trialScope, setTrialScope] = useState<'checking' | 'ready' | 'error'>('checking')
  const request = useRef<AbortController | null>(null)
  const reading = useRef<AbortController | null>(null)
  const sending = useRef<AbortController | null>(null)
  const submissionKey = useRef('')
  const notice = useRef(showNotice)
  notice.current = showNotice
  const importId = route.params.get('import_id') || ''
  const canChooseFile = !singleImportTrial || (!importId && trialScope === 'ready')
  const canReadAgain = importId
    ? !!error
    : !!pendingReceipt ||
      (singleImportTrial && (trialScope === 'error' || (trialScope === 'ready' && !!submissionError)))
  const returnTo = importId
    ? route.params.get('return_to') || workspaceHref('data', 'sources', { action: 'import' })
    : dataReturnParams(route).return_to
  const openReceipt = useCallback(
    (id: string) => {
      if (
        navigateWorkspace(
          'data',
          'sources',
          { action: 'import', return_to: returnTo, import_id: id },
          singleImportTrial,
        ) === false
      ) {
        setPendingReceipt(id)
        setTrialScope('error')
        setError(`已保留导入回执 ${id}。允许离开当前页面后可重新读取。`)
      } else setPendingReceipt('')
    },
    [returnTo, singleImportTrial],
  )
  useEffect(() => () => request.current?.abort(), [])
  useEffect(() => {
    if (!singleImportTrial || route.view !== 'sources' || importId) return
    const controller = new AbortController()
    setTrialScope('checking')
    async function readTrialScope() {
      try {
        const response = await fetchApi('/api/auth/session', { signal: controller.signal })
        const session = await readJsonResponse<{ access_mode?: string; trial_import_status_url?: string }>(response)
        if (controller.signal.aborted) return
        if (session.access_mode !== 'trial_dataset_import') throw new Error('当前试用已结束或已撤回。')
        const original = trialImportId(session.trial_import_status_url)
        if (session.trial_import_status_url !== undefined && !original) throw new Error('试用导入回执地址无效。')
        if (original) {
          openReceipt(original)
        } else {
          setTrialScope('ready')
        }
      } catch (err) {
        if (controller.signal.aborted) return
        setTrialScope('error')
        setError(err instanceof Error ? err.message : '读取试用导入回执失败')
      }
    }
    void readTrialScope()
    return () => controller.abort()
  }, [importId, retry, openReceipt, route.view, singleImportTrial])
  useEffect(() => {
    setCommand(null)
    setPhase('')
    setBusy(false)
    if (!importId) return
    if (!/^import-(?:[a-f0-9]{32}|[a-f0-9]{64})$/.test(importId)) {
      setError('导入请求编号无效')
      return
    }
    const controller = new AbortController()
    reading.current = controller
    let timer: number | undefined
    setBusy(true)
    setError('')
    const poll = async () => {
      if (controller.signal.aborted) return
      try {
        const response = await fetchApi('/api/dataset-imports/' + importId, { signal: controller.signal })
        if (singleImportTrial && response.status === 404)
          throw new Error('暂未查到导入记录。可重新读取状态，或向项目管理员提供导入编号。')
        const status = await response.json()
        if (controller.signal.aborted) return
        if (!response.ok || status.id !== importId) throw new Error(status.detail || '未读到该导入请求')
        setSubmissionError('')
        setCommand(singleImportTrial ? null : importCommand(status, canRetryImport))
        if (status.status === 'FAILED') {
          const failure =
            status.task_status === 'CANCELLED'
              ? '导入已取消'
              : status.task_status === 'EXPIRED'
                ? '导入排队超时'
                : (typeof status.error === 'string' && status.error) || '示范导入失败'
          setPhase('本次执行已结束')
          setError(
            !singleImportTrial && status.cleanup_pending
              ? failure + '。上次执行的资源仍在回收，请稍后重新读取状态。'
              : failure,
          )
          setBusy(false)
          return
        }
        if (status.status === 'READY') {
          if (typeof status.dataset_id !== 'string' || !status.dataset_id) throw new Error('未读到已发布的数据集编号')
          setBusy(false)
          setPhase('已完成')
          if (status.data_asset_registration_error)
            notice.current(
              `数据已导入，资产关联失败：${status.data_asset_registration_error}。${
                singleImportTrial ? '请保留导入编号。' : '可在数据集详情重试关联。'
              }`,
              true,
            )
          const navigated = navigateWorkspace(
            'data',
            'datasets',
            {
              return_to: singleImportTrial ? workspaceHref('data', 'sources') : returnTo,
              dataset_id: status.dataset_id,
            },
            singleImportTrial,
          )
          if (navigated === false) setError(`数据集 ${status.dataset_id} 已就绪，允许离开当前页面后可重新读取。`)
          return
        }
        if (typeof status.status !== 'string' || !Object.hasOwn(importPhases, status.status))
          throw new Error('导入进度无法识别，请重新读取状态。')
        setPhase(importPhases[status.status])
        timer = window.setTimeout(() => void poll(), 450)
      } catch (err) {
        if (controller.signal.aborted) return
        setCommand(null)
        setPhase('状态待读取')
        setError(err instanceof Error ? err.message : '读取导入状态失败')
        setBusy(false)
      }
    }
    void poll()
    return () => {
      controller.abort()
      reading.current = null
      sending.current?.abort()
      sending.current = null
      window.clearTimeout(timer)
    }
  }, [importId, retry, returnTo, singleImportTrial, canRetryImport])
  const sendCommand = async () => {
    if (
      !command ||
      command.importId !== importId ||
      singleImportTrial ||
      (command.action === 'retry' && !canRetryImport) ||
      !reading.current ||
      reading.current.signal.aborted ||
      sending.current
    )
      return
    reading.current.abort()
    const controller = new AbortController()
    sending.current = controller
    const { task, revision, action } = command
    setCommand(null)
    setBusy(true)
    setError('')
    setPhase(action === 'cancel' ? '正在请求取消' : '正在请求重试')
    try {
      const response = await fetchApi('/api/v2/tasks/' + task + '/' + action, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Idempotency-Key': `dataset-import-${task}-${action}-${revision}`,
        },
        body: JSON.stringify({ expected_revision: revision }),
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      if (response.status !== 202) {
        setError(
          response.status === 409
            ? '任务状态已变化或暂时无法执行，请重新读取状态。'
            : response.status === 403
              ? '当前入口不允许此操作，可重新读取状态。'
              : `操作结果待确认（HTTP ${response.status}），请重新读取状态。`,
        )
        return
      }
      const value = await response.json()
      if (controller.signal.aborted) return
      if (value.task_id !== task || !Number.isSafeInteger(value.revision) || value.revision <= revision)
        throw new Error('Invalid task receipt')
      setRetry((attempt) => attempt + 1)
    } catch {
      if (!controller.signal.aborted) setError('操作结果待确认，请重新读取状态。')
    } finally {
      if (sending.current === controller) {
        sending.current = null
        setBusy(false)
        setPhase('状态待读取')
      }
    }
  }
  const select = (value?: File) => {
    if (!canChooseFile) return
    setPendingReceipt('')
    setError('')
    setSubmissionError('')
    setFile(null)
    if (!value) return
    if (!value.name.toLowerCase().endsWith('.zip')) {
      setError('请选择平台示范格式的 ZIP 文件。')
      return
    }
    if (value.size > (singleImportTrial ? 64 * 1024 : 512 * 1024 ** 2)) {
      setError(singleImportTrial ? '本次试用的 ZIP 不能超过 64 KiB。' : '单个 ZIP 不能超过 512 MiB，请拆分后导入。')
      return
    }
    setFile(value)
    submissionKey.current = ''
    if (importId) navigateWorkspace('data', 'sources', { action: 'import', return_to: returnTo }, true)
  }
  const upload = async () => {
    if (!file || request.current || !canChooseFile) return
    const controller = new AbortController()
    request.current = controller
    setBusy(true)
    setError('')
    setSubmissionError('')
    try {
      submissionKey.current ||= crypto.randomUUID()
      const response = await fetchApi('/api/datasets/import', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/zip',
          Prefer: 'respond-async',
          'Idempotency-Key': submissionKey.current,
        },
        body: file,
        signal: controller.signal,
      })
      const trialReceipt = singleImportTrial ? trialImportId(response.headers?.get('Location')) : undefined
      const value = await response.json().catch(() => {
        if (trialReceipt) return null
        if (response.status === 413)
          throw new Error('ZIP 文件超过当前上传入口的大小限制。请减少包内轨迹，或拆成可分别导入的较小 ZIP 后重试。')
        throw new Error(`导入响应无法解析（HTTP ${response.status}）。请在数据集列表核对导入结果。`)
      })
      if (controller.signal.aborted) return
      if (trialReceipt) {
        if (!response.ok)
          setSubmissionError(typeof value?.detail === 'string' ? value.detail : `导入响应 HTTP ${response.status}。`)
        if (value?.status) setPhase(importPhases[value.status] || String(value.status))
        setFile(null)
        openReceipt(trialReceipt)
        return
      }
      if (!response.ok) throw new Error(typeof value.detail === 'string' ? value.detail : '示范数据校验失败')
      if (typeof value.id !== 'string' || !value.id)
        throw new Error('服务没有返回有效数据集，请刷新数据集列表核对导入结果。')
      if (value.status_url === '/api/dataset-imports/' + value.id && value.task_id) {
        setPhase(importPhases[value.status] || String(value.status))
        setFile(null)
        openReceipt(value.id)
        return
      }
      showNotice(
        value.data_asset_registration_error
          ? `数据已导入，但资产关联失败：${value.data_asset_registration_error}。数据文件已保留，${
              singleImportTrial ? '无需重复导入。' : '请在数据集详情重试关联，无需重复导入。'
            }`
          : '数据已导入并通过格式检查；原生任务结果尚未验证。',
        !!value.data_asset_registration_error,
      )
      navigateWorkspace('data', 'datasets', { ...dataReturnParams(route), dataset_id: value.id })
    } catch (err) {
      if (controller.signal.aborted) return
      const message = err instanceof Error ? err.message : '导入失败，请重试。'
      if (singleImportTrial) {
        setSubmissionError(message)
        setTrialScope('checking')
        setRetry((attempt) => attempt + 1)
      } else setError(message)
    } finally {
      if (!controller.signal.aborted) setBusy(false)
      if (request.current === controller) request.current = null
    }
  }
  return (
    <section className="registry-panel" aria-label="导入示范数据">
      <div className="registry-panel-header">
        <h2>导入示范数据</h2>
        <a className="text-button" href={workspaceHref('data', 'sources')}>
          返回来源管理
        </a>
      </div>
      <div className="registry-panel-body">
        <p>上传平台示范格式的 ZIP，检查轨迹与文件后进入数据集。导入不启动模型，也不代表原生任务成功。</p>
        {navigation?.entrypoint.kind === 'dataset_import' && (
          <p className="generation-entry-notice">
            来源任务：{navigation.task_name}。实际任务与控制格式将按数据包内容核对。
          </p>
        )}
        <p className="registry-section-note">
          {singleImportTrial
            ? '请选择本次提供的 FrozenLake ZIP。文件上限为 64 KiB，只能导入一次。'
            : '单个文件上限 512 MiB；官方数据获取请使用来源管理中的官方来源入口。'}
        </p>
        <label className="registry-field">
          示范 ZIP
          <input
            aria-label="示范 ZIP"
            type="file"
            accept=".zip,application/zip"
            disabled={busy || !canChooseFile}
            onChange={(event) => select(event.target.files?.[0])}
          />
        </label>
        {file && (
          <p className="registry-card-id">
            {shown(file.name)} /{' '}
            {singleImportTrial ? `${(file.size / 1024).toFixed(1)} KiB` : `${(file.size / 1024 ** 2).toFixed(1)} MiB`}
          </p>
        )}
        {(error || submissionError) && (
          <p className="registry-error" role="alert">
            {[submissionError, error].filter(Boolean).join(' ')}
          </p>
        )}
        {singleImportTrial && !importId && trialScope === 'checking' && (
          <p role="status">正在核对本次试用的导入回执…</p>
        )}
        {importId && (
          <>
            <p role="status">{phase || '正在读取导入进度'}</p>
            <p className="registry-section-note registry-card-id">导入请求 {importId}</p>
          </>
        )}
        {!singleImportTrial && command?.importId === importId && command.action === 'retry' && canRetryImport && (
          <p className="registry-section-note">重试使用本次上传的 ZIP，无需重新选择文件。</p>
        )}
        <div className="registry-actions">
          {!singleImportTrial && command?.importId === importId && (command.action === 'cancel' || canRetryImport) && (
            <button className="button" onClick={() => void sendCommand()}>
              {command.action === 'cancel' ? '取消导入' : '重试导入'}
            </button>
          )}
          {canReadAgain && (
            <button
              className="button"
              onClick={() => {
                setError('')
                if (pendingReceipt) {
                  openReceipt(pendingReceipt)
                  return
                }
                if (!importId) setTrialScope('checking')
                setRetry((attempt) => attempt + 1)
              }}
            >
              重新读取状态
            </button>
          )}
          {!importId && (
            <button className="button primary" disabled={!file || busy || !canChooseFile} onClick={() => void upload()}>
              {busy ? <LoaderCircle size={16} className="spin" /> : <Upload size={16} />}{' '}
              {busy ? '正在导入并检查…' : '确认导入'}
            </button>
          )}
        </div>
      </div>
    </section>
  )
}
