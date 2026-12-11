import { useEffect, useRef, useState } from 'react'
import { needsDataset, useSourceDatasets } from './source-datasets'
import InvalidDatasetNotice from '../data/InvalidDatasetNotice'
import { api } from '../../shared/api'
import { isGenerationPlanCheck, readCheckedPlan, type GenerationPlanCheck } from './plan-check'
import { catalogPath, catalogPending, useGenerationCatalog, type CatalogRefreshReceipt } from './generation-catalog'
import { useDataDraft } from '../data/data-workspace-state'
import { workspaceHref } from '../../shared/workspace-navigation'
import './GenerationBatchWorkbench.css'
import { shown } from '../../shared/display'

type Recipe = {
  id: string
  name: string
  benchmark_id: string
  task_id: string
  backend_id: string
  method: string
  robot_id: string | string[]
  dependencies_ready?: boolean
  recipe_target?: string
  dependency_reason?: string
  source_kind?: string
  source_episode_count?: number
}
type Catalog = {
  items: Recipe[]
  catalog_status: {
    state: string
    refreshing: boolean
    checked_at?: string | null
    cached?: boolean
    stale?: boolean
    declared_only?: boolean
    error?: string
    evidence_unavailable?: boolean
    explicit_refresh?: CatalogRefreshReceipt
  }
}
type Budget = {
  target: number
  candidates: number
  seconds: number
  steps: number
  seed: number
  capacity: number
  split: 'TRAIN' | 'DEV'
}
type Plan = {
  id: string
  sha256: string
  status: string
  reasons: string[]
  request: {
    recipe_id: string
    purpose: string
    target_episodes: number
    max_candidates: number
    max_wall_seconds: number
    max_bytes: number
  }
}
type Checked = { recipe_id: string; plan?: Plan; error?: string }
type Prepared = { signature: string; items: Checked[] }
type BatchBody = {
  name: string
  members: { kind: 'generation'; plan_id: string; expected_sha256: string }[]
  max_inflight: number | null
  max_elapsed_seconds: number
  max_dispatches: number
  max_reserved_output_bytes: number
}
type Group = { body: BatchBody; key: string; id?: string; attempted?: boolean; error?: string }
type Submission = { signature: string; groups: Group[] }
const fail = (error: unknown) => (error instanceof Error ? error.message : '请求失败')
const methods: Record<string, string> = {
  SCRIPT_PLANNER: '专家脚本／规划',
  POLICY_ROLLOUT: '专家策略',
  SOURCE_REPLAY: '示范回放',
  DEMO_AUGMENT: '原生示范扩增',
}
const mib = (bytes: number) => `${(bytes / 1024 ** 2).toFixed(1)} MiB`

function groupsFor(name: string, plans: Plan[]): Group[] {
  const groups: Group[] = []
  for (const plan of plans) {
    const seconds = plan.request.max_wall_seconds + 30
    let group = groups.at(-1)
    if (!group || group.body.members.length === 32 || group.body.max_elapsed_seconds + seconds > 604800) {
      group = {
        key: '',
        body: {
          name: `${name.trim()} / ${groups.length + 1}`,
          members: [],
          max_inflight: null,
          max_elapsed_seconds: 60,
          max_dispatches: 0,
          max_reserved_output_bytes: 0,
        },
      }
      groups.push(group)
    }
    group.body.members.push({ kind: 'generation', plan_id: plan.id, expected_sha256: plan.sha256 })
    group.body.max_elapsed_seconds += seconds
    group.body.max_dispatches++
    group.body.max_reserved_output_bytes += plan.request.max_bytes
  }
  return groups
}

