import './resource-generation.css'
import { useEffect, useRef, useState } from 'react'
import { api } from '../../shared/api'
import { isSingleArmModel } from '../models/external-models'
import type { ModelOptionIdentity } from '../models/external-models'
import type { Reference, Resource } from './ResourceCenter'

type InstanceOption = {
  instance: Reference
  task: Reference
  name: string
  task_name: string
  seed_text: string
  max_steps: number
}
type Options = {
  models: ModelOptionIdentity[]
  instances: InstanceOption[]
  limits: { max_instances: number; max_steps: number }
  defaults: { instruction_text: string; policy_seed: number; max_steps: number }
}
type PlanRequest = {
  model_id: string
  instances: Reference[]
  instruction_text: string
  instruction_locale: string
  policy_seed: number
  max_steps: number
  max_wall_seconds: number
  capture: boolean
}
type Plan = {
  request: PlanRequest
  archived?: boolean
  batch_id?: string | null
  latest_batch_id?: string | null
  transfer_profile?: unknown
  id: string
  status: string
  reasons?: string[]
  conditions?: string[]
  planned_episodes: number
  comparison_scope: string
  official_benchmark_score: boolean
}
type PlanCheck = {
  id: string
  kind: 'resource_plan_check'
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'expired'
  plan_id?: string | null
  error?: string | null
  created_at: string
  finished_at?: string | null
}
const checking = (value: PlanCheck | null) => value?.status === 'queued' || value?.status === 'running'

function storedCheck(key: string) {
  try {
    return sessionStorage.getItem(key)
  } catch {
    return null
  }
}

function rememberCheck(key: string, id: string | null) {
  try {
    if (id === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, id)
  } catch {
    // The API lists pending checks for this resource even when browser storage is disabled.
  }
}

type Case = {
  case_id: string
  instance: Reference
  run_id?: string
  status: string
  outcome?: string
  success?: boolean
  error?: string
  attempts?: string[]
}
type Batch = {
  id: string
  status: string
  planned_tasks: number
  requested_tasks: number
  finished_tasks: number
  completed_tasks: number
  failed_tasks: number
  cancelled_tasks: number
  queued_tasks: number
  running_tasks: number
  success_rate: number | null
  results_complete: boolean
  cases: Case[]
}
type NativeResult = {
  resource_evaluation?: {
    renders?: {
      before_png_base64?: string
      after_png_base64?: string
      before_wrist_png_base64?: string
      after_wrist_png_base64?: string
    }
    [key: string]: unknown
  }
  [key: string]: unknown
}
type Props = {
  resource: Resource
  busy: boolean
  onBusy: (value: boolean) => void
  showNotice: (message: string, error?: boolean) => void
}
const views = [
  ['before_png_base64', '模型评测初始真实场景', '场景，初始'],
  ['after_png_base64', '模型评测结束真实场景', '场景，结束'],
  ['before_wrist_png_base64', '模型评测初始真实腕部视角', '腕部，初始'],
  ['after_wrist_png_base64', '模型评测结束真实腕部视角', '腕部，结束'],
] as const
const failure = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const active = (batch: Batch | null) =>
  !!batch &&
  (batch.queued_tasks + batch.running_tasks > 0 ||
    ['queued', 'running', 'starting', 'cancelling'].includes(batch.status))
const statusNames: Record<string, string> = {
  queued: '排队中',
  running: '运行中',
  succeeded: '执行完成',
  completed: '已完成',
  failed: '执行失败',
  cancelled: '已取消',
  interrupted: '已中断',
  pending: '未开始',
  expired: '排队超时',
  TASK_SUCCESS: '任务成功',
  TASK_FAILURE: '任务未成功',
  POLICY_ERROR: '策略异常',
  ENVIRONMENT_ERROR: '环境异常',
}

