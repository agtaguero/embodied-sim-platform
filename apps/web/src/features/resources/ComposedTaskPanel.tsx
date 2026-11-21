import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { Download, FlaskConical, LoaderCircle, Play, Plus, RefreshCw, ShieldCheck, Trash2 } from 'lucide-react'
import { api } from '../../shared/api'
import type { Reference, Resource } from './ResourceCenter'
import './ComposedTaskPanel.css'
import { shown } from '../../shared/display'

type Parameters = Record<string, unknown>
type TaskData = {
  template_id: string
  scene?: Reference
  robot_node_id?: string
  max_steps: number
  initialization: { parameters: Parameters }
  success: { rule: string; parameters: Parameters }
  [key: string]: unknown
}
type Capabilities = {
  template_id: string
  task_defaults: TaskData
  limits: Record<string, unknown>
  limitations?: string[]
  [key: string]: unknown
}
type SceneNode = { node_id: string; roles?: string[] }
type Validation = { status: string; native_checked: boolean; [key: string]: unknown }
type TrialResult = {
  success: boolean
  termination: string
  control_steps: number
  final_observation?: Parameters
  observation?: Parameters
  trajectory?: unknown[]
  renders?: { before_png_base64?: string; after_png_base64?: string }
  [key: string]: unknown
}
type TrialSummary = {
  id: string
  status: string
  created_at?: string
  finished_at?: string
  instance?: Reference
  resource?: Reference
  settings?: { seed_text?: string; max_steps?: number }
  error?: unknown
  [key: string]: unknown
}
type Trial = TrialSummary & { purpose?: string; result?: TrialResult | null }
type TrialPage = { items: TrialSummary[]; total: number; page: number; page_size: number }
type Props = {
  mode?: 'all' | 'actions' | 'history'
  initialTrialId?: string
  onTrial?: (id: string) => void
  onDirtyChange?: (dirty: boolean) => void
  resource: Resource | null
  busy: boolean
  onBusy: (value: boolean) => void
  onSaved: (resource: Resource) => void
  onChanged: () => void
  showNotice: (message: string, error?: boolean) => void
  revision: number
}
const TEMPLATE = 'composed_panda_push_v1'
const pretty = (value: unknown) => JSON.stringify(value, null, 2)
const message = (error: unknown) =>
  error instanceof Error ? error.message : typeof error === 'string' ? error : pretty(error) || '请求失败'
const refOf = (resource: Resource): Reference => ({
  kind: resource.kind,
  resource_id: resource.resource_id,
  version_id: resource.version_id,
  content_sha256: resource.content_sha256,
})
const statusName = (status: string) =>
  ({ running: '执行中', completed: '执行完成', failed: '执行异常', interrupted: '执行中断' })[status] || status
const taskResultName = (trial: Trial) =>
  trial.status === 'completed' && typeof trial.result?.success === 'boolean'
    ? trial.result.success
      ? '任务成功'
      : '任务未成功'
    : '无有效任务结果'
