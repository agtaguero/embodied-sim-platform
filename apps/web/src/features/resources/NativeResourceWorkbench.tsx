import { useEffect, useRef, useState } from 'react'
import { FlaskConical, LoaderCircle, Play, Plus, RefreshCw, ShieldCheck, Trash2 } from 'lucide-react'
import { api } from '../../shared/api'
import type { Resource, Reference } from './ResourceCenter'
import './NativeResourceWorkbench.css'
import { shown } from '../../shared/display'

type RuntimeIdentity = { sha256: string; versions: Record<string, string>; sources: Record<string, string> }
type TrialResult = {
  task_result: string
  termination: string
  control_steps: number
  simulation_time: number
  quality: {
    native_success: boolean
    finite: boolean
    goal_distance_m: number
    cube_displacement_m: number
    final_cube_speed_m_s: number
    success_definition: string
  }
  final_observation: { cube_position_m: number[] }
  provenance: { model_xml_sha256: string; runtime_identity: RuntimeIdentity; [key: string]: unknown }
  images: { initial_png_base64?: string; final_png_base64?: string }
}
type TrialSummary = {
  trial_id: string
  status: string
  created_at: string
  finished_at?: string
  instance: Reference
  error?: string | null
}
type Trial = TrialSummary & {
  requested_steps: number
  render: boolean
  snapshot_sha256: string
  resource_bundle: {
    versions: Resource[]
    roots: Reference[]
    includes_files: false
    schema_version: string
    sha256: string
  }
  result: TrialResult | null
}
type TrialPage = { items: TrialSummary[]; total: number; page: number; page_size: number }
type Templates = {
  items: { template_id: string; name: string; limitations: string[]; max_control_steps: number }[]
  execution: { concurrency: number; timeout_seconds: number }
}
type CommonProps = {
  busy: boolean
  onBusy: (busy: boolean) => void
  showNotice: (message: string, error?: boolean) => void
}
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const message = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
const refOf = (item: Resource): Reference => ({
  kind: item.kind,
  resource_id: item.resource_id,
  version_id: item.version_id,
  content_sha256: item.content_sha256,
})
const statusName = (status: string) =>
  ({ running: '执行中', completed: '执行完成', failed: '执行异常', interrupted: '执行中断' })[status] || status
const integer = (raw: string, label: string, min: number, max: number) => {
  const value = Number(raw)
  if (!raw.trim() || !Number.isSafeInteger(value) || value < min || value > max)
    throw new Error(`${label}需为 ${min}–${max} 的整数`)
  return value
}

