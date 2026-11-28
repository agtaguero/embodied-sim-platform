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

export default function DataImportPanel({
  navigation,
  showNotice,
  singleImportTrial = false,
}: {
  navigation?: GenerationNavigation | null
  showNotice: (text: string, error?: boolean) => void
  singleImportTrial?: boolean
}) {
  const route = useWorkspaceRoute()
  const [file, setFile] = useState<File | null>(null),
    [busy, setBusy] = useState(false),
    [error, setError] = useState(''),
    [submissionError, setSubmissionError] = useState(''),
    [phase, setPhase] = useState(''),
    [retry, setRetry] = useState(0),
    [pendingReceipt, setPendingReceipt] = useState(''),
    [trialScope, setTrialScope] = useState<'checking' | 'ready' | 'error'>('checking')
  const request = useRef<AbortController | null>(null)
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
    if (!importId) return
    if (!/^import-(?:[a-f0-9]{32}|[a-f0-9]{64})$/.test(importId)) {
      setError('导入请求编号无效')
      return
    }
    const controller = new AbortController()
    let timer: number | undefined
    setBusy(true)
    setError('')
    const poll = async () => {
      try {
        const response = await fetchApi('/api/dataset-imports/' + importId, { signal: controller.signal })
        if (singleImportTrial && response.status === 404)
          throw new Error('暂未查到导入记录。可重新读取状态，或向项目管理员提供导入编号。')
        const status = await response.json()
        if (controller.signal.aborted) return
        if (!response.ok || status.id !== importId) throw new Error(status.detail || '未读到该导入请求')
        setSubmissionError('')
        if (status.status === 'FAILED') throw new Error(status.error || '示范导入失败')
        if (status.status === 'READY' && status.dataset_id) {
          setBusy(false)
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
        setPhase(importPhases[status.status] || String(status.status))
        timer = window.setTimeout(() => void poll(), 450)
      } catch (err) {
        if (controller.signal.aborted) return
        setError(err instanceof Error ? err.message : '读取导入状态失败')
        setBusy(false)
      }
    }
    void poll()
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [importId, retry, returnTo, singleImportTrial])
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
          <p>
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
          <p role="status">
            导入请求 {importId} · {phase || '读取进度'}
          </p>
        )}
        <div className="registry-actions">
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
          <button
            className="button primary"
            disabled={!file || busy || !!importId || !canChooseFile}
            onClick={() => void upload()}
          >
            {busy ? <LoaderCircle size={16} className="spin" /> : <Upload size={16} />}{' '}
            {busy ? '正在导入并检查…' : '确认导入'}
          </button>
        </div>
      </div>
    </section>
  )
}