export default function ResourceEvaluationPanel({ resource, busy, onBusy, showNotice }: Props) {
  const [options, setOptions] = useState<Options | null>(null)
  const [selected, setSelected] = useState<string[]>([])
  const [modelId, setModelId] = useState('')
  const [instruction, setInstruction] = useState('Push the cube to the goal marker.')
  const [locale, setLocale] = useState('en')
  const [seed, setSeed] = useState(42)
  const [steps, setSteps] = useState(360)
  const [seconds, setSeconds] = useState(600)
  const [capture, setCapture] = useState(true)
  const [plan, setPlan] = useState<Plan | null>(null)
  const [check, setCheck] = useState<PlanCheck | null>(null)
  const [checkError, setCheckError] = useState('')
  const checkStorage = 'resource-plan-check:' + resource.version_id
  const [batch, setBatch] = useState<Batch | null>(null)
  const [result, setResult] = useState<NativeResult | null>(null)
  const [resultId, setResultId] = useState('')
  const [error, setError] = useState('')
  const [pollError, setPollError] = useState('')
  const [revision, setRevision] = useState(0)
  const [history, setHistory] = useState<Plan[]>([])
  const [historyRevision, setHistoryRevision] = useState(0)
  const [savedPlanId, setSavedPlanId] = useState('')
  const keys = useRef(new Map<string, string>())
  const current = options?.instances.find((item) => item.instance.version_id === resource.version_id)
  const available = current ? options!.instances.filter((item) => item.task.version_id === current.task.version_id) : []
  useEffect(() => {
    const controller = new AbortController()
    void api<Options>('/resource-evaluation/options', { signal: controller.signal })
      .then((value) => {
        if (controller.signal.aborted) return
        const models = value.models.filter(isSingleArmModel)
        setOptions({ ...value, models })
        setModelId(models[0]?.id || '')
        setInstruction(value.defaults.instruction_text)
        setSeed(value.defaults.policy_seed)
        const item = value.instances.find((item) => item.instance.version_id === resource.version_id)
        if (item) {
          setSelected([item.instance.version_id])
          setSteps(item.max_steps)
        }
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err))
      })
    return () => controller.abort()
  }, [resource.version_id])
  useEffect(() => {
    const controller = new AbortController()
    void api<{ items: Plan[] }>('/resource-evaluation/plans', { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted)
          setHistory(
            value.items.filter((item) => item.request.instances.some((ref) => ref.version_id === resource.version_id)),
          )
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(failure(err))
      })
    return () => controller.abort()
  }, [resource.version_id, historyRevision])
  useEffect(() => {
    const controller = new AbortController()
    setCheck(null)
    setCheckError('')
    void api<{ items: PlanCheck[] }>(
      '/resource-evaluation/plan-checks?version_id=' + encodeURIComponent(resource.version_id),
      { signal: controller.signal },
    )
      .then(({ items }) => {
        if (controller.signal.aborted) return
        const saved = storedCheck(checkStorage)
        const previous = items.find((item) => item.id === saved) || items.find(checking)
        if (previous) setCheck((current) => current || previous)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setCheckError(failure(err))
      })
    return () => controller.abort()
  }, [checkStorage, resource.version_id])
  const checkId = check?.id
  useEffect(() => {
    if (!checkId) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const value = await api<PlanCheck>('/resource-evaluation/plan-checks/' + encodeURIComponent(checkId), {
          signal: controller.signal,
        })
        if (controller.signal.aborted) return
        setCheck(value)
        setCheckError('')
        if (value.status === 'succeeded' && value.plan_id) {
          const saved = await api<Plan>('/resource-evaluation/plans/' + encodeURIComponent(value.plan_id), {
            signal: controller.signal,
          })
          const batchId = saved.batch_id || saved.latest_batch_id
          const restored = batchId
            ? await api<Batch>('/resource-evaluation/batches/' + encodeURIComponent(batchId), {
                signal: controller.signal,
              })
            : null
          if (controller.signal.aborted) return
          setPlan(saved)
          setBatch(restored)
          setSavedPlanId(saved.id)
          setSelected(saved.request.instances.map((ref) => ref.version_id))
          setModelId(saved.request.model_id)
          setInstruction(saved.request.instruction_text)
          setLocale(saved.request.instruction_locale)
          setSeed(saved.request.policy_seed)
          setSteps(saved.request.max_steps)
          setSeconds(saved.request.max_wall_seconds)
          setCapture(saved.request.capture)
          setHistoryRevision((current) => current + 1)
        } else if (checking(value)) {
          timer = setTimeout(() => void poll(), 1000)
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setCheckError(failure(err))
          timer = setTimeout(() => void poll(), 2500)
        }
      }
    }
    void poll()
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [checkId])
  const batchId = batch?.id,
    polling = active(batch)
  useEffect(() => {
    if (!batchId || !polling) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const value = await api<Batch>(`/resource-evaluation/batches/${encodeURIComponent(batchId)}`, {
          signal: controller.signal,
        })
        if (controller.signal.aborted) return
        setBatch(value)
        setPollError('')
        if (active(value)) timer = setTimeout(() => void poll(), 2500)
      } catch (err) {
        if (!controller.signal.aborted) setPollError(failure(err))
      }
    }
    timer = setTimeout(() => void poll(), 1500)
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [batchId, polling, revision])
  const post = async <T,>(path: string, body: unknown, headers?: Record<string, string>) => {
    const text = JSON.stringify(body),
      signature = path + text
    let key = keys.current.get(signature)
    if (!key) {
      key = crypto.randomUUID()
      keys.current.set(signature, key)
    }
    const value = await api<T>(path, { method: 'POST', headers: { ...headers, 'Idempotency-Key': key }, body: text })
    keys.current.delete(signature)
    return value
  }
  const act = async (action: () => Promise<void>) => {
    onBusy(true)
    setError('')
    try {
      await action()
    } catch (err) {
      setError(failure(err))
      showNotice(failure(err), true)
    } finally {
      onBusy(false)
    }
  }
  const loadPlan = async () => {
    const value = await api<Plan>(`/resource-evaluation/plans/${encodeURIComponent(savedPlanId.trim())}`)
    if (!value.request.instances.some((ref) => ref.version_id === resource.version_id))
      throw new Error('此计划不包含当前实例，请在对应实例中打开。')
    setCheck(null)
    rememberCheck(checkStorage, null)
    setPlan(value)
    setSelected(value.request.instances.map((ref) => ref.version_id))
    setModelId(value.request.model_id)
    setInstruction(value.request.instruction_text)
    setLocale(value.request.instruction_locale)
    setSeed(value.request.policy_seed)
    setSteps(value.request.max_steps)
    setSeconds(value.request.max_wall_seconds)
    setCapture(value.request.capture)
    setResult(null)
    setResultId('')
    const id = value.batch_id || value.latest_batch_id
    setBatch(id ? await api<Batch>(`/resource-evaluation/batches/${encodeURIComponent(id)}`) : null)
    setRevision((current) => current + 1)
  }
  const loadResult = async (id: string) => {
    setResult(null)
    setResultId(id)
    setResult(await api<NativeResult>(`/runs/${encodeURIComponent(id)}/artifacts/result.json`))
  }
  return (
    <section className="registry-panel resource-generation" aria-label="固定实例模型评测">
      <div className="registry-panel-header">
        <h3>固定实例的真实模型评测</h3>
        <span className="registry-chip">自定义迁移实验</span>
      </div>
      <div className="registry-panel-body">
        <p>
          恢复保存的物理初态，让已验证模型根据真实观测控制 Panda。这里记录自定义场景表现，不能作为官方 Benchmark 成绩。
        </p>
        <p className="registry-section-note">
          采用真实场景相机与腕部虚拟相机。首个推物模板固定夹爪；模型动作分块和控制周期会写入计划。仿真执行预算单独设置，模型加载沿用最长
          1800 秒的启动超时。
        </p>
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        {check && (
          <div role="status" aria-label="固定实例计划校验">
            <p>
              校验编号 <code>{check.id}</code> · {statusNames[check.status] || check.status}
            </p>
            {checking(check) && <p>校验进度已保存，可离开后再打开此实例。</p>}
            {check.error && <p className="registry-error">{check.error}</p>}
          </div>
        )}
        {checkError && (
          <p className="registry-error" role="alert">
            校验状态读取失败，{checkError}
          </p>
        )}
        <details>
          <summary>读取已保存的评测计划</summary>
          <div className="registry-form">
            <label>
              最近的评测计划
              <select
                aria-label="已保存的固定实例评测计划"
                value={savedPlanId}
                disabled={busy}
                onChange={(event) => setSavedPlanId(event.target.value)}
              >
                <option value="">选择当前实例的计划</option>
                {history.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.id} / {item.archived ? '已归档' : item.status}
                  </option>
                ))}
              </select>
            </label>
            <label>
              评测计划 ID
              <input
                value={savedPlanId}
                disabled={busy}
                onChange={(event) => setSavedPlanId(event.target.value)}
                placeholder="也可直接输入计划 ID"
              />
            </label>
          </div>
          <button
            className="button secondary"
            disabled={busy || !savedPlanId.trim()}
            onClick={() => void act(loadPlan)}
          >
            读取计划和执行进度
          </button>
        </details>
        {!options ? (
          <p role="status">正在读取模型与已采样实例…</p>
        ) : !current ? (
          <p>请先完成本机原生采样，再选择生成的实例版本。</p>
        ) : !options.models.length ? (
          <p>暂无可用于评测的 READY 模型。请在「模型评测」完成预训练模型的安装与验证。</p>
        ) : (
          <>
            <form
              onSubmit={(event) => {
                event.preventDefault()
                void act(async () => {
                  const value = await post<Plan | PlanCheck>(
                    '/resource-evaluation/plans',
                    {
                      model_id: modelId,
                      instances: available
                        .filter((item) => selected.includes(item.instance.version_id))
                        .map((item) => item.instance),
                      instruction_text: instruction,
                      instruction_locale: locale,
                      policy_seed: seed,
                      max_steps: steps,
                      capture,
                      max_wall_seconds: seconds,
                    },
                    { Prefer: 'respond-async' },
                  )
                  if ('kind' in value) {
                    setCheck(value)
                    rememberCheck(checkStorage, value.id)
                    setPlan(null)
                  } else {
                    setCheck(null)
                    setPlan(value)
                    setSavedPlanId(value.id)
                    setHistoryRevision((current) => current + 1)
                  }
                  setBatch(null)
                  setResult(null)
                  setResultId('')
                })
              }}
            >
              <fieldset disabled={busy || !!plan || checking(check)}>
                <legend>固定任务，{current.task_name}</legend>
                <div className="registry-form">
                  <label>
                    评测模型
                    <select
                      aria-label="固定实例评测模型"
                      value={modelId}
                      onChange={(event) => setModelId(event.target.value)}
                    >
                      {options.models.map((model) => (
                        <option key={model.id} value={model.id}>
                          {model.name || model.id}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label>
                    任务指令
                    <input
                      required
                      maxLength={500}
                      value={instruction}
                      onChange={(event) => setInstruction(event.target.value)}
                    />
                  </label>
                  <label>
                    指令语言
                    <select
                      aria-label="评测指令语言"
                      value={locale}
                      onChange={(event) => setLocale(event.target.value)}
                    >
                      <option value="en">英语</option>
                      <option value="zh">中文</option>
                      <option value="und">其他／未指定</option>
                    </select>
                  </label>
                  <label>
                    模型随机种子
                    <input
                      type="number"
                      required
                      min={0}
                      max={2147483647}
                      value={seed}
                      onChange={(event) => setSeed(Number(event.target.value))}
                    />
                  </label>
                  <label>
                    模型控制步数上限
                    <input
                      type="number"
                      required
                      min={1}
                      max={current.max_steps}
                      value={steps}
                      onChange={(event) => setSteps(Number(event.target.value))}
                    />
                  </label>
                  <label>
                    仿真执行上限（秒）
                    <input
                      type="number"
                      required
                      min={30}
                      max={7200}
                      value={seconds}
                      onChange={(event) => setSeconds(Number(event.target.value))}
                    />
                  </label>
                </div>
                <div className="resource-generation-options">
                  {available.map((item) => (
                    <label key={item.instance.version_id}>
                      <input
                        type="checkbox"
                        checked={selected.includes(item.instance.version_id)}
                        disabled={
                          !selected.includes(item.instance.version_id) &&
                          selected.length >= options.limits.max_instances
                        }
                        onChange={(event) =>
                          setSelected((value) =>
                            event.target.checked
                              ? [...value, item.instance.version_id]
                              : value.filter((id) => id !== item.instance.version_id),
                          )
                        }
                      />
                      <span>
                        {item.name}
                        <small>物理初态种子 {item.seed_text}</small>
                      </span>
                    </label>
                  ))}
                  <label>
                    <input type="checkbox" checked={capture} onChange={(event) => setCapture(event.target.checked)} />
                    保存真实首尾图像
                  </label>
                </div>
                <button type="submit" className="button secondary" disabled={!selected.length || !modelId}>
                  检查并冻结模型评测计划
                </button>
              </fieldset>
            </form>
            {plan && (
              <div className="resource-generation-result">
                <h4>评测计划，{plan.archived ? '已归档' : plan.status === 'READY' ? '可执行' : '被阻止'}</h4>
                <code>{plan.id}</code>
                <p>固定案例数：{plan.planned_episodes}，自定义场景，非官方成绩</p>
                {plan.conditions?.length ? (
                  <ul>
                    {plan.conditions.map((condition, index) => (
                      <li key={index}>{condition}</li>
                    ))}
                  </ul>
                ) : null}
                {plan.transfer_profile != null && (
                  <details>
                    <summary>冻结的模型与控制条件</summary>
                    <pre>{JSON.stringify(plan.transfer_profile, null, 2)}</pre>
                  </details>
                )}
                {plan.reasons?.map((reason, index) => (
                  <p className="registry-error" key={index}>
                    {reason}
                  </p>
                ))}
                <div className="registry-actions">
                  <button
                    className="button primary"
                    disabled={busy || plan.archived || plan.status !== 'READY' || !!batch}
                    onClick={() =>
                      void act(async () => {
                        setBatch(
                          await post<Batch>(`/resource-evaluation/plans/${encodeURIComponent(plan.id)}/execute`, {}),
                        )
                        showNotice('真实模型评测已提交')
                      })
                    }
                  >
                    启动真实模型评测
                  </button>
                  <button
                    className="button secondary"
                    disabled={busy || plan.archived || active(batch)}
                    onClick={() =>
                      void act(async () => {
                        await post(`/resource-evaluation/plans/${encodeURIComponent(plan.id)}/archive`, {})
                        setPlan({ ...plan, archived: true })
                        setHistoryRevision((value) => value + 1)
                        showNotice('评测计划已归档，已有结果继续保留')
                      })
                    }
                  >
                    归档评测计划
                  </button>
                  <button
                    className="button secondary"
                    disabled={busy || active(batch)}
                    onClick={() => {
                      setCheck(null)
                      rememberCheck(checkStorage, null)
                      setPlan(null)
                      setBatch(null)
                      setResult(null)
                      setSavedPlanId('')
                    }}
                  >
                    复制配置为新计划
                  </button>
                </div>
              </div>
            )}
          </>
        )}
        {batch && (
          <div className="resource-generation-result" aria-label="固定实例评测批次">
            <h4>案例执行进度</h4>
            <code>{batch.id}</code>
            <p>
              结束 {batch.finished_tasks} / {batch.planned_tasks}，排队 {batch.queued_tasks}，运行 {batch.running_tasks}
              ，异常 {batch.failed_tasks}，取消 {batch.cancelled_tasks}
            </p>
            <p>
              完整案例成功率：
              {batch.results_complete && typeof batch.success_rate === 'number'
                ? `${(batch.success_rate * 100).toFixed(1)}%`
                : '尚未取得完整结果'}
            </p>
            {pollError && (
              <p className="registry-error" role="alert">
                状态读取失败：{pollError}。作业可能仍在运行。
              </p>
            )}
            <div className="registry-actions">
              <button
                className="button secondary"
                disabled={busy}
                onClick={() =>
                  void act(async () => {
                    setBatch(await api<Batch>(`/resource-evaluation/batches/${encodeURIComponent(batch.id)}`))
                    setRevision((value) => value + 1)
                  })
                }
              >
                刷新评测状态
              </button>
              {active(batch) && (
                <button
                  className="button secondary"
                  disabled={busy}
                  onClick={() =>
                    void act(async () => {
                      setBatch(
                        await post<Batch>(`/resource-evaluation/batches/${encodeURIComponent(batch.id)}/cancel`, {}),
                      )
                    })
                  }
                >
                  停止本批评测
                </button>
              )}
              {plan &&
                !plan.archived &&
                !active(batch) &&
                batch.cases.some((item) => ['failed', 'cancelled', 'interrupted', 'pending'].includes(item.status)) && (
                  <button
                    className="button secondary"
                    disabled={busy}
                    onClick={() =>
                      void act(async () => {
                        setBatch(
                          await post<Batch>(`/resource-evaluation/plans/${encodeURIComponent(plan.id)}/resume`, {}),
                        )
                        setRevision((value) => value + 1)
                      })
                    }
                  >
                    恢复未完成案例
                  </button>
                )}
            </div>
            <div className="registry-table-wrap">
              <table className="registry-table">
                <thead>
                  <tr>
                    <th>实例版本</th>
                    <th>状态与结果</th>
                    <th>执行证据</th>
                  </tr>
                </thead>
                <tbody>
                  {batch.cases.map((item) => (
                    <tr key={item.case_id}>
                      <td>
                        <code>{item.instance.version_id}</code>
                      </td>
                      <td>
                        {statusNames[item.outcome || item.status] || item.outcome || item.status}
                        {item.error && <p>{item.error}</p>}
                        <small>尝试 {item.attempts?.length || (item.run_id ? 1 : 0)} 次</small>
                      </td>
                      <td>
                        {item.run_id && (
                          <button
                            className="text-button"
                            disabled={busy || ['queued', 'running'].includes(item.status)}
                            onClick={() => void act(() => loadResult(item.run_id!))}
                          >
                            查看真实执行证据
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="registry-section-note">
              正常执行但任务未成功的案例保留原结果。恢复只处理未完成或执行异常的案例，不减少原计划分母。
            </p>
          </div>
        )}
        {result && (
          <div className="resource-generation-result" aria-label="固定实例模型执行证据">
            <h4>真实执行证据</h4>
            <code>{resultId}</code>
            <div className="resource-evaluation-images">
              {views.map(([key, label, caption]) => {
                const value = result.resource_evaluation?.renders?.[key]
                return value ? (
                  <figure key={key}>
                    <img alt={label} src={`data:image/png;base64,${value}`} />
                    <figcaption>{caption}</figcaption>
                  </figure>
                ) : null
              })}
            </div>
            <details>
              <summary>观测、动作、执行条件与结果</summary>
              <pre>
                {JSON.stringify(
                  result,
                  (key, value) => (key.endsWith('_png_base64') ? '[图像已在上方显示]' : value),
                  2,
                )}
              </pre>
            </details>
            <a
              className="button secondary"
              href={`/api/runs/${encodeURIComponent(resultId)}/artifacts/result.json`}
              download
            >
              下载执行报告
            </a>
          </div>
        )}
        <p className="registry-section-note">
          离开此页后，执行记录仍保存在「运行记录」。查看结果时同时核对任务、模型、初态与实验条件。
        </p>
      </div>
    </section>
  )
}