export default function NativeValidationWorkbench({ refreshToken = 0 }: { refreshToken?: number }) {
  const catalog = useGenerationCatalog<Catalog>(refreshToken)
  const [selection, setSelection] = useDataDraft<string[]>('native-validation:selection', [])
  const [sources, setSources] = useDataDraft<Record<string, string>>('native-validation:sources', {})
  const [budget, setBudget] = useDataDraft<Budget>('native-validation:budget', {
    target: 1,
    candidates: 10,
    seconds: 1800,
    steps: 2000,
    seed: 42,
    capacity: 1024,
    split: 'TRAIN',
  })
  const [name, setName] = useDataDraft('native-validation:name', '原生能力验收')
  const [prepared, setPrepared] = useDataDraft<Prepared | null>('native-validation:prepared', null)
  const [submission, setSubmission] = useDataDraft<Submission | null>('native-validation:submission', null)
  const [benchmark, setBenchmark] = useState(''),
    [query, setQuery] = useState(''),
    [page, setPage] = useState(1)
  const [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  const [activeCheck, setActiveCheck] = useState<GenerationPlanCheck | null>(null)
  const pending = useRef<AbortController | null>(null)
  const signature = JSON.stringify({ selection, sources, budget, name })
  const currentSignature = useRef(signature)
  currentSignature.current = signature
  useEffect(
    () => () => {
      pending.current?.abort()
    },
    [],
  )
  useEffect(() => {
    pending.current?.abort()
    pending.current = null
    setBusy('')
    setError('')
  }, [signature])
  const recipes = catalog.data?.items || []
  const matches = recipes.filter(
    (item) =>
      (!benchmark || item.benchmark_id === benchmark) &&
      `${item.id} ${item.name} ${item.robot_id}`.toLowerCase().includes(query.toLowerCase()),
  )
  const pages = Math.max(1, Math.ceil(matches.length / 12)),
    visiblePage = Math.min(page, pages)
  const selected = new Set(selection)
  const datasets = useSourceDatasets(
    recipes.filter((item) => selected.has(item.id) && needsDataset(item)).map((item) => item.task_id),
    refreshToken,
  )
  const catalogStatus = catalog.data?.catalog_status
  const catalogError = catalog.error || catalogStatus?.error
  const refreshReceipt = catalogStatus?.explicit_refresh
  const partial = catalogStatus?.evidence_unavailable === true && !catalog.error
  const checking = catalog.loading || catalog.refreshing || !!(catalog.data && catalogPending(catalog.data))
  const missingCatalog = !recipes.length
  const checked = prepared?.signature === signature ? prepared.items : []
  const plans = checked.filter((item) => item.plan?.status === 'READY').map((item) => item.plan!)
  const configured =
    selection.length > 0 &&
    name.trim().length > 0 &&
    name.length <= 120 &&
    [budget.target, budget.candidates, budget.seconds, budget.steps, budget.seed].every(Number.isInteger) &&
    budget.target >= 1 &&
    budget.target <= 1000 &&
    budget.candidates >= budget.target &&
    budget.candidates <= 10000 &&
    budget.seconds >= 10 &&
    budget.seconds <= 86400 &&
    budget.steps >= 1 &&
    budget.steps <= 200000 &&
    budget.seed >= 0 &&
    budget.seed <= 2147483647 &&
    Number.isFinite(budget.capacity) &&
    budget.capacity >= 1 &&
    budget.capacity <= 8192
  const frozen = submission?.groups || []
  const locked = !!busy || frozen.length > 0
  const ready = configured && checked.length === selection.length && plans.length === selection.length
  const previewGroups = ready ? groupsFor(name, plans) : []
  const ambiguous = frozen.some((group) => group.attempted && !group.id)
  const sourceChoices = (recipe: Recipe) => datasets.items.filter((item) => item.task_id === recipe.task_id)
  const saveResults = (items: Checked[], sent: string) => setPrepared({ signature: sent, items: [...items] })
  const preflight = async () => {
    if (!configured || pending.current || frozen.length || missingCatalog) return
    const controller = new AbortController(),
      sent = signature,
      results: Checked[] = []
    pending.current = controller
    setBusy('preflight')
    setActiveCheck(null)
    setError('')
    saveResults(results, sent)
    try {
      for (const id of selection) {
        if (controller.signal.aborted || currentSignature.current !== sent) break
        const recipe = recipes.find((item) => item.id === id)
        let result: Checked = { recipe_id: id }
        if (!recipe) result.error = '当前目录中已不存在此配方'
        else {
          const needsSource = needsDataset(recipe),
            source = sourceChoices(recipe).find((item) => item.id === sources[id])
          const sourceCount = needsSource ? source?.accepted_episodes : recipe.source_episode_count
          if (needsSource && !source) result.error = '请选择同任务的有效源数据集'
          else if (needsSource && recipe.method === 'SOURCE_REPLAY' && (!sourceCount || budget.target > sourceCount))
            result.error = `回放源仅 ${sourceCount || 0} 条，无法满足 ${budget.target} 条目标`
          else {
            try {
              const request = {
                recipe_id: id,
                ...(recipe.recipe_target ? { recipe_target: recipe.recipe_target } : {}),
                purpose: 'NATIVE_VALIDATION',
                target_episodes: budget.target,
                max_candidates:
                  recipe.method === 'SOURCE_REPLAY' && sourceCount && sourceCount >= budget.target
                    ? Math.min(budget.candidates, sourceCount)
                    : budget.candidates,
                max_wall_seconds: budget.seconds,
                max_steps: budget.steps,
                seed: budget.seed,
                max_bytes: Math.round(budget.capacity * 1024 ** 2),
                split: source?.split || budget.split,
                ...(needsSource ? { source_dataset_id: source!.id } : {}),
              }
              const body = JSON.stringify(request)
              const checkpointKey = 'sim-platform:native-plan-check:' + id
              let saved: { id: string; body: string } | null = null
              try {
                saved = JSON.parse(sessionStorage.getItem(checkpointKey) || 'null')
              } catch {
                /* Optional tab storage. */
              }
              const value =
                saved?.body === body && /^gcheck-[a-f0-9]{64}$/.test(saved.id)
                  ? { id: saved.id, kind: 'generation_plan_check' as const, status: 'queued' as const }
                  : await api<Plan | GenerationPlanCheck>('/generation-plans', {
                      method: 'POST',
                      headers: { Prefer: 'respond-async' },
                      persistSubmission: true,
                      body,
                      signal: controller.signal,
                    })
              let plan: Plan
              if (isGenerationPlanCheck(value)) {
                setActiveCheck(value)
                try {
                  sessionStorage.setItem(checkpointKey, JSON.stringify({ id: value.id, body }))
                } catch {
                  /* Keep the current tab live. */
                }
                plan = await readCheckedPlan<Plan>(value.id, controller.signal, (c) => {
                  setActiveCheck(c)
                  if (c.status === 'failed' || c.status === 'expired') {
                    try {
                      sessionStorage.removeItem(checkpointKey)
                    } catch {
                      /* The original receipt stays readable. */
                    }
                  }
                })
                try {
                  sessionStorage.removeItem(checkpointKey)
                } catch {
                  /* The plan remains in the project. */
                }
              } else {
                plan = value
              }
              if (plan.request.recipe_id !== id || plan.request.purpose !== 'NATIVE_VALIDATION')
                throw new Error('服务返回的计划用途或配方与请求不一致')
              result = { recipe_id: id, plan }
            } catch (reason) {
              result.error = fail(reason)
            }
          }
        }
        if (controller.signal.aborted || currentSignature.current !== sent) break
        results.push(result)
        saveResults(results, sent)
      }
    } finally {
      if (pending.current === controller) {
        pending.current = null
        setBusy('')
      }
    }
  }
  const freeze = async () => {
    if (pending.current || !ready || (submission && submission.signature !== signature)) return
    const controller = new AbortController(),
      sent = signature
    pending.current = controller
    setBusy('freeze')
    setError('')
    const groups = (submission?.groups || groupsFor(name, plans)).map((group) => ({
      ...group,
      key: group.key || crypto.randomUUID(),
    }))
    const save = () => setSubmission({ signature: sent, groups: groups.map((group) => ({ ...group })) })
    save()
    try {
      for (const group of groups) {
        if (controller.signal.aborted || currentSignature.current !== sent) break
        if (group.id) continue
        const wasAttempted = !!group.attempted
        try {
          // After a lost create response, replay the same idempotent POST directly:
          // a new preview could reject the very plans claimed by that saved batch.
          if (!group.attempted) {
            const preview = await api<{ status: string; reasons: string[]; members: { reasons: string[] }[] }>(
              '/generation-batches/preview',
              { method: 'POST', body: JSON.stringify(group.body), signal: controller.signal },
            )
            if (controller.signal.aborted) break
            if (preview.status !== 'READY')
              throw new Error(
                [...preview.reasons, ...preview.members.flatMap((item) => item.reasons)].join('；') || '批次预检未通过',
              )
          }
          group.attempted = true
          group.error = undefined
          save()
          const batch = await api<{ id: string }>('/generation-batches', {
            method: 'POST',
            body: JSON.stringify(group.body),
            headers: { 'Idempotency-Key': group.key },
            signal: controller.signal,
          })
          if (controller.signal.aborted || currentSignature.current !== sent) break
          group.id = batch.id
          save()
        } catch (reason) {
          if (!controller.signal.aborted) {
            const status = reason && typeof reason === 'object' && 'status' in reason ? reason.status : undefined
            // A prior lost response remains uncertain even if its retry fails.
            const refused =
              !wasAttempted && typeof status === 'number' && status >= 400 && status < 500 && status !== 408
            if (refused) group.attempted = false
            group.error = fail(reason)
            save()
            setError(
              refused
                ? '批次创建已被拒绝。已保存的批次保留；可结束本轮并重新预检配置。'
                : '批次提交中断。已保存的批次保留；重试使用原计划和同一幂等键。',
            )
          }
          break
        }
      }
    } finally {
      if (pending.current === controller) {
        pending.current = null
        setBusy('')
      }
    }
  }
  const stop = () => {
    pending.current?.abort()
    pending.current = null
    setBusy('')
    setError('已停止发送后续请求；正在处理的服务请求可能已保存，请按原记录重试核对。')
  }
  const reset = () => {
    if (busy || ambiguous) return
    setPrepared(null)
    setSubmission(null)
    setError('')
  }
  return (
    <section className="section-panel generation-batch-workbench native-validation-workbench">
      <div className="section-heading">
        <div>
          <h2>批量原生验收</h2>
          <p>逐项冻结当前执行身份，再组合为待启动批次。每项均须原生成功、质检和官方 LeRobot v3 写入读回。</p>
        </div>
      </div>
      <div className="generation-body">
        <div className="generation-actions">
          <a className="text-button" href={workspaceHref('data', 'create')}>
            返回生成方式
          </a>
          <a className="text-button" href={workspaceHref('data', 'tasks', { kind: 'batch' })}>
            查看已保存批次
          </a>
          <button
            className="text-button"
            disabled={!!busy || checking}
            onClick={() => void catalog.refresh(catalogPath + '&refresh=true')}
          >
            刷新依赖检查
          </button>
        </div>
        {checking && <p role="status">正在检查原生目录…</p>}
        {!checking && refreshReceipt?.completed_at && (
          <p role="status">最近一次刷新于 {new Date(refreshReceipt.completed_at).toLocaleString('zh-CN')} 结束。</p>
        )}
        {catalogError && (
          <p role="alert" className="generation-error">
            {partial ? catalogError : `目录读取失败：${catalogError}`}
          </p>
        )}
        {catalogStatus?.declared_only ? (
          <p className="gb-note">当前仅显示配方定义，依赖和验收状态尚未检查；可以选择配方并执行实时预检。</p>
        ) : (
          !partial &&
          (catalogStatus?.cached || catalogStatus?.stale) && (
            <p className="gb-note">当前显示历史快照；冻结计划和实际启动时会重新核验依赖与身份。</p>
          )
        )}
        {datasets.error && (
          <p role="alert" className="generation-error">
            源数据集读取失败：{datasets.error}。
            <button className="text-button" onClick={() => void datasets.refresh()}>
              重读源数据集
            </button>
          </p>
        )}
        <section aria-label="验收配方选择">
          <InvalidDatasetNotice ids={datasets.invalidIds} />
          <h3>1. 配方与源示范</h3>
          <div className="gb-filters">
            <label>
              基准
              <select
                aria-label="验收基准"
                value={benchmark}
                onChange={(event) => {
                  setBenchmark(event.target.value)
                  setPage(1)
                }}
              >
                <option value="">全部基准</option>
                {[...new Set(recipes.map((item) => item.benchmark_id))].map((id) => (
                  <option key={id}>{id}</option>
                ))}
              </select>
            </label>
            <label>
              搜索配方
              <input
                aria-label="搜索验收配方"
                value={query}
                onChange={(event) => {
                  setQuery(event.target.value)
                  setPage(1)
                }}
              />
            </label>
          </div>
          <div className="generation-actions">
            <button
              className="button secondary"
              disabled={locked || !matches.length}
              onClick={() => setSelection([...new Set([...selection, ...matches.map((item) => item.id)])])}
            >
              选择全部筛选结果
            </button>
            <button className="text-button" disabled={locked || !selection.length} onClick={() => setSelection([])}>
              清空选择
            </button>
            <span role="status">
              目录 {recipes.length} 项，筛选 {matches.length} 项，已选 {selection.length} 项
            </span>
          </div>
          <p>选择包含尚未就绪的配方，预检会逐项列出缺项。回放保持源划分，候选数不超过源轨迹数，不计为新增独立示范。</p>
          <div className="gb-options">
            {matches.slice((visiblePage - 1) * 12, visiblePage * 12).map((recipe) => (
              <article className="gb-option" key={recipe.id}>
                <label className="gb-select">
                  <input
                    type="checkbox"
                    aria-label={`验收 ${recipe.id}`}
                    checked={selected.has(recipe.id)}
                    disabled={locked}
                    onChange={(event) =>
                      setSelection(
                        event.target.checked ? [...selection, recipe.id] : selection.filter((id) => id !== recipe.id),
                      )
                    }
                  />
                  {shown(recipe.name)}
                </label>
                <p>
                  {recipe.benchmark_id} / {methods[recipe.method] || recipe.method} / {recipe.backend_id}
                </p>
                <p>机器人：{Array.isArray(recipe.robot_id) ? recipe.robot_id.join('、') : recipe.robot_id}</p>
                <code>{recipe.id}</code>
                <p className={recipe.dependencies_ready ? '' : 'gb-reasons'}>
                  {recipe.dependencies_ready ? '依赖就绪，尚需本次原生验收' : recipe.dependency_reason || '依赖待检查'}
                </p>
                {selected.has(recipe.id) && needsDataset(recipe) && (
                  <label>
                    源数据集
                    <select
                      aria-label={`源数据集 ${recipe.id}`}
                      value={sources[recipe.id] || ''}
                      disabled={locked}
                      onChange={(event) => setSources({ ...sources, [recipe.id]: event.target.value })}
                    >
                      <option value="">选择同任务源示范</option>
                      {sourceChoices(recipe).map((source) => (
                        <option key={source.id} value={source.id}>
                          {source.id} / {source.split} / {source.accepted_episodes} 条
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {recipe.source_kind === 'official' && (
                  <p>
                    使用配方绑定的官方源示范
                    {recipe.source_episode_count !== undefined ? `（${recipe.source_episode_count} 条）` : ''}
                  </p>
                )}
              </article>
            ))}
          </div>
          <nav className="gb-pagination" aria-label="验收配方分页">
            <span>
              第 {visiblePage} / {pages} 页
            </span>
            <div className="generation-actions">
              <button className="text-button" disabled={visiblePage <= 1} onClick={() => setPage(visiblePage - 1)}>
                上一页配方
              </button>
              <button className="text-button" disabled={visiblePage >= pages} onClick={() => setPage(visiblePage + 1)}>
                下一页配方
              </button>
            </div>
          </nav>
        </section>
        <section aria-label="验收预算">
          <h3>2. 每项预算与预检</h3>
          <fieldset className="gb-budget-fields" disabled={locked}>
            <div className="gb-budget-grid">
              <label className="gb-wide">
                批次名称前缀
                <input
                  aria-label="验收名称"
                  maxLength={120}
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                />
              </label>
              {(
                [
                  { key: 'target', label: '每项成功目标', min: 1, max: 1000 },
                  { key: 'candidates', label: '每项候选上限', min: 1, max: 10000 },
                  { key: 'seconds', label: '每项时间上限（秒）', min: 10, max: 86400 },
                  { key: 'steps', label: '每条步数上限', min: 1, max: 200000 },
                  { key: 'seed', label: '初始种子', min: 0, max: 2147483647 },
                  { key: 'capacity', label: '每项输出上限（MiB）', min: 1, max: 8192 },
                ] as const
              ).map((field) => (
                <label key={field.key}>
                  {field.label}
                  <input
                    aria-label={field.label}
                    type="number"
                    min={field.min}
                    max={field.max}
                    value={budget[field.key]}
                    onChange={(event) => setBudget({ ...budget, [field.key]: Number(event.target.value) })}
                  />
                </label>
              ))}
              <label>
                无数据集源时的划分
                <select
                  aria-label="验收划分"
                  value={budget.split}
                  onChange={(event) => setBudget({ ...budget, split: event.target.value as Budget['split'] })}
                >
                  <option value="TRAIN">TRAIN</option>
                  <option value="DEV">DEV</option>
                </select>
              </label>
            </div>
          </fieldset>
          <p>
            默认目标为每项 1 条有效成功轨迹；目标未达到会保留实际数量和异常。各批次最多 32 项、在途上限
            1，总时间含收尾余量；不同批次之间的运行安排仍需核对本机资源。
          </p>
          {!configured && selection.length > 0 && (
            <p role="alert" className="generation-error">
              请检查预算范围、整数参数、名称和候选数不低于目标数。
            </p>
          )}
          <button
            className="button secondary"
            disabled={!configured || locked || missingCatalog}
            onClick={() => void preflight()}
          >
            预检并冻结所选计划
          </button>
          {prepared && prepared.signature !== signature && (
            <p role="status">配置已变化，旧预检结果失效，请重新预检。</p>
          )}
          {checked.length > 0 && (
            <>
              <p role="status">
                已检查 {checked.length} / {selection.length} 项，就绪 {plans.length}，未就绪{' '}
                {checked.length - plans.length}
              </p>
              <details open={!ready}>
                <summary>逐项预检结果</summary>
                <ul className="nv-results">
                  {checked.map((item) => (
                    <li key={item.recipe_id}>
                      <code>{item.recipe_id}</code>：
                      {item.error ||
                        (item.plan?.status === 'READY' ? '计划已冻结' : item.plan?.reasons.join('；') || '预检未通过')}
                      {item.plan && <small> / {item.plan.id}</small>}
                    </li>
                  ))}
                </ul>
              </details>
            </>
          )}
        </section>
        <section aria-label="冻结验收批次">
          <h3>3. 核对并保存批次</h3>
          {ready && (
            <p>
              所选 {plans.length} 项全部就绪，分为 {previewGroups.length} 批；首次输出总预留{' '}
              {mib(plans.reduce((sum, plan) => sum + plan.request.max_bytes, 0))}。
            </p>
          )}
          <ol className="nv-results">
            {(frozen.length ? frozen : previewGroups).map((group, index) => (
              <li key={index}>
                <strong>{shown(group.body.name)}</strong> / {group.body.members.length} 项，时间{' '}
                {group.body.max_elapsed_seconds} 秒，输出 {mib(group.body.max_reserved_output_bytes)}
                {group.id ? (
                  <p>
                    <a
                      href={workspaceHref('data', 'tasks', {
                        kind: 'batch',
                        batch_id: group.id,
                        return_to: workspaceHref('data', 'create', { method: 'validation' }),
                      })}
                    >
                      查看与启动批次 {group.id}
                    </a>
                  </p>
                ) : (
                  <p>{group.attempted ? '提交结果待核对，请用原幂等键重试' : '尚未保存'}</p>
                )}
                {group.error && (
                  <p role="alert" className="generation-error">
                    {group.error}
                  </p>
                )}
              </li>
            ))}
          </ol>
          <div className="generation-actions">
            <button
              className="button"
              disabled={!ready || !!busy || (!!frozen.length && frozen.every((group) => group.id))}
              onClick={() => void freeze()}
            >
              {frozen.length ? '继续核对并保存剩余批次' : '核对并保存全部批次'}
            </button>
            {!!frozen.length && (
              <button className="text-button" disabled={!!busy || ambiguous} onClick={reset}>
                结束本轮，配置下一轮
              </button>
            )}
            {busy && (
              <button className="text-button" onClick={stop}>
                停止后续请求
              </button>
            )}
          </div>
          {busy && (
            <p role="status">
              {busy === 'preflight'
                ? activeCheck
                  ? `校验编号 ${activeCheck.id} · ${activeCheck.status === 'queued' ? '已排队' : '正在逐项核验'}`
                  : '正在逐项预检…'
                : '正在核对并保存批次…'}
            </p>
          )}
          {error && (
            <p role="alert" className="generation-error">
              {error}
            </p>
          )}
          <p className="gb-note">
            保存后尚未启动。进入各批次详情安排执行，再从子作业登记官方导出读回证据。草稿、已返回计划和提交重试键在本次页面会话内保留；刷新整个网页后可从批次历史找回服务端已保存记录。
          </p>
        </section>
      </div>
    </section>
  )
}