export function NativeResourceWorkbench({
  selected,
  busy,
  onBusy,
  onCreated,
  onTrial,
  showNotice,
  mode = 'all',
}: CommonProps & {
  mode?: 'all' | 'template' | 'actions'
  selected: Resource | null
  onCreated: (resource: Resource) => void
  onTrial: (id: string) => void
}) {
  const [templates, setTemplates] = useState<Templates | null>(null)
  const [templateError, setTemplateError] = useState('')
  const [templateName, setTemplateName] = useState('Panda 推方块实验')
  const [error, setError] = useState('')
  const [operation, setOperation] = useState('')
  const [seed, setSeed] = useState('42')
  const [instanceName, setInstanceName] = useState('Panda 原生初态')
  const [steps, setSteps] = useState('120')
  const [stepLimit, setStepLimit] = useState<number | null>(null)
  const lastInstanceVersion = useRef('')
  const [render, setRender] = useState(true)
  const [validated, setValidated] = useState<{ task: Reference; scene: Reference; native_checked: boolean } | null>(
    null,
  )
  const [sampled, setSampled] = useState<{ version_id: string; evidence: unknown } | null>(null)
  useEffect(() => {
    const controller = new AbortController()
    void api<Templates>('/resource-execution/templates', { signal: controller.signal })
      .then(setTemplates)
      .catch((err) => {
        if (!controller.signal.aborted) setTemplateError(message(err))
      })
    return () => controller.abort()
  }, [])
  // An instance's task reference belongs to its immutable version.
  const selectedVersion = selected?.version_id || '',
    isInstance = selected?.kind === 'instance'
  const instanceTask = isInstance ? (selected.data.task as Reference | undefined) : undefined
  const taskResourceId = instanceTask?.resource_id || '',
    taskVersionId = instanceTask?.version_id || ''
  useEffect(() => {
    setError('')
    setValidated(null)
    setStepLimit(null)
    if (!isInstance) return
    const controller = new AbortController()
    void api<Resource>(
      `/resources/${encodeURIComponent(taskResourceId)}/versions/${encodeURIComponent(taskVersionId)}`,
      { signal: controller.signal },
    )
      .then((value) => {
        const limit = Math.min(120, Number(value.data.max_steps))
        if (!Number.isInteger(limit) || limit < 1) throw new Error('所引用任务没有有效的最大步数')
        setStepLimit(limit)
        if (lastInstanceVersion.current !== selectedVersion) setSteps(String(limit))
        lastInstanceVersion.current = selectedVersion
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(message(err))
      })
    return () => controller.abort()
  }, [selectedVersion, isInstance, taskResourceId, taskVersionId])
  const run = async (label: string, action: () => Promise<void>, template = false) => {
    setOperation(label)
    onBusy(true)
    setError('')
    if (template) setTemplateError('')
    try {
      await action()
    } catch (err) {
      ;(template ? setTemplateError : setError)(message(err))
      showNotice(message(err), true)
    } finally {
      setOperation('')
      onBusy(false)
    }
  }
  return (
    <section className="registry-panel native-workbench" aria-label="原生配置试运行">
      <div className="registry-panel-header">
        <h3>
          <FlaskConical size={18} />
          原生配置试运行
        </h3>
        <span className="registry-chip">MuJoCo / Portable Panda</span>
      </div>
      <div className="registry-panel-body">
        <p className="registry-section-note">
          创建内置模板 → 选择任务的固定版本并校验、采样 → 选择实例试运行。当前只支持 Panda 推方块配置；不产生官方
          Benchmark 成绩，也不调用用户模型或发布训练数据。
        </p>
        <div className="native-workbench-grid">
          {mode !== 'actions' && (
            <div className="native-workbench-step">
              <h4>创建模板</h4>
              {templateError && (
                <p className="registry-error" role="alert">
                  {templateError}
                </p>
              )}
              <form
                noValidate
                onSubmit={(event) => {
                  event.preventDefault()
                  void run(
                    '正在创建模板',
                    async () => {
                      if (!templateName.trim() || templateName.trim().length > 140)
                        throw new Error('模板名称需为 1–140 个字符')
                      const result = await api<{ task: Resource }>('/resource-execution/templates/panda-push', {
                        method: 'POST',
                        body: pretty({ name: templateName.trim() }),
                      })
                      onCreated(result.task)
                      showNotice('已创建四个资产、场景与任务版本；可继续校验并采样')
                    },
                    true,
                  )
                }}
              >
                <label>
                  模板名称
                  <input
                    maxLength={140}
                    value={templateName}
                    onChange={(event) => setTemplateName(event.target.value)}
                    disabled={busy}
                  />
                </label>
                <button className="button secondary" disabled={busy || !templates?.items.length}>
                  <Plus size={15} />
                  创建 Panda 模板
                </button>
              </form>
              <details>
                <summary>支持范围与执行限制</summary>
                <ul>
                  {templates?.items[0]?.limitations.map((item) => (
                    <li key={item}>{item}</li>
                  ))}
                </ul>
                <p>
                  在场景配置页编辑场景，再创建引用该场景版本的任务版本。支持方块 XY、同 Y 的目标
                  X、质量与摩擦；其他尚未实现的配置会被校验拒绝。
                </p>
                <p>
                  本地单 worker；请求上限 {templates?.execution.timeout_seconds ?? 90}{' '}
                  秒，不自动重试。配置表单不提供通用三维编辑。
                </p>
              </details>
            </div>
          )}
          {mode !== 'template' && (
            <div className="native-workbench-step">
              <h4>{selected?.kind === 'instance' ? '3，从保存初态试运行' : '2，校验与原生采样'}</h4>
              {selected && ['task', 'instance'].includes(selected.kind) ? (
                <>
                  <p className="native-selection">
                    当前{selected.kind === 'task' ? '任务' : '实例'}：<strong>{shown(selected.name)}</strong> / v
                    {selected.revision}
                    <code>{selected.version_id}</code>
                  </p>
                  {error && (
                    <p className="registry-error" role="alert">
                      {error}
                    </p>
                  )}
                  {selected.kind === 'task' ? (
                    <>
                      <button
                        className="button secondary"
                        disabled={busy}
                        onClick={() =>
                          void run('正在校验配置', async () => {
                            const value = await api<{ task: Reference; scene: Reference; native_checked: boolean }>(
                              '/resource-execution/validate',
                              { method: 'POST', body: pretty(refOf(selected)) },
                            )
                            setValidated(value)
                            showNotice('配置在支持范围内；尚未运行物理')
                          })
                        }
                      >
                        <ShieldCheck size={15} />
                        校验所选任务版本
                      </button>
                      {validated && validated.task.version_id === selected.version_id && (
                        <p className="native-feedback" role="status">
                          配置校验通过，尚未运行物理（native_checked=false）。场景版本：
                          <code>{validated.scene.version_id}</code>
                        </p>
                      )}
                      <form
                        noValidate
                        onSubmit={(event) => {
                          event.preventDefault()
                          void run('正在采样并保存原生初态', async () => {
                            const nextSeed = integer(seed, '随机种子', 0, Number.MAX_SAFE_INTEGER)
                            if (!instanceName.trim() || instanceName.trim().length > 200)
                              throw new Error('实例名称需为 1–200 个字符')
                            const value = await api<{ instance: Resource; native_validation: unknown }>(
                              '/resource-execution/instances',
                              {
                                method: 'POST',
                                body: pretty({ task: refOf(selected), seed: nextSeed, name: instanceName.trim() }),
                              },
                            )
                            setSampled({ version_id: value.instance.version_id, evidence: value.native_validation })
                            onCreated(value.instance)
                            showNotice('已运行原生采样并保存完整物理初态，可继续试运行')
                          })
                        }}
                      >
                        <div className="registry-form">
                          <label>
                            实例名称
                            <input
                              value={instanceName}
                              maxLength={200}
                              onChange={(event) => setInstanceName(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                          <label>
                            随机种子（seed）
                            <input
                              type="number"
                              min={0}
                              max={Number.MAX_SAFE_INTEGER}
                              step={1}
                              value={seed}
                              onChange={(event) => setSeed(event.target.value)}
                              disabled={busy}
                            />
                          </label>
                        </div>
                        <small>
                          采样会再次校验配置，运行 120 个 settling 物理步并保存完整初态；固定场景不会因 seed
                          改变布局。网页支持 JavaScript 安全整数范围内的 seed。
                        </small>
                        <button className="button primary" disabled={busy}>
                          <Plus size={15} />
                          原生采样并保存实例
                        </button>
                      </form>
                    </>
                  ) : (
                    <form
                      noValidate
                      onSubmit={(event) => {
                        event.preventDefault()
                        void run('正在执行原生试运行', async () => {
                          if (!stepLimit) throw new Error('请等待任务步数限制加载完成')
                          const maxSteps = integer(steps, '控制步数', 1, stepLimit)
                          const value = await api<Trial>('/resource-execution/trials', {
                            method: 'POST',
                            body: pretty({ instance: refOf(selected), max_steps: maxSteps, render }),
                          })
                          onTrial(value.trial_id)
                          showNotice(
                            value.status === 'completed'
                              ? `执行完成，${value.result?.task_result === 'success' ? '任务成功' : '任务未成功'}`
                              : `${statusName(value.status)}：${value.error || '请查看记录'}`,
                            value.status !== 'completed',
                          )
                        })
                      }}
                    >
                      <div className="registry-form">
                        <label>
                          控制步数（max_steps）
                          <input
                            type="number"
                            min={1}
                            max={stepLimit ?? 120}
                            step={1}
                            value={steps}
                            onChange={(event) => setSteps(event.target.value)}
                            disabled={busy || stepLimit === null}
                          />
                          <small>
                            {stepLimit === null
                              ? '正在读取固定任务版本…'
                              : `当前任务上限 ${stepLimit} 步；120 步约 6 秒仿真时间。`}
                          </small>
                        </label>
                        <div className="registry-checks">
                          <label>
                            <input
                              type="checkbox"
                              checked={render}
                              onChange={(event) => setRender(event.target.checked)}
                              disabled={busy}
                            />
                            保存首尾图像
                          </label>
                        </div>
                      </div>
                      <p className="registry-section-note">
                        每次都恢复此实例保存的初态。本机采样资格、模型和代码身份由执行器再次核对；手写、复制或仅导入元数据的实例需重新采样。
                      </p>
                      <button className="button primary" disabled={busy || stepLimit === null}>
                        <Play size={15} />
                        开始原生试运行
                      </button>
                    </form>
                  )}
                  {sampled && sampled.version_id === selected.version_id && (
                    <details>
                      <summary>本次原生采样证据</summary>
                      <pre>{pretty(sampled.evidence)}</pre>
                    </details>
                  )}
                </>
              ) : (
                <p className="registry-section-note">
                  创建模板会自动选中任务。已有资源可从任务库或固定实例页打开对应版本，再执行此步骤。
                </p>
              )}
            </div>
          )}
        </div>
        {operation && (
          <p className="native-pending" role="status">
            <LoaderCircle size={16} className="spin" />
            {operation}… 请等待本次响应，避免重复提交。试运行结束不等于任务成功。
          </p>
        )}
      </div>
    </section>
  )
}

function TrialDetail({ trial }: { trial: Trial }) {
  const result = trial.result
  const quality = result?.quality
  const height = result?.final_observation.cube_position_m?.[2]
  const checks = quality
    ? [
        {
          name: '距目标（XY）',
          value: quality.goal_distance_m,
          unit: 'm',
          rule: '≤ 0.035 m',
          passed: quality.goal_distance_m <= 0.035,
        },
        {
          name: '实际位移（XY）',
          value: quality.cube_displacement_m,
          unit: 'm',
          rule: '≥ 0.09 m',
          passed: quality.cube_displacement_m >= 0.09,
        },
        {
          name: '物体中心高度',
          value: height,
          unit: 'm',
          rule: '0.025 ± 0.025 m',
          passed: height !== undefined && Math.abs(height - 0.025) <= 0.025,
        },
        {
          name: '末速',
          value: quality.final_cube_speed_m_s,
          unit: 'm/s',
          rule: '< 0.12 m/s',
          passed: quality.final_cube_speed_m_s < 0.12,
        },
        { name: '有限数值', value: quality.finite ? '是' : '否', unit: '', rule: '全部有限', passed: quality.finite },
      ]
    : []
  return (
    <div className="native-trial-detail">
      <div className="native-outcomes">
        <div>
          <small>执行状态</small>
          <strong>{statusName(trial.status)}</strong>
        </div>
        <div className={result?.task_result === 'success' ? 'native-success' : 'native-unsuccessful'}>
          <small>任务结果</small>
          <strong>{result ? (result.task_result === 'success' ? '任务成功' : '任务未成功') : '尚无任务结果'}</strong>
        </div>
      </div>
      <p className="registry-section-note">
        执行完成只表示请求的控制步已结束；任务必须同时满足全部成功判据。短步试运行可能正常完成但未达标。
      </p>
      {trial.error && (
        <p className="registry-error" role="alert">
          {trial.error}
        </p>
      )}
      <dl className="registry-metadata">
        <dt>记录 ID</dt>
        <dd>
          <code>{trial.trial_id}</code>
        </dd>
        <dt>请求步数</dt>
        <dd>{trial.requested_steps}</dd>
        <dt>创建时间</dt>
        <dd>{date(trial.created_at)}</dd>
        <dt>结束时间</dt>
        <dd>{trial.finished_at ? date(trial.finished_at) : '尚未结束'}</dd>
        {result && (
          <>
            <dt>控制步 / 仿真时间</dt>
            <dd>
              {result.control_steps} / {result.simulation_time.toFixed(3)} 秒
            </dd>
            <dt>终止原因</dt>
            <dd>{result.termination === 'time_limit' ? '达到请求时限（time_limit）' : result.termination}</dd>
          </>
        )}
      </dl>
      {quality && (
        <>
          <h4>成功判据，必须全部满足</h4>
          <div className="registry-table-wrap">
            <table className="registry-table">
              <thead>
                <tr>
                  <th>判据</th>
                  <th>实际值</th>
                  <th>要求</th>
                  <th>结果</th>
                </tr>
              </thead>
              <tbody>
                {checks.map((check) => (
                  <tr key={check.name}>
                    <td>{shown(check.name)}</td>
                    <td>
                      {typeof check.value === 'number' ? check.value.toFixed(6) : (check.value ?? '缺失')} {check.unit}
                    </td>
                    <td>{check.rule}</td>
                    <td className={check.passed ? 'native-success' : 'native-unsuccessful'}>
                      {check.passed ? '通过' : '未通过'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <details>
            <summary>执行器返回的完整判据</summary>
            <pre>{pretty(quality)}</pre>
          </details>
        </>
      )}
      {result && (
        <>
          <h4>首尾图像</h4>
          {result.images.initial_png_base64 || result.images.final_png_base64 ? (
            <div className="native-images">
              {(
                [
                  ['initial_png_base64', '初始状态'],
                  ['final_png_base64', '结束状态'],
                ] as const
              ).map(
                ([key, label]) =>
                  result.images[key] && (
                    <figure key={key}>
                      <img src={`data:image/png;base64,${result.images[key]}`} alt={`Panda 推方块试运行${label}`} />
                      <figcaption>{label}</figcaption>
                    </figure>
                  ),
              )}
            </div>
          ) : (
            <p className="registry-section-note">本次未保存图像。勾选“保存首尾图像”后可新建一条试运行记录。</p>
          )}
        </>
      )}
      <details>
        <summary>精确资源版本、初态与代码身份</summary>
        <dl className="registry-metadata native-identity">
          <dt>实例资源 ID</dt>
          <dd>
            <code>{trial.instance.resource_id}</code>
          </dd>
          <dt>实例版本 ID</dt>
          <dd>
            <code>{trial.instance.version_id}</code>
          </dd>
          <dt>实例内容 SHA-256</dt>
          <dd>
            <code>{trial.instance.content_sha256}</code>
          </dd>
          <dt>初态 SHA-256</dt>
          <dd>
            <code>{trial.snapshot_sha256}</code>
          </dd>
          {result && (
            <>
              <dt>模型 XML SHA-256</dt>
              <dd>
                <code>{result.provenance.model_xml_sha256}</code>
              </dd>
              <dt>代码与运行库身份</dt>
              <dd>
                <code>{result.provenance.runtime_identity.sha256}</code>
              </dd>
              <dt>运行库版本</dt>
              <dd>
                {Object.entries(result.provenance.runtime_identity.versions).map(([key, value]) => (
                  <div key={key}>
                    {key}: {value}
                  </div>
                ))}
              </dd>
            </>
          )}
        </dl>
        <h4>固定资源闭包</h4>
        <pre>{pretty(trial.resource_bundle)}</pre>
        {result && (
          <>
            <h4>源码逐文件摘要与执行证据</h4>
            <pre>{pretty(result.provenance)}</pre>
          </>
        )}
      </details>
    </div>
  )
}

export function NativeResourceHistory({
  busy,
  onBusy,
  showNotice,
  revision,
  trialId,
  onSelect,
  onDeleted,
}: CommonProps & { revision: number; trialId: string; onSelect: (id: string) => void; onDeleted: () => void }) {
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(5)
  const [list, setList] = useState<TrialPage | null>(null)
  const [trial, setTrial] = useState<Trial | null>(null)
  const [loading, setLoading] = useState(true)
  const [detailLoading, setDetailLoading] = useState(false)
  const [error, setError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [tick, setTick] = useState(0)
  const [confirmDelete, setConfirmDelete] = useState('')
  const refresh = () => setTick((value) => value + 1)
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    void api<TrialPage>(`/resource-execution/trials?page=${page}&page_size=${pageSize}`, { signal: controller.signal })
      .then((value) => {
        const pages = Math.max(1, Math.ceil(value.total / pageSize))
        if (page > pages) {
          setPage(pages)
          return
        }
        setList(value)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(message(err))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [page, pageSize, revision, tick])
  useEffect(() => {
    if (!trialId) {
      setTrial(null)
      setDetailError('')
      return
    }
    const controller = new AbortController()
    setDetailLoading(true)
    setDetailError('')
    void api<Trial>(`/resource-execution/trials/${encodeURIComponent(trialId)}`, { signal: controller.signal })
      .then(setTrial)
      .catch((err) => {
        if (!controller.signal.aborted) {
          setTrial(null)
          setDetailError(message(err))
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) setDetailLoading(false)
      })
    return () => controller.abort()
  }, [trialId, revision, tick])
  useEffect(() => {
    setConfirmDelete('')
  }, [trialId])
  useEffect(() => {
    if (!busy && !list?.items.some((item) => item.status === 'running') && trial?.status !== 'running') return
    const timer = window.setTimeout(refresh, 3000)
    return () => window.clearTimeout(timer)
  }, [busy, list, trial, tick])
  const remove = async () => {
    if (!trial || trial.status === 'running') return
    onBusy(true)
    setDetailError('')
    try {
      await api(`/resource-execution/trials/${encodeURIComponent(trial.trial_id)}`, { method: 'DELETE' })
      onSelect('')
      setConfirmDelete('')
      onDeleted()
      refresh()
      showNotice('已删除试运行记录，并解除它的资源引用保护')
    } catch (err) {
      setDetailError(message(err))
      showNotice(message(err), true)
    } finally {
      onBusy(false)
    }
  }
  const pages = Math.max(1, Math.ceil((list?.total ?? 0) / pageSize))
  return (
    <section className="registry-panel native-history" id="native-resource-history" aria-label="原生试运行历史">
      <div className="registry-panel-header">
        <h3>原生试运行历史</h3>
        <div className="registry-actions">
          <span className="registry-count">{list?.total ?? 0} 条记录</span>
          <button className="button secondary" disabled={loading} onClick={refresh}>
            <RefreshCw size={14} />
            刷新记录
          </button>
        </div>
      </div>
      <div className="registry-panel-body">
        <p className="registry-section-note">
          所有实例的配置试运行记录。保留记录会保护其固定实例版本及依赖；删除记录会同时删除结果与图像、解除该项引用。
        </p>
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        <div className="native-history-layout">
          <div>
            {loading && !list ? (
              <p role="status">正在读取记录…</p>
            ) : list?.items.length ? (
              <div className="native-trial-list">
                {list.items.map((item) => (
                  <button
                    className="registry-item"
                    key={item.trial_id}
                    aria-pressed={trialId === item.trial_id}
                    disabled={busy}
                    onClick={() => onSelect(item.trial_id)}
                  >
                    <strong>{statusName(item.status)}</strong>
                    <small>{date(item.created_at)}</small>
                    <code>{item.trial_id}</code>
                    <small>实例版本：{item.instance.version_id}</small>
                    {item.status === 'completed' && <small>打开记录查看任务结果与判据</small>}
                  </button>
                ))}
              </div>
            ) : (
              <p className="registry-empty">尚无试运行记录。</p>
            )}
            <div className="registry-pagination">
              <span>
                第 {page} / {pages} 页
              </span>
              <label>
                每页记录
                <select
                  value={pageSize}
                  disabled={busy}
                  onChange={(event) => {
                    setPageSize(Number(event.target.value))
                    setPage(1)
                  }}
                >
                  {[5, 10, 20].map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
                </select>
              </label>
              <div className="registry-actions">
                <button
                  className="button secondary"
                  disabled={busy || loading || page <= 1}
                  onClick={() => setPage((value) => value - 1)}
                >
                  上一页
                </button>
                <button
                  className="button secondary"
                  disabled={busy || loading || page >= pages}
                  onClick={() => setPage((value) => value + 1)}
                >
                  下一页
                </button>
              </div>
            </div>
          </div>
          <div>
            {detailError && (
              <p className="registry-error" role="alert">
                {detailError}
              </p>
            )}
            {detailLoading ? (
              <p role="status">正在读取试运行详情…</p>
            ) : trial && trial.trial_id === trialId ? (
              <>
                <TrialDetail trial={trial} />
                <div className="native-trial-delete">
                  {confirmDelete === trial.trial_id ? (
                    <>
                      <p>删除这条记录及首尾图像？此操作会解除它的资源引用保护。</p>
                      <div className="registry-actions">
                        <button
                          className="button danger"
                          disabled={busy || trial.status === 'running'}
                          onClick={() => void remove()}
                        >
                          <Trash2 size={14} />
                          确认删除试运行记录
                        </button>
                        <button className="button secondary" disabled={busy} onClick={() => setConfirmDelete('')}>
                          取消
                        </button>
                      </div>
                    </>
                  ) : (
                    <button
                      className="button danger"
                      disabled={busy || trial.status === 'running'}
                      onClick={() => setConfirmDelete(trial.trial_id)}
                    >
                      <Trash2 size={14} />
                      删除此试运行记录
                    </button>
                  )}
                  {trial.status === 'running' && <small>执行中的记录不能删除；状态会自动刷新。</small>}
                </div>
              </>
            ) : (
              !detailError && <p className="registry-empty">选择记录，查看执行状态、任务判据、首尾图像和精确版本。</p>
            )}
          </div>
        </div>
      </div>
    </section>
  )
}