const date = (value?: string) => (value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—')
const integer = (raw: string, label: string, max: number) => {
  const value = Number(raw)
  if (!raw.trim() || !Number.isSafeInteger(value) || value < 1 || value > max)
    throw new Error(`${label}需为 1–${max} 的整数`)
  return value
}
const objectJSON = (raw: string, label: string): Parameters => {
  let value: unknown
  try {
    value = JSON.parse(raw)
  } catch {
    throw new Error(`${label}不是有效 JSON`)
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`${label}需要 JSON 对象 {}`)
  return value as Parameters
}
const capabilityStepLimit = (capabilities: Capabilities | null) => {
  const limit = Number(capabilities?.limits.max_control_steps ?? capabilities?.limits.max_steps ?? 600)
  return Number.isSafeInteger(limit) && limit > 0 ? limit : 600
}

function TrialReport({ trial }: { trial: Trial }) {
  const result = trial.result
  const renders = result?.renders
  return (
    <div className="composed-trial-report" aria-label="组合场景任务试运行报告">
      <div className="composed-outcomes">
        <div>
          <small>执行状态</small>
          <strong>{statusName(trial.status)}</strong>
        </div>
        <div className={trial.status === 'completed' && result?.success ? 'composed-success' : 'composed-incomplete'}>
          <small>任务结果</small>
          <strong>{taskResultName(trial)}</strong>
        </div>
      </div>
      <p className="registry-section-note">
        执行完成表示控制过程正常结束。任务成功由固定任务版本的全部成功判据决定；短步试运行可以执行完成但尚未达标。
      </p>
      {trial.error != null && (
        <p className="registry-error" role="alert">
          {message(trial.error)}
        </p>
      )}
      <dl className="registry-metadata">
        <dt>记录 ID</dt>
        <dd>
          <code>{trial.id}</code>
        </dd>
        <dt>创建 / 结束</dt>
        <dd>
          {date(trial.created_at)} / {date(trial.finished_at)}
        </dd>
        <dt>用途</dt>
        <dd>配置试运行（configuration_trial）</dd>
        {trial.settings?.seed_text !== undefined && (
          <>
            <dt>固定 seed</dt>
            <dd>{trial.settings.seed_text}</dd>
          </>
        )}
        {trial.settings?.max_steps !== undefined && (
          <>
            <dt>请求控制步数</dt>
            <dd>{trial.settings.max_steps}</dd>
          </>
        )}
        {trial.instance && (
          <>
            <dt>固定实例版本</dt>
            <dd>
              <code>{trial.instance.version_id}</code>
            </dd>
          </>
        )}
        {result && (
          <>
            <dt>实际控制步</dt>
            <dd>{result.control_steps}</dd>
            <dt>终止原因</dt>
            <dd>{result.termination}</dd>
          </>
        )}
      </dl>
      {result && (
        <>
          {renders?.before_png_base64 || renders?.after_png_base64 ? (
            <div className="composed-images">
              {(
                [
                  ['before_png_base64', '恢复的初始状态'],
                  ['after_png_base64', '试运行结束状态'],
                ] as const
              ).map(
                ([key, label]) =>
                  renders?.[key] && (
                    <figure key={key}>
                      <img src={`data:image/png;base64,${renders[key]}`} alt={`组合场景任务${label}`} />
                      <figcaption>{label}</figcaption>
                    </figure>
                  ),
              )}
            </div>
          ) : (
            <p className="registry-section-note">此记录未保存首尾图像。</p>
          )}
          <details>
            <summary>实际观测与成功判据</summary>
            <pre>
              {pretty({
                observation: result.final_observation ?? result.observation,
                success: result.success,
                ...Object.fromEntries(
                  Object.entries(result).filter(([key]) => /quality|criteria|checks|metrics|predicate/.test(key)),
                ),
              })}
            </pre>
          </details>
        </>
      )}
      <div className="registry-actions">
        <a
          className="button secondary"
          href={`/api/composed-tasks/trials/${encodeURIComponent(trial.id)}`}
          download={`composed-task-trial-${trial.id}.json`}
        >
          <Download size={14} />
          下载完整报告 JSON
        </a>
        <small>下载保留服务端原始整数和完整执行证据。</small>
      </div>
      <details>
        <summary>完整报告，初态、来源、绑定与轨迹</summary>
        <pre>{pretty(trial)}</pre>
        <small>超出 JavaScript 安全整数范围的数值以下载文件为准。</small>
      </details>
    </div>
  )
}

export default function ComposedTaskPanel({
  resource,
  busy,
  onBusy,
  onSaved,
  onChanged,
  showNotice,
  revision,
  mode = 'all',
  initialTrialId = '',
  onTrial,
  onDirtyChange,
}: Props) {
  const [capabilities, setCapabilities] = useState<Capabilities | null>(null)
  const [capabilityError, setCapabilityError] = useState('')
  const [capabilityTick, setCapabilityTick] = useState(0)
  const [name, setName] = useState('')
  const [creationDirty, setCreationDirty] = useState(false)
  useEffect(() => {
    onDirtyChange?.(creationDirty)
    return () => onDirtyChange?.(false)
  }, [creationDirty, onDirtyChange])
  const [robot, setRobot] = useState(''),
    [object, setObject] = useState(''),
    [goal, setGoal] = useState('')
  const [maxSteps, setMaxSteps] = useState('360')
  const [initialization, setInitialization] = useState('{}'),
    [success, setSuccess] = useState('{}')
  const [seed, setSeed] = useState('42'),
    [instanceName, setInstanceName] = useState('')
  const [steps, setSteps] = useState('360'),
    [render, setRender] = useState(true)
  const [task, setTask] = useState<Resource | null>(null),
    [taskLoading, setTaskLoading] = useState(false),
    [taskError, setTaskError] = useState('')
  const [operation, setOperation] = useState(''),
    [error, setError] = useState('')
  const [validation, setValidation] = useState<{ version: string; result: Validation } | null>(null)
  const [sampled, setSampled] = useState<{ version: string; seed: string; evidence: unknown } | null>(null)
  const lastResource = useRef('')
  const [page, setPage] = useState(1),
    [tick, setTick] = useState(0)
  const [history, setHistory] = useState<TrialPage | null>(null),
    [historyLoading, setHistoryLoading] = useState(false),
    [historyError, setHistoryError] = useState('')
  const [trialId, setTrialId] = useState(''),
    [trial, setTrial] = useState<Trial | null>(null),
    [trialLoading, setTrialLoading] = useState(false),
    [trialError, setTrialError] = useState('')
  const [confirmDelete, setConfirmDelete] = useState('')
  const relevant = !!resource && ['scene', 'task', 'instance'].includes(resource.kind)
  const nodes =
    resource?.kind === 'scene' && Array.isArray(resource.data.objects) ? (resource.data.objects as SceneNode[]) : []
  const limit = capabilityStepLimit(capabilities)
  const taskData = task?.data as TaskData | undefined
  const supportedTask = taskData?.template_id === (capabilities?.template_id || TEMPLATE)
  const trialLimit =
    taskData && Number.isSafeInteger(taskData.max_steps) && taskData.max_steps > 0
      ? Math.min(limit, taskData.max_steps)
      : null

  useEffect(() => {
    if (mode === 'history') return
    const controller = new AbortController()
    setCapabilityError('')
    void api<Capabilities>('/composed-tasks/capabilities', { signal: controller.signal })
      .then((value) => {
        setCapabilities(value)
        setInitialization(pretty(value.task_defaults.initialization.parameters))
        setSuccess(pretty(value.task_defaults.success.parameters))
        setMaxSteps(String(value.task_defaults.max_steps))
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setCapabilityError(message(cause))
      })
    return () => controller.abort()
  }, [capabilityTick, mode])

  // A version's content is immutable: reload on a new version, reading the
  // latest record and capability limits when it does.
  const loadResource = useEffectEvent(() => {
    setTask(null)
    setTaskError('')
    setTaskLoading(false)
    if (!resource) return
    if (lastResource.current !== resource.version_id) {
      setCreationDirty(false)
      setError('')
      setValidation(null)
      setName(`${resource.name} / Panda 推物任务`)
      setInstanceName(`${resource.name}，原生初态`)
      if (resource.kind === 'scene') {
        const choices = Array.isArray(resource.data.objects) ? (resource.data.objects as SceneNode[]) : []
        const find = (role: string) =>
          choices.find((node) => node.roles?.includes(role) || node.node_id.toLowerCase().includes(role))?.node_id || ''
        setRobot(find('robot') || find('panda'))
        setObject(find('object') || find('cube'))
        setGoal(find('goal') || find('target'))
      }
      lastResource.current = resource.version_id
    }
    if (resource.kind === 'task') {
      setTask(resource)
      return
    }
    if (resource.kind !== 'instance') return
    const reference = resource.data.task as Reference | undefined
    if (!reference?.resource_id || !reference.version_id) {
      setTaskError('实例缺少完整的固定任务引用')
      return
    }
    const controller = new AbortController()
    setTaskLoading(true)
    void api<Resource>(
      `/resources/${encodeURIComponent(reference.resource_id)}/versions/${encodeURIComponent(reference.version_id)}`,
      { signal: controller.signal },
    )
      .then((value) => {
        if (value.content_sha256 !== reference.content_sha256) throw new Error('固定任务版本的内容摘要不匹配')
        setTask(value)
        setSteps(String(Math.min(capabilityStepLimit(capabilities), Number(value.data.max_steps))))
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setTaskError(message(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setTaskLoading(false)
      })
    return () => controller.abort()
  })
  useEffect(() => loadResource(), [resource?.version_id])

  useEffect(() => {
    if (mode === 'actions' || (!relevant && mode !== 'history')) return
    const controller = new AbortController()
    setHistoryLoading(true)
    setHistoryError('')
    void api<TrialPage>(`/composed-tasks/trials?page=${page}&page_size=5`, { signal: controller.signal })
      .then((value) => {
        if (page > Math.max(1, Math.ceil(value.total / 5))) {
          setPage(Math.max(1, Math.ceil(value.total / 5)))
          return
        }
        setHistory(value)
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setHistoryError(message(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setHistoryLoading(false)
      })
    return () => controller.abort()
  }, [relevant, page, tick, revision, mode])

  useEffect(() => {
    setConfirmDelete('')
    setTrial(null)
    setTrialError('')
    if (!trialId) return
    const controller = new AbortController()
    setTrialLoading(true)
    void api<Trial>(`/composed-tasks/trials/${encodeURIComponent(trialId)}`, { signal: controller.signal })
      .then(setTrial)
      .catch((cause) => {
        if (!controller.signal.aborted) setTrialError(message(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setTrialLoading(false)
      })
    return () => controller.abort()
  }, [trialId, tick])

  const run = async (label: string, action: () => Promise<void>) => {
    if (busy) return
    onBusy(true)
    setOperation(label)
    setError('')
    try {
      await action()
    } catch (cause) {
      setError(message(cause))
      showNotice(message(cause), true)
    } finally {
      onBusy(false)
      setOperation('')
    }
  }
  useEffect(() => {
    setTrialId(initialTrialId)
  }, [initialTrialId])
  const chooseTrial = (id: string) => {
    if (mode !== 'all' && onTrial) {
      onTrial(id)
      if (mode === 'actions') return
    }
    setTrialId(id)
    window.setTimeout(
      () => document.getElementById('composed-task-history')?.scrollIntoView({ behavior: 'smooth', block: 'start' }),
      30,
    )
  }
  if ((!resource || !relevant) && mode !== 'history') return null
  const nodeSelect = (label: string, value: string, change: (value: string) => void) => (
    <label>
      {label}
      <select required value={value} onChange={(event) => change(event.target.value)} disabled={busy}>
        <option value="">选择当前场景节点</option>
        {nodes.map((node) => (
          <option key={node.node_id} value={node.node_id}>
            {node.node_id}
            {node.roles?.length ? ` / ${node.roles.join(', ')}` : ''}
          </option>
        ))}
      </select>
    </label>
  )

  return (
    <section className="registry-panel composed-task-panel" aria-label="组合场景任务">
      <div className="registry-panel-header">
        <h3>
          <FlaskConical size={16} />
          组合场景任务
        </h3>
        <span className="registry-chip">真实资产，Panda 七关节</span>
      </div>
      <div className="registry-panel-body">
        {mode !== 'history' && resource && (
          <>
            <p className="registry-section-note">
              已保存场景 → 固定任务 → 原生采样实例 → 恢复初态试运行。使用所选场景的实际资产与物理配置运行 Panda
              推物控制器，记录配置试运行结果。
            </p>
            <p className="composed-selection">
              当前{resource.kind === 'scene' ? '场景' : resource.kind === 'task' ? '任务' : '实例'}：
              <strong>{shown(resource.name)}</strong> / v{resource.revision}
              <code>{resource.version_id}</code>
            </p>
            {error && (
              <p className="registry-error" role="alert">
                {error}
              </p>
            )}
            {capabilityError && (
              <div className="registry-error" role="alert">
                任务能力读取失败：{capabilityError}
                <button className="text-button" disabled={busy} onClick={() => setCapabilityTick((value) => value + 1)}>
                  重试读取能力
                </button>
              </div>
            )}
            {resource.kind === 'scene' ? (
              <form
                className="composed-task-form"
                onChange={() => setCreationDirty(true)}
                onSubmit={(event) => {
                  event.preventDefault()
                  void run('正在创建固定任务', async () => {
                    if (!capabilities) throw new Error('请先加载任务能力与默认绑定')
                    if (!name.trim() || name.trim().length > 200) throw new Error('任务名称需为 1–200 个字符')
                    if (![robot, object, goal].every((id) => nodes.some((node) => node.node_id === id)))
                      throw new Error('请选择当前场景中的机器人、操作物体与目标节点')
                    if (new Set([robot, object, goal]).size !== 3)
                      throw new Error('机器人、操作物体与目标必须使用三个不同节点')
                    const value = await api<Resource>('/composed-tasks/tasks', {
                      method: 'POST',
                      body: pretty({
                        name: name.trim(),
                        scene: refOf(resource),
                        robot_node_id: robot,
                        object_node_id: object,
                        goal_node_id: goal,
                        initialization_parameters: objectJSON(initialization, '初始化与控制绑定'),
                        success_parameters: objectJSON(success, '成功判据'),
                        max_steps: integer(maxSteps, '任务最大控制步数', limit),
                      }),
                    })
                    onSaved(value)
                    showNotice('已创建引用当前场景固定版本的任务，可继续原生采样')
                  })
                }}
              >
                <h4>1，从当前场景创建任务</h4>
                <div className="registry-form">
                  <label>
                    任务名称
                    <input
                      required
                      maxLength={200}
                      value={name}
                      disabled={busy}
                      onChange={(event) => setName(event.target.value)}
                    />
                  </label>
                  <label>
                    任务最大控制步数
                    <input
                      required
                      type="number"
                      min={1}
                      max={limit}
                      step={1}
                      value={maxSteps}
                      disabled={busy}
                      onChange={(event) => setMaxSteps(event.target.value)}
                    />
                    <small>执行器上限 {limit} 步。</small>
                  </label>
                  {nodeSelect('机器人节点', robot, setRobot)}
                  {nodeSelect('操作物体节点', object, setObject)}
                  {nodeSelect('目标节点', goal, setGoal)}
                </div>
                <p className="registry-section-note">
                  默认映射为完整 Panda：joint1…joint7、actuator1…actuator7、手部 TCP。物体与目标默认绑定名为 root
                  的刚体；其他命名需在高级配置中明确填写。此处引用的是已保存的场景版本，请先保存场景编辑器中的修改。
                </p>
                <details>
                  <summary>高级配置，关节、执行器、TCP 与成功判据</summary>
                  <p>
                    参数从当前服务的 Panda 预设载入。模型内部名称使用资产原始名称；场景节点 ID
                    由上方选择固定。错误的映射或模型加载会显示失败原因。
                  </p>
                  <div className="registry-form">
                    <label>
                      初始化与控制绑定（JSON 对象）
                      <textarea
                        spellCheck={false}
                        value={initialization}
                        onChange={(event) => setInitialization(event.target.value)}
                        disabled={busy}
                      />
                    </label>
                    <label>
                      成功判据（JSON 对象）
                      <textarea
                        spellCheck={false}
                        value={success}
                        onChange={(event) => setSuccess(event.target.value)}
                        disabled={busy}
                      />
                    </label>
                  </div>
                  <button
                    type="button"
                    className="button secondary"
                    disabled={busy || !capabilities}
                    onClick={() => {
                      if (capabilities) {
                        setCreationDirty(true)
                        setInitialization(pretty(capabilities.task_defaults.initialization.parameters))
                        setSuccess(pretty(capabilities.task_defaults.success.parameters))
                        setMaxSteps(String(capabilities.task_defaults.max_steps))
                      }
                    }}
                  >
                    恢复当前 Panda 预设
                  </button>
                </details>
                <button className="button primary" disabled={busy || !capabilities || nodes.length < 3}>
                  <Plus size={16} />
                  基于当前场景创建任务
                </button>
              </form>
            ) : (
              <div className="composed-task-form">
                {taskLoading ? (
                  <p role="status">
                    <LoaderCircle size={16} className="spin" />
                    正在读取固定任务版本…
                  </p>
                ) : taskError ? (
                  <p className="registry-error" role="alert">
                    {taskError}
                  </p>
                ) : !supportedTask ? (
                  <p className="registry-notice">
                    当前资源的任务不使用组合场景 Panda 模板。请先选中已保存的场景，在本面板创建组合场景任务。
                  </p>
                ) : (
                  <>
                    <h4>{resource.kind === 'task' ? '2，检查配置并采样真实初态' : '3，恢复保存初态并试运行'}</h4>
                    <details>
                      <summary>查看此任务的固定绑定与判据</summary>
                      <pre>{pretty(taskData)}</pre>
                    </details>
                    {resource.kind === 'task' ? (
                      <>
                        <button
                          className="button secondary"
                          disabled={busy}
                          onClick={() =>
                            void run('正在检查任务配置', async () => {
                              const value = await api<Validation>('/composed-tasks/validate', {
                                method: 'POST',
                                body: pretty({ ref: refOf(resource) }),
                              })
                              setValidation({ version: resource.version_id, result: value })
                              showNotice(
                                value.status === 'configuration_supported'
                                  ? '配置在支持范围内；实际模型与物理状态将在采样时检查'
                                  : '当前配置不受支持',
                                value.status !== 'configuration_supported',
                              )
                            })
                          }
                        >
                          <ShieldCheck size={16} />
                          检查配置支持范围
                        </button>
                        {validation?.version === resource.version_id && (
                          <div
                            className={
                              validation.result.status === 'configuration_supported'
                                ? 'composed-feedback'
                                : 'registry-error'
                            }
                            role="status"
                          >
                            <p>
                              {validation.result.status === 'configuration_supported'
                                ? '配置支持检查通过'
                                : '配置不受支持'}{' '}
                              /{' '}
                              {validation.result.native_checked
                                ? '包含原生检查'
                                : '尚未运行物理（native_checked=false）'}
                            </p>
                            <details>
                              <summary>完整配置检查结果</summary>
                              <pre>{pretty(validation.result)}</pre>
                            </details>
                          </div>
                        )}
                        <form
                          className="composed-task-form"
                          onSubmit={(event) => {
                            event.preventDefault()
                            void run('正在采样并保存真实初态', async () => {
                              if (!/^\d+$/.test(seed) || BigInt(seed) > 9223372036854775807n)
                                throw new Error('seed 需为 0–9223372036854775807 的整数')
                              if (!instanceName.trim() || instanceName.trim().length > 200)
                                throw new Error('实例名称需为 1–200 个字符')
                              const seedText = BigInt(seed).toString()
                              const body = `{"task":${JSON.stringify(refOf(resource))},"seed":${seedText},"name":${JSON.stringify(instanceName.trim())}}`
                              const value = await api<{ instance: Resource; native_validation: unknown }>(
                                '/composed-tasks/sample',
                                { method: 'POST', body },
                              )
                              setSampled({
                                version: value.instance.version_id,
                                seed: seedText,
                                evidence: value.native_validation,
                              })
                              onSaved(value.instance)
                              showNotice('已采样实际组合模型并保存初态，可从该实例重复恢复试运行')
                            })
                          }}
                        >
                          <div className="registry-form">
                            <label>
                              实例名称
                              <input
                                required
                                maxLength={200}
                                value={instanceName}
                                onChange={(event) => setInstanceName(event.target.value)}
                                disabled={busy}
                              />
                            </label>
                            <label>
                              采样 seed
                              <input
                                aria-label="组合任务采样seed"
                                required
                                inputMode="numeric"
                                pattern="[0-9]+"
                                value={seed}
                                onChange={(event) => setSeed(event.target.value)}
                                disabled={busy}
                              />
                              <small>支持 0–9223372036854775807，按原始整数发送。</small>
                            </label>
                          </div>
                          <p className="registry-section-note">
                            采样会解析固定资产版本、检查模型绑定并运行初态稳定步骤。保存的是实际物理状态；缺失资产、无效模型或越界绑定会阻止采样。
                          </p>
                          <button className="button primary" disabled={busy}>
                            <Plus size={16} />
                            原生采样并保存组合实例
                          </button>
                        </form>
                      </>
                    ) : (
                      <>
                        {sampled?.version === resource.version_id && (
                          <div className="composed-feedback" role="status">
                            <p>已保存真实初态，seed {sampled.seed}</p>
                            <details>
                              <summary>本次原生采样证据</summary>
                              <pre>{pretty(sampled.evidence)}</pre>
                            </details>
                          </div>
                        )}
                        <form
                          className="composed-task-form"
                          onSubmit={(event) => {
                            event.preventDefault()
                            void run('正在恢复初态并执行任务', async () => {
                              if (!trialLimit) throw new Error('固定任务没有有效的控制步数限制')
                              const value = await api<Trial>('/composed-tasks/trials', {
                                method: 'POST',
                                body: pretty({
                                  instance: refOf(resource),
                                  max_steps: integer(steps, '本次控制步数', trialLimit),
                                  render,
                                }),
                              })
                              chooseTrial(value.id)
                              setPage(1)
                              setTick((current) => current + 1)
                              onChanged()
                              showNotice(
                                `${statusName(value.status)} / ${taskResultName(value)}${value.error ? `：${message(value.error)}` : ''}`,
                                value.status !== 'completed',
                              )
                            })
                          }}
                        >
                          <div className="registry-form">
                            <label>
                              本次控制步数
                              <input
                                required
                                type="number"
                                min={1}
                                max={trialLimit ?? limit}
                                step={1}
                                value={steps}
                                onChange={(event) => setSteps(event.target.value)}
                                disabled={busy || !trialLimit}
                              />
                              <small>固定任务上限 {trialLimit ?? '—'} 步；可使用少量步数检查恢复与控制。</small>
                            </label>
                            <div className="registry-checks">
                              <label>
                                <input
                                  type="checkbox"
                                  checked={render}
                                  onChange={(event) => setRender(event.target.checked)}
                                  disabled={busy}
                                />
                                保存真实场景首尾图像
                              </label>
                            </div>
                          </div>
                          <p className="registry-section-note">
                            每次执行都恢复本实例保存的物理初态，并再次核对资源、模型和运行身份。任务成功与执行状态会分别记录。
                          </p>
                          <button className="button primary" disabled={busy || !trialLimit}>
                            <Play size={16} />
                            恢复初态并试运行
                          </button>
                        </form>
                      </>
                    )}
                  </>
                )}
              </div>
            )}
            {operation && (
              <p className="composed-pending" role="status">
                <LoaderCircle size={16} className="spin" />
                {operation}… 请等待本次响应，避免重复提交。
              </p>
            )}
            <details>
              <summary>当前支持范围与执行限制</summary>
              <p>
                支持固定场景版本中的完整 Panda 机械臂、可移动物体与目标节点，通过已配置的关节、执行器和 TCP
                运行推物控制器。原生模型需满足服务端绑定与几何限制；成功判据来自任务版本。此流程不调用用户策略模型，不产生官方
                Benchmark 成绩。
              </p>
              {capabilities?.limitations && (
                <ul>
                  {capabilities.limitations.map((item, index) => (
                    <li key={index}>{item}</li>
                  ))}
                </ul>
              )}
              <pre>{pretty(capabilities || { status: capabilityError ? 'error' : 'loading' })}</pre>
            </details>
          </>
        )}
        {mode === 'history' && error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        {mode !== 'actions' && (
          <div id="composed-task-history" className="composed-history">
            <div className="composed-history-heading">
              <h4>组合任务试运行记录</h4>
              <button
                className="button secondary"
                disabled={busy || historyLoading}
                onClick={() => setTick((value) => value + 1)}
              >
                <RefreshCw size={14} />
                刷新记录
              </button>
            </div>
            <p className="registry-section-note">
              这里列出全部组合场景任务记录。重新打开记录可读回初态恢复、模型来源与轨迹证据；删除记录会释放其资源引用。
            </p>
            {historyError && (
              <p className="registry-error" role="alert">
                {historyError}
              </p>
            )}
            <div className="composed-history-layout">
              <div>
                {historyLoading ? (
                  <p role="status">正在加载记录…</p>
                ) : history?.items.length ? (
                  <div className="composed-trial-list">
                    {history.items.map((item) => (
                      <button
                        className="registry-item"
                        key={item.id}
                        aria-pressed={trialId === item.id}
                        disabled={busy}
                        onClick={() => chooseTrial(item.id)}
                      >
                        <div className="registry-item-title">
                          <strong>{statusName(item.status)}</strong>
                          <small>{date(item.created_at)}</small>
                        </div>
                        <code>{item.id}</code>
                        {item.instance && <small>实例版本 {item.instance.version_id}</small>}
                      </button>
                    ))}
                  </div>
                ) : (
                  !historyError && <p className="registry-section-note">暂无组合任务试运行记录。</p>
                )}
                <div className="registry-pagination">
                  <span>
                    第 {page} / {Math.max(1, Math.ceil((history?.total || 0) / 5))} 页，共 {history?.total || 0} 条
                  </span>
                  <div className="registry-actions">
                    <button
                      className="button secondary"
                      disabled={busy || historyLoading || page <= 1}
                      onClick={() => setPage((value) => value - 1)}
                    >
                      上一页
                    </button>
                    <button
                      className="button secondary"
                      disabled={busy || historyLoading || page * 5 >= (history?.total || 0)}
                      onClick={() => setPage((value) => value + 1)}
                    >
                      下一页
                    </button>
                  </div>
                </div>
              </div>
              <div>
                {trialLoading ? (
                  <p role="status">正在读回完整试运行报告…</p>
                ) : trialError ? (
                  <p className="registry-error" role="alert">
                    {trialError}
                  </p>
                ) : trial ? (
                  <>
                    <TrialReport trial={trial} />
                    <details className="composed-delete">
                      <summary>删除此试运行记录</summary>
                      <p>永久删除该报告与首尾图像并释放资源引用。任务和实例版本保留。</p>
                      <label>
                        输入记录 ID 确认
                        <input
                          value={confirmDelete}
                          onChange={(event) => setConfirmDelete(event.target.value)}
                          disabled={busy}
                          autoComplete="off"
                          placeholder={trial.id}
                        />
                      </label>
                      <button
                        className="button danger"
                        disabled={busy || trial.status === 'running' || confirmDelete !== trial.id}
                        onClick={() =>
                          void run('正在删除试运行记录', async () => {
                            await api(`/composed-tasks/trials/${encodeURIComponent(trial.id)}`, { method: 'DELETE' })
                            setTrialId('')
                            setTick((value) => value + 1)
                            onChanged()
                            showNotice('已删除组合任务试运行记录，任务与实例版本保留')
                          })
                        }
                      >
                        <Trash2 size={14} />
                        删除此记录
                      </button>
                    </details>
                  </>
                ) : (
                  <p className="registry-section-note">选择一条记录，查看执行状态、任务结果与完整报告。</p>
                )}
              </div>
            </div>
          </div>
        )}
      </div>
    </section>
  )
}
