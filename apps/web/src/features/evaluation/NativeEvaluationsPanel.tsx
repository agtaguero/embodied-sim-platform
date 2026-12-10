import { useEffect, useRef, useState } from 'react'
import { ArrowLeft } from 'lucide-react'
import DeleteEvaluationDialog, { DeletedEvaluationNotice } from './DeleteEvaluationDialog'
import { EvaluationWarmup, useEvaluationWarmups } from './EvaluationWarmup'
import { api } from '../../shared/api'
import type { NativeEvaluationResult } from '../../shared/native-results'
import { workspaceHref } from '../../shared/workspace-navigation'
import { comparisonSourceForView } from './protocol-comparison-state'
import { protocolInfo } from './protocol-plan-status'
import './NativeEvaluationsPanel.css'
import { shown, nativeStatusNames as names, executionPhase } from '../../shared/display'

type Benchmark = 'libero' | 'robodojo' | 'maniskill' | 'simpler' | 'robotwin' | 'robocasa'
const benchmarks = {
  libero: {
    label: 'LIBERO',
    eyebrow: 'Panda，双相机与本体状态，四套件 40×50',
    protocols: ['libero-vla-default.v1'],
    instructions: '选择 LIBERO 四套件 40×50 方案，并按 checkpoint 支持的套件选择任务范围。',
    disclosure:
      '默认四套件40任务，每任务50回合，共2,000例；保存初态0–49、两路256×256相机、10步零位移/夹爪−1预热。步数上限依次为220/280/300/520，成功即停止。全局/策略seed=7、环境seed=0，每套件独立重置；套件间可并行，内部串行。重试从所选套件首例开始。OFT和GR00T仅匹配LIBERO-10；π0.5支持默认四套件。完整成绩按四套件等权平均。',
  },
  robocasa: {
    label: 'RoboCasa',
    eyebrow: 'π0.5 / PandaOmron，原始 evaluator',
    protocols: ['robocasa-pretrain-default.v4'],
    instructions: '选择 RoboCasa pretrain 方案和已验证模型。',
    disclosure:
      '默认 seed 7，50 个任务各 50 回合，共 2,500 回合。同一模型、划分和 seed 内，任务和回合按原生顺序串行；独立调用可并行。π0.5 策略随机流跨任务连续。分组报告成功率，总分按 50 个任务等权平均。',
  },
  robotwin: {
    label: 'RoboTwin',
    eyebrow: 'π0.5 / Aloha-AgileX 双臂，原生串行 evaluator',
    protocols: ['robotwin-serial-native.v4'],
    instructions: '选择 RoboTwin Easy / Hard v4 方案及任务、条件和次数。',
    disclosure:
      '任务与档位间可并行，每个配置内串行。官方参考为50任务×100次×clean/randomized，共10,000例。原生 evaluator 负责筛选种子、场景、动作和统计。自定义次数也会改变原生指令生成数量，不能视为100次评测的简单前缀。中断重试从该配置首例和初始策略RNG重新运行；旧尝试保留。执行进度与案例证据见具体任务；完成运行不代表官方成绩可比。',
  },
  robodojo: {
    label: 'RoboDojo',
    eyebrow: 'arx_x5 双臂，Pi05',
    protocols: ['robodojo-simulation42.v2'],
    instructions: '选择一个检查点，使用同一组权重评测三个布局种子。',
    disclosure:
      '42 个基础任务、54 个配置，布局与策略采样种子为 0、1、2，每模型 6,300 回合。配置与种子间可并行，同一配置与种子内串行。',
  },
  maniskill: {
    label: 'ManiSkill',
    eyebrow: '原生 RGB，七个官方任务，每任务 100 回合',
    protocols: ['maniskill-visual-default.v1', 'maniskill-ppo-readme-example.v1', 'maniskill-ppo-checkpoints.v1'],
    instructions: '选择七任务视觉方案和已安装的兼容模型。PPO 示例与固定权重方案可单独选择。',
    disclosure:
      '任务间可并行，每个任务内部串行。主指标为回合内曾成功，同时记录回合结束成功和原生回报。完整 700 回合后计算平台七任务均值。',
  },
  simpler: {
    label: 'Simpler',
    eyebrow: 'Visual Matching / Google Robot / WidowX',
    protocols: ['simpler-visual-matching.v1', 'simpler-octo-bridge.v1'],
    instructions: '默认方案选择待评模型，按模型支持的机器人执行。旧版 Octo Bridge 方案使用已冻结的权重。',
    disclosure:
      '每模型 2,880 回合。Google Robot 2,592 回合，WidowX 288 回合。不同任务、配置及策略种子可并行，同一配置与种子内按原生顺序串行。两种机器人分别报告。',
  },
}
const encode = encodeURIComponent
const pageSize = 25
const errorText = (error: unknown) => (error instanceof Error ? error.message : '请求失败，请重试')
const validationStages: Record<string, string> = {
  queued: '等待计算资源',
  installation_identity: '核验权重、源码与环境',
  native_observation: '采集原生相机与状态',
  checkpoint_forward: '执行真实模型前向',
}
type Page<T> = { items: T[]; total: number }
type Preview = { preparation_id?: string; requested_cases: number; classification: string; streams?: Stream[] }
type Check = {
  kind: 'native_preflight_check'
  id: string
  revision: number
  status: string
  error: string | null
  request: { plan_id: string; name?: string; model_id?: string; asset_component?: string }
  preview?: Preview
}
const checkPending = (row: Check) =>
  !['SUCCEEDED', 'FAILED', 'EXPIRED', 'CANCELLED', 'RECOVERY_REQUIRED'].includes(row.status)
type Stream = {
  stream_id: string
  configuration_id: string
  robot?: string
  task_id?: string
  eval_seed: number
  requested_cases: number
  native_cases: number
  max_steps: number
  task_ids?: string[]
  episodes_per_task?: number
  use_mp?: boolean
  num_procs?: number
  status: string
  phase: string
  run_id: string | null
  evaluated_cases: number
  successes: number
  task_failures: number
  metrics?: Record<string, number>
  execution_errors?: number
  can_execute: boolean
  can_resume: boolean
  can_cancel: boolean
  error: string | null
}
type DojoMetrics = { success_rate: number; progress_score: number }
type Execution = {
  max_wall_seconds?: number
  scores?: {
    success_rate: { mean: number; std: number }
    progress_score: { mean: number; std: number }
    dimensions: Record<
      string,
      { success_rate: { mean: number; std: number }; progress_score: { mean: number; std: number } }
    >
    seeds: Record<string, DojoMetrics & { dimensions: Record<string, DojoMetrics> }>
  } | null
  id: string
  model_id?: string
  checkpoint_id?: string
  protocol_id: string
  name: string
  plan_id: string
  created_at: string
  classification: string
  requested_cases: number
  protocol_expected_cases: number
  streams: Stream[]
  active_streams: number
  results_complete: boolean
  robot_scores?: Record<
    string,
    { complete: boolean; tasks: Record<string, { mean_success: number | null; seeds: Record<string, number> }> }
  >
  default_score_complete?: boolean
  metrics?: Record<string, number>
  deleted?: boolean
  deviations: unknown[]
}
type Options = {
  plans: Page<{ id: string; name: string; protocol_id: string; archived: boolean }>
  models?: {
    deferred?: boolean
    error?: string
    items: {
      id: string | null
      name: string
      status: string
      weights_sha256?: string | null
      other_ready_ids?: string[]
      validation_stage?: string
      error?: string | null
      algorithm?: string
      robots?: string[]
      tasks?: string[]
      supported_suites?: string[]
      warmup_idle_seconds?: number
    }[]
  }
}
const hasValidatingModels = (data: Options) => !!data.models?.items.some((row) => row.status === 'VALIDATING')
type Attempt = {
  run_id: string
  status: string
  created_at: string
  error: string | null
  run_deleted: boolean
  warmup_timing?: { selection_to_action_ms: number; click_to_action_ms: number; clock_error_ms: number }
}
const metric = (value: number | undefined, precision = 1) =>
  value === undefined ? '尚无结果' : `${(value * 100).toFixed(precision)}%`

export function NativeExecutionProgress({
  execution,
  seedLabel = 'seed',
}: {
  execution: Pick<Execution, 'streams' | 'requested_cases'>
  seedLabel?: string
}) {
  const counts = new Map<string, number>()
  let recordedCases = 0
  for (const row of execution.streams) {
    const status = row.phase === 'cleaning_up' ? 'cleaning_up' : row.status === 'pending' ? 'ready' : row.status
    counts.set(status, (counts.get(status) || 0) + 1)
    recordedCases += row.evaluated_cases
  }
  const completed = counts.get('succeeded') || 0
  const active = execution.streams.filter((row) => row.status === 'running' || row.phase === 'cleaning_up')
  return (
    <section className="native-eval-progress" aria-label="评测执行进度" aria-live="polite">
      <div className="native-eval-heading">
        <strong>
          配置完成 {completed} / {execution.streams.length}
        </strong>
        <span>
          已记录案例 {recordedCases} / {execution.requested_cases}
        </span>
      </div>
      {execution.streams.length > 0 && (
        <progress aria-label="已完成配置" value={completed} max={execution.streams.length} />
      )}
      <ul>
        {Array.from(counts, ([status, count]) => (
          <li key={status}>
            {names[status] || status} <strong>{count}</strong>
          </li>
        ))}
      </ul>
      {active.length > 0 && (
        <p>
          当前配置：
          {active
            .map((row) => `${row.configuration_id} / ${seedLabel} ${row.eval_seed} / ${executionPhase(row)}`)
            .join('；')}
        </p>
      )}
      <p className="native-eval-progress-note">
        仅统计各配置的当前尝试；配置完成不等于任务成功。案例数以已发布结果为准，原生调用进行时可能尚未更新。
      </p>
    </section>
  )
}

export function NativeEvidence({
  result,
  path,
  protocolId,
}: {
  result: NativeEvaluationResult
  path: string
  protocolId?: string
}) {
  const [caseOffset, setCaseOffset] = useState(0)
  useEffect(() => setCaseOffset(0), [path])
  if ('completed_cases' in result && result.cases.length === 0 && result.status !== 'completed')
    return (
      <>
        <p>
          原生结果：{names[result.status] || result.status}，完整回合 {result.completed_cases}，执行异常{' '}
          {result.execution_errors} 次
        </p>
        <p className="native-eval-note">此次尚未产出完整原生案例结果或录像，暂无成功率。执行异常不计入任务失败。</p>
        {'stop_reason' in result && result.stop_reason && <p className="alert error">{result.stop_reason}</p>}
      </>
    )
  if ('benchmark_id' in result && result.benchmark_id === 'libero')
    return (
      <>
        <p>
          原生结果：{names[result.status] || result.status}，完整回合 {result.completed_cases}，执行异常{' '}
          {result.execution_errors} 次
        </p>
        <p>选定案例成功率：{metric(result.metrics.success)}</p>
        <p className="native-eval-note">
          {result.metric_scope === 'selected_suite_tasks'
            ? '按已确认 VLA 协议串行执行，成功立即停止，预热不计评分步。'
            : '此历史记录沿用原始 metric：成功后的并行环境可能继续运行，尾批额外环境不参与计分。'}
          以下套件均仅统计本次选定任务，不代表完整套件或可比官方成绩；执行异常不计入任务失败。
        </p>
        {result.suites.map((row) => (
          <p key={row.suite}>
            {row.suite}，选定 {row.task_ids.length} 任务，任务成功率均值{' '}
            {metric(row.success_rates.reduce((sum, value) => sum + value, 0) / row.success_rates.length)}
          </p>
        ))}
        {result.cases.some((row) => row.video) && !result.video_decode_verified && (
          <p>案例录像已登记；此结果未登记完整解码验证。</p>
        )}
        <Pagination offset={caseOffset} total={result.cases.length} loading={false} onChange={setCaseOffset} />
        {result.cases.slice(caseOffset, caseOffset + pageSize).map((row) => (
          <article className="native-eval-case" key={row.case_id}>
            <h4>
              {row.task_id}，初态 {row.episode_index} / {row.success ? '任务成功' : '任务失败'}
            </h4>
            <p>
              {row.suite}，评分步数 {row.steps}
              {row.first_success_step !== null && `，首次成功步 ${row.first_success_step}`}
            </p>
            <details>
              <summary>保存初态摘要</summary>
              <code>{row.initial_state_sha256}</code>
            </details>
            {row.video ? (
              <div className="native-eval-videos">
                <figure>
                  <video controls preload="none" src={`/api${path}/cases/${encode(row.case_id)}/videos/agentview`} />
                  <figcaption>
                    原生 agentview / {result.metric_scope === 'selected_suite_tasks' ? '256×256' : '128×128'} / 20 fps
                    {row.media?.partial ? '，不完整录像' : ''}
                  </figcaption>
                </figure>
              </div>
            ) : (
              <p>
                此案例无可读录像。
                {row.media?.error || (row.media?.status === 'error' ? '录制失败，案例原生结果单独保留。' : '')}
              </p>
            )}
          </article>
        ))}
      </>
    )
  if ('benchmark_id' in result && result.benchmark_id === 'robocasa')
    return (
      <>
        <p>
          原生结果：{names[result.status] || result.status}，完整回合 {result.completed_cases}，执行异常{' '}
          {result.execution_errors} 次
        </p>
        <p>原生成功率：{metric(result.metrics.success)}</p>
        {result.task_success && (
          <details>
            <summary>逐任务成功率</summary>
            {Object.entries(result.task_success).map(([task, rate]) => (
              <p key={task}>
                {task} / {metric(rate)}
              </p>
            ))}
          </details>
        )}
        <p className="native-eval-note">
          统计来自原始 evaluator 的 stats.json
          与逐任务、逐回合录像；执行异常不计入任务失败。重试重新运行整个任务序列，旧尝试不合并计分。
        </p>
        {result.stop_reason && <p className="alert error">{result.stop_reason}</p>}
        {result.cases.length > 0 && !result.video_decode_verified && <p>案例录像已登记；此结果未登记完整解码验证。</p>}
        <Pagination offset={caseOffset} total={result.cases.length} loading={false} onChange={setCaseOffset} />
        {result.cases.slice(caseOffset, caseOffset + pageSize).map((row) => (
          <article className="native-eval-case" key={row.case_id}>
            <h4>
              {row.task_id}，回合 {row.episode_index + 1} / {row.success ? '任务成功' : '任务失败'}
            </h4>
            <p>原生场景划分：{row.split}</p>
            <div className="native-eval-videos">
              <figure>
                <video controls preload="none" src={`/api${path}/cases/${encode(row.case_id)}/videos/agentview_left`} />
                <figcaption>原始 evaluator 左侧相机录像（agentview_left / 20 fps）</figcaption>
              </figure>
            </div>
          </article>
        ))}
      </>
    )
  if ('benchmark_id' in result && result.benchmark_id === 'robotwin')
    return (
      <>
        <p>
          原生结果：{names[result.status] || result.status}，完整回合 {result.completed_cases}，执行异常{' '}
          {result.execution_errors} 次
        </p>
        <p>
          原生成功率：{metric(result.metrics.success)}，原生排除的策略尝试 {result.excluded_rollouts || 0} 次
        </p>
        <p className="native-eval-note">
          采用原生成功判定与episode索引。零返回动作异常按上游规则排除；已返回动作后的原生rollout异常按上游规则计失败。未完成调用不提供汇总成绩。
        </p>
        {result.stop_reason && <p className="alert error">{result.stop_reason}</p>}
        {result.cases.length > 0 && !result.video_decode_verified && <p>案例录像已登记；此结果未登记完整解码验证。</p>}
        {result.cases.map((row) => (
          <article className="native-eval-case" key={row.case_id}>
            <h4>
              案例 {row.episode_index + 1} / {row.success ? '任务成功' : '任务失败'}
            </h4>
            <p>
              原生 seed {row.seed}，原生动作计数 {row.native_action_counter} / {row.native_step_limit}
            </p>
            <p>{row.instruction}</p>
            <div className="native-eval-videos">
              <figure>
                <video controls preload="none" src={`/api${path}/cases/${encode(row.case_id)}/videos/head_camera`} />
                <figcaption>原生头部相机录像（head_camera / 10 fps）</figcaption>
              </figure>
            </div>
          </article>
        ))}
      </>
    )
  if ('benchmark_id' in result)
    return (
      <>
        <p>
          原生结果：{names[result.status] || result.status}，完整回合 {result.completed_cases}，执行异常{' '}
          {result.execution_errors} 次
        </p>
        <p>原生成功率：{metric(result.metrics.success)}</p>
        <p className="native-eval-note">
          成功采用原生 evaluator 最后一步的 done。统计仅覆盖本任务、checkpoint 和策略 RNG
          的当前调用；执行异常不计入任务失败。
        </p>
        {result.stop_reason && <p className="alert error">{result.stop_reason}</p>}
        {result.cases.length > 0 && !result.video_decode_verified && <p>案例录像已登记；此结果未登记完整解码验证。</p>}
        {result.cases.length === 0 && <p>此次尚未产出完整原生案例结果或录像。</p>}
        {result.cases.map((row) => (
          <article className="native-eval-case" key={row.case_id}>
            <h4>
              案例 {row.episode_index + 1} / {row.success ? '任务成功' : '任务失败'}
            </h4>
            <p>
              {row.object_xy ? `物体初始 XY (${row.object_xy.join(', ')})` : `原生 episode ID ${row.native_episode_id}`}
            </p>
            <div className="native-eval-videos">
              <figure>
                <video
                  controls
                  preload="none"
                  src={`/api${path}/cases/${encode(row.case_id)}/videos/${encode(row.camera || '3rd_view_camera')}`}
                />
                <figcaption>原生 RGB / {row.camera || '3rd_view_camera'}</figcaption>
              </figure>
            </div>
          </article>
        ))}
      </>
    )
  if ('completed_cases' in result)
    return (
      <>
        <p>
          原生结果：{names[result.status] || result.status}，完整回合 {result.completed_cases}，执行异常{' '}
          {result.execution_errors} 次
        </p>
        <p>
          回合内曾成功（success_once）：{metric(result.metrics.success_once)}，回合结束成功（success_at_end）：
          {metric(result.metrics.success_at_end)}
        </p>
        <p className="native-eval-note">
          原生流程持续到回合上限，成功后不会提前终止。两个成功指标分别统计，执行异常不计入任务失败。
        </p>
        {result.stop_reason && <p className="alert error">{result.stop_reason}</p>}
        {result.cases.length > 0 && !result.video_decode_verified && <p>案例录像已登记；此结果未登记完整解码验证。</p>}
        {result.cases.length === 0 && <p>此次尚未产出完整原生案例结果或录像。</p>}
        {result.cases.map((row) => (
          <article className="native-eval-case" key={row.case_id}>
            <h4>案例 {row.episode_index + 1}</h4>
            <p>
              原生 episode seed {row.native_episode_seed} / {row.steps} 步，回报 {row.return}
            </p>
            <p>
              回合内曾成功：{row.success_once ? '是' : '否'}，回合结束成功：{row.success_at_end ? '是' : '否'}
            </p>
            <div className="native-eval-videos">
              <figure>
                <video controls preload="none" src={`/api${path}/cases/${encode(row.case_id)}/videos/native_render`} />
                <figcaption>{protocolInfo(protocolId || '').recordingLabel ?? '原生录像'}</figcaption>
              </figure>
            </div>
          </article>
        ))}
      </>
    )
  return (
    <>
      <p>
        原生结果：{names[result.status] || result.status}，执行异常 {result.execution_errors.count}次（与任务失败分开）
      </p>
      {result.cases.some((row) => Object.keys(row.videos).length > 0) && !result.video_decode_validated && (
        <p className="native-eval-note">录像已按案例登记；此结果未登记完整解码验证。</p>
      )}
      {result.cases.length === 0 && <p>此次尚未产出原生案例结果或录像。</p>}
      {result.execution_errors.examples.length > 0 && (
        <details>
          <summary>查看执行异常详情</summary>
          {result.execution_errors.examples.map((text, i) => (
            <p className="alert error" key={i}>
              {text}
            </p>
          ))}
        </details>
      )}
      {result.cases.map((row) => (
        <article className="native-eval-case" key={row.case_id}>
          <h4>
            案例 {row.episode_index + 1} / {row.success ? '任务成功' : '任务失败'}
          </h4>
          <p>
            原生布局索引 {row.layout_id}，原生得分 {row.score}
          </p>
          <div className="native-eval-videos">
            {Object.keys(row.videos).map((camera) => (
              <figure key={camera}>
                <video
                  controls
                  preload="none"
                  src={`/api${path}/cases/${encode(row.case_id)}/videos/${encode(camera)}`}
                />
                <figcaption>{camera}</figcaption>
              </figure>
            ))}
          </div>
          {row.missing_cameras.length > 0 && <p>缺少录像：{row.missing_cameras.join('、')}</p>}
        </article>
      ))}
    </>
  )
}

const hasActiveStreams = (execution: Execution) =>
  execution.streams.some((row) => row.can_cancel || row.status === 'cleaning_up')
const taskState = (row: Pick<Execution, 'active_streams' | 'results_complete'>) =>
  row.active_streams > 0
    ? { label: '执行中', tone: 'status-running' }
    : row.results_complete
      ? { label: '执行完成', tone: 'status-succeeded' }
      : { label: '未完成', tone: 'status-queued' }
const hasActiveExecutions = (page: Page<Omit<Execution, 'streams'>>) => page.items.some((row) => row.active_streams > 0)

type LogTail = {
  run_id: string
  channel: string
  available: boolean
  size_bytes: number
  tail_bytes: number
  truncated: boolean
  text: string
}

export function NativeAttemptLogs({
  path,
  active,
  polling,
  revision,
  policy,
  initiallyOpen = false,
}: {
  path: string
  active: boolean
  polling: boolean
  revision: string
  policy: boolean
  initiallyOpen?: boolean
}) {
  const [open, setOpen] = useState(initiallyOpen)
  const [channel, setChannel] = useState('native')
  const log = useResource<LogTail>(`${path}/logs?channel=${channel}`, active && open, revision, polling)
  return (
    <div className="native-eval-log-panel">
      <button className="button secondary" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        {open ? '收起原生日志' : '查看原生日志'}
      </button>
      {open && (
        <>
          <div className="native-eval-actions" aria-label="日志通道">
            <button
              className="button secondary"
              aria-pressed={channel === 'native'}
              onClick={() => setChannel('native')}
            >
              模拟器日志
            </button>
            {policy && (
              <button
                className="button secondary"
                aria-pressed={channel === 'policy'}
                onClick={() => setChannel('policy')}
              >
                策略日志
              </button>
            )}
          </div>
          <p className="native-eval-note">
            按需显示本次尝试日志末尾，最多64 KiB。运行中自动更新；日志不用于成功判定或计分。
          </p>
          {log.loading && !log.data && <p role="status">正在读取日志…</p>}
          {log.error && (
            <p role="alert" className="alert error">
              {log.error}
            </p>
          )}
          {log.data &&
            (!log.data.available ? (
              <p>此通道尚未生成日志。</p>
            ) : (
              <>
                <p>
                  {log.data.truncated ? '仅显示尾部' : '当前全部日志'}，已读取 {log.data.tail_bytes} /{' '}
                  {log.data.size_bytes} 字节
                </p>
                <pre className="native-eval-log">
                  {log.data.text.replace(/\u001b\[[0-?]*[ -/]*[@-~]/g, '') || '日志文件尚无内容。'}
                </pre>
              </>
            ))}
        </>
      )}
    </div>
  )
}

function Pagination({
  offset,
  total,
  loading,
  onChange,
}: {
  offset: number
  total: number
  loading: boolean
  onChange: (offset: number) => void
}) {
  if (total <= pageSize && offset === 0) return null
  return (
    <div className="native-eval-actions" aria-label="分页">
      <button
        className="button secondary"
        disabled={loading || offset === 0}
        onClick={() => onChange(Math.max(0, offset - pageSize))}
      >
        上一页
      </button>
      <span>
        第 {Math.floor(offset / pageSize) + 1} 页，共 {total} 项
      </span>
      <button
        className="button secondary"
        disabled={loading || offset + pageSize >= total}
        onClick={() => onChange(offset + pageSize)}
      >
        下一页
      </button>
    </div>
  )
}

function useResource<T>(
  path: string,
  active: boolean,
  revision: string,
  polling: boolean | ((data: T) => boolean) = false,
  response?: { current: { path: string; data: T } | null },
) {
  const [state, setState] = useState<{ path: string; data: T | null; loading: boolean; error: string }>({
    path,
    data: null,
    loading: true,
    error: '',
  })
  useEffect(() => {
    if (!active || !path) return
    const controller = new AbortController()
    let timer = 0
    const display = (data: T) => {
      setState({ path, data, loading: false, error: '' })
      if (typeof polling === 'function' ? polling(data) : polling) timer = window.setTimeout(() => void load(), 2500)
    }
    const load = async () => {
      try {
        const data = await api<T>(path, { signal: controller.signal })
        if (!controller.signal.aborted) display(data)
      } catch (error) {
        if (!controller.signal.aborted) setState((old) => ({ ...old, loading: false, error: errorText(error) }))
      }
    }
    const submitted = response?.current
    if (response) response.current = null
    if (submitted?.path === path) {
      display(submitted.data)
    } else {
      setState((old) => ({ path, data: old.path === path ? old.data : null, loading: true, error: '' }))
      void load()
    }
    return () => {
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [path, active, revision, polling, response])
  return state.path === path ? state : { path, data: null, loading: true, error: '' }
}

export default function NativeEvaluationsPanel({
  benchmark,
  active,
  navigation,
  onNavigate,
  refreshToken,
}: {
  benchmark: Benchmark
  active: boolean
  navigation: URLSearchParams
  onNavigate: (patch: Record<string, string | undefined>) => void
  refreshToken: number
}) {
  const config = benchmarks[benchmark],
    serialModel = benchmark === 'robotwin' || benchmark === 'robocasa'
  const qualifiedModel = serialModel || benchmark === 'libero',
    sequence = benchmark === 'robocasa' || benchmark === 'libero'
  const base = serialModel ? `/${benchmark}-serial-executions` : `/${benchmark}-executions`
  const id = navigation.get('execution') || ''
  const { session: warmups, rows: preparations } = useEvaluationWarmups()
  const pendingPreparation =
    !id &&
    !navigation.has('check') &&
    [...preparations].reverse().find((row) => {
      if (row.benchmark !== benchmark) return false
      const draft = JSON.parse(row.body)
      const plan = navigation.get('plan'),
        model = navigation.get('model')
      // A link back to an expired/cancelled selection must not acquire another GPU.
      return (
        (!plan || draft.plan_id === plan) && (!model || draft.model_id === model) && (row.phase !== 'done' || !!plan)
      )
    })
  const savedSelection = pendingPreparation ? JSON.parse(pendingPreparation.body) : null
  const navigationKey = navigation.toString()
  const scope = `${active}:${navigationKey}`
  const [revision, setRevision] = useState(0),
    [planId, setPlanId] = useState<string>(navigation.get('plan') || savedSelection?.plan_id || '')
  const [name, setName] = useState<string>(savedSelection?.name || `${config.label} 原生评测`),
    [asset, setAsset] = useState(
      navigation.get('asset') === 'assets-stack-bowls-seed0' ? 'assets-stack-bowls-seed0' : 'assets',
    )
  const [modelId, setModelId] = useState<string>(navigation.get('model') || savedSelection?.model_id || '')
  const autoModel = useRef('')
  const selectedAt = useRef(
    pendingPreparation ? pendingPreparation.selectedAt : performance.timeOrigin + performance.now(),
  )
  const [wallEdit, setWallEdit] = useState<{ execution: string; value: string } | null>(null),
    [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  const [deleteTask, setDeleteTask] = useState(false)
  const [preview, setPreview] = useState<{ key: string; result: Preview } | null>(null)
  const pending = useRef<AbortController | null>(null),
    key = useRef({ body: '', value: '' })
  const restored = useRef('')
  const currentScope = useRef(scope)
  currentScope.current = scope
  useEffect(() => {
    setBusy('')
    setError('')
    setDeleteTask(false)
    setPreview(null)
    const values = new URLSearchParams(navigationKey)
    if (values.has('plan')) setPlanId(values.get('plan')!)
    if (values.has('model')) setModelId(values.get('model')!)
    if (values.get('asset') === 'assets-stack-bowls-seed0') setAsset('assets-stack-bowls-seed0')
    return () => {
      pending.current?.abort()
      pending.current = null
    }
  }, [scope, navigationKey])
  const [planOffset, setPlanOffset] = useState(0)
  const [listOffset, setListOffset] = useState(0)
  const [attemptOffset, setAttemptOffset] = useState(0)
  useEffect(() => setPreview(null), [refreshToken])
  const stamp = `${refreshToken}:${revision}`
  const checkId = navigation.get('check') || ''
  const [checkReadRevision, setCheckReadRevision] = useState(0)
  const [pausedCheck, setPausedCheck] = useState('')
  const paused = !!checkId && pausedCheck === checkId
  const observed = useResource<Check>(
    checkId ? `${base}/checks/${encode(checkId)}` : '',
    active && !id && !paused,
    `${stamp}:${checkReadRevision}`,
    checkPending,
  )
  useEffect(() => {
    const row = observed.data
    if (row && restored.current !== row.id) {
      restored.current = row.id
      setName(row.request.name ?? '')
      setPlanId(row.request.plan_id)
      if (row.request.model_id) setModelId(row.request.model_id)
      if (row.request.asset_component) setAsset(row.request.asset_component)
    }
  }, [observed.data])
  const imageModels = benchmark === 'maniskill' || benchmark === 'simpler'
  const planOptions = useResource<Options>(
    `${base}/options?offset=${planOffset}&limit=${pageSize}${imageModels ? '&defer_models=true' : ''}`,
    active && !id,
    stamp,
    hasValidatingModels,
  )
  const deferred = !!planOptions.data?.models?.deferred
  const modelOptions = useResource<NonNullable<Options['models']>>(
    `${base}/model-options`,
    active && !id && imageModels,
    stamp,
  )
  const options = {
    ...planOptions,
    data:
      deferred && planOptions.data
        ? { ...planOptions.data, models: modelOptions.error ? undefined : (modelOptions.data ?? undefined) }
        : planOptions.data,
  }
  const records = useResource<Page<Omit<Execution, 'streams'>>>(
    `${base}?offset=${listOffset}&limit=${pageSize}`,
    active && !id,
    stamp,
    hasActiveExecutions,
  )
  const executionResponse = useRef<{ path: string; data: Execution } | null>(null)
  const detail = useResource<Execution>(
    id ? `${base}/${encode(id)}` : '',
    active && !!id,
    stamp,
    hasActiveStreams,
    executionResponse,
  )
  function rememberExecution(data: Execution) {
    executionResponse.current = { path: `${base}/${encode(data.id)}`, data }
  }
  const protocolWall = sequence ? 2592000 : 86400
  const maximumWall = Math.min(protocolWall, detail.data?.max_wall_seconds ?? protocolWall)
  const wall = wallEdit?.execution === id ? wallEdit.value : String(Math.min(sequence ? 86400 : 3600, maximumWall))
  const stream =
    detail.data?.streams.find((row) => row.stream_id === navigation.get('stream')) || detail.data?.streams[0]
  const streamPath = stream ? `${base}/${encode(id)}/streams/${encode(stream.stream_id)}` : ''
  const history = useResource<Page<Attempt>>(
    streamPath ? `${streamPath}/attempts?offset=${attemptOffset}&limit=${pageSize}` : '',
    active && !!stream,
    stamp,
    !!detail.data && hasActiveStreams(detail.data),
  )
  useEffect(() => setAttemptOffset(0), [streamPath])
  const runId = navigation.get('attempt') || stream?.run_id || ''
  const attemptPath = streamPath && runId ? streamPath + '/attempts/' + encode(runId) : ''
  const attempt = useResource<Attempt & { phase: string; result: NativeEvaluationResult | null }>(
    attemptPath,
    active && !!attemptPath,
    stamp,
    !!stream && ['queued', 'running', 'cleaning_up'].includes(stream.status),
  )
  const listedPlan = options.data?.plans.items.find((row) => row.id === planId)
  const offPagePlan = useResource<{ plan: { protocol: { id: string } } }>(
    planId ? `/protocol-plans/${encode(planId)}` : '',
    (benchmark === 'maniskill' || benchmark === 'simpler') && active && !id && !!options.data && !listedPlan,
    stamp,
  )
  const protocolId = listedPlan?.protocol_id || offPagePlan.data?.plan.protocol.id
  const matchingPlan = benchmark === 'simpler' && protocolId === 'simpler-visual-matching.v1'
  const visualPlan = matchingPlan || (benchmark === 'maniskill' && protocolId === 'maniskill-visual-default.v1')
  const body = JSON.stringify({
    plan_id: planId,
    name: name.trim(),
    ...(benchmark === 'robodojo' ? { asset_component: asset } : {}),
    ...(qualifiedModel || visualPlan || benchmark === 'robodojo' ? { model_id: modelId } : {}),
  })
  const models = options.data?.models?.items
  const selectedModel = models?.find((row) => row.id === modelId || row.other_ready_ids?.includes(modelId))
  const optionId = (row: NonNullable<typeof selectedModel>) => (row === selectedModel ? modelId : row.id)
  const modelReady =
    benchmark === 'robodojo'
      ? !!selectedModel
      : visualPlan
        ? selectedModel?.status === 'INSTALLED'
        : benchmark === 'maniskill' || benchmark === 'simpler'
          ? !!protocolId
          : !qualifiedModel || selectedModel?.status === 'READY'
  const versions = models?.filter((row) => row.id && row.status === 'READY' && row.warmup_idle_seconds) ?? []
  const family = (row: NonNullable<typeof selectedModel>) => row.algorithm || (serialModel ? benchmark : row.name)
  const warmModels = versions.filter(
    (row, index) => versions.findIndex((other) => family(other) === family(row)) === index,
  )
  const compactPicker = qualifiedModel && warmModels.length > 0
  const algorithmName = (row: NonNullable<typeof selectedModel>) =>
    row.algorithm === 'oft-libero10'
      ? 'OpenVLA-OFT'
      : row.algorithm === 'groot17-libero10'
        ? 'GR00T N1.7'
        : serialModel && row.warmup_idle_seconds
          ? 'π0.5'
          : shown(row.name)
  function replaceSelection() {
    const current = preparations.find((row) => row.benchmark === benchmark && row.body === body && row.phase !== 'done')
    if (current) warmups?.cancel(current.key)
    selectedAt.current = performance.timeOrigin + performance.now()
  }
  function chooseModel(value: string) {
    if (value === modelId) return
    if (modelId || !planId) replaceSelection()
    autoModel.current = benchmark
    setModelId(value)
  }
  useEffect(() => {
    // The serial benchmark names its policy. LIBERO plans can be run with different algorithms.
    if (!serialModel || !active || id || checkId || modelId || !models || autoModel.current === benchmark) return
    const eligible = models.filter((row) => row.id && row.status === 'READY' && row.warmup_idle_seconds)
    if (eligible[0]?.id && new Set(eligible.map((row) => row.algorithm || benchmark)).size === 1) {
      autoModel.current = benchmark
      setModelId(eligible[0].id)
    }
  }, [serialModel, active, id, checkId, modelId, models, benchmark])
  const warmupIdle = !checkId && planId && modelReady ? selectedModel?.warmup_idle_seconds : undefined
  const checkMatches =
    !paused &&
    !observed.error &&
    observed.data &&
    Object.entries(JSON.parse(body)).every(
      ([field, value]) => observed.data!.request[field as keyof Check['request']] === value,
    )
  const validPreview = modelReady
    ? ((checkMatches ? observed.data?.preview : undefined) ?? (preview?.key === body ? preview.result : null))
    : null
  const supported = validPreview?.streams
    ?.filter((row) =>
      matchingPlan
        ? selectedModel?.robots?.includes(row.robot || '')
        : selectedModel?.tasks?.includes(row.configuration_id),
    )
    .reduce((total, row) => total + row.requested_cases, 0)

  async function action<T>(
    label: string,
    path: string,
    payload: unknown,
    done: (data: T) => void,
    {
      idempotency,
      deferred = false,
      refresh = true,
    }: { idempotency?: string; deferred?: boolean; refresh?: boolean } = {},
  ) {
    if (pending.current) return
    const controller = new AbortController(),
      origin = currentScope.current
    pending.current = controller
    setBusy(label)
    setError('')
    try {
      const data = await api<T>(path, {
        method: 'POST',
        body: JSON.stringify(payload),
        signal: controller.signal,
        persistSubmission: deferred,
        headers: {
          ...(idempotency ? { 'Idempotency-Key': idempotency } : {}),
          ...(deferred ? { Prefer: 'respond-async' } : {}),
        },
      })
      if (!controller.signal.aborted && origin === currentScope.current) {
        done(data)
        if (refresh) setRevision((v) => v + 1)
      }
    } catch (error) {
      if (!controller.signal.aborted && origin === currentScope.current) setError(errorText(error))
    } finally {
      if (pending.current === controller) {
        pending.current = null
        setBusy('')
      }
    }
  }
  const check = () => {
    setPausedCheck('')
    setPreview(null)
    void action<Preview | Check>(
      '正在核验当前安装…',
      base + '/preview',
      JSON.parse(body),
      (data) => {
        if ('kind' in data) {
          restored.current = data.id
          onNavigate({ check: data.id, plan: planId, model: modelId || undefined })
        } else setPreview({ key: body, result: data })
      },
      { deferred: true, refresh: false },
    )
  }
  const create = () => {
    if (!validPreview) return
    if (key.current.body !== body) key.current = { body, value: crypto.randomUUID() }
    const receipt = checkMatches && observed.data?.preview ? checkId : validPreview.preparation_id
    void action<Execution>(
      '正在冻结任务…',
      receipt ? base + '?check_id=' + encode(receipt) : base,
      JSON.parse(body),
      (data) => {
        rememberExecution(data)
        onNavigate({ execution: data.id, plan: undefined, check: undefined, stream: undefined, attempt: undefined })
      },
      { idempotency: key.current.value, refresh: false },
    )
  }
  const execute = (
    row: Stream | null,
    method: 'execute' | 'resume' | 'cancel' | 'execute-pending' | 'retry-failed',
  ) => {
    if (method === 'cancel') {
      pending.current?.abort()
      pending.current = null
      setBusy('')
    }
    if (method !== 'cancel' && (!Number.isInteger(Number(wall)) || Number(wall) < 1 || Number(wall) > maximumWall)) {
      setError(`墙钟预算须为1–${maximumWall}秒的整数`)
      return
    }
    void action(
      method === 'cancel' ? '正在请求停止…' : '正在核验并入队…',
      `${base}/${encode(id)}${row ? `/streams/${encode(row.stream_id)}` : ''}/${method}`,
      method === 'cancel' ? {} : { wall_seconds: Number(wall) },
      rememberExecution,
    )
  }
  const issues = [
    error,
    options.error,
    deferred && modelOptions.error,
    options.data?.models?.error,
    offPagePlan.error,
    records.error,
    detail.error,
    history.error,
    attempt.error,
  ].filter(Boolean)
  return (
    <section className="native-eval-workspace" aria-label={`${config.label}评测`}>
      <h2 className="sr-only">{config.label} 任务</h2>
      {((benchmark === 'maniskill' && !id) || id) && (
        <header className="native-eval-heading">
          {benchmark === 'maniskill' && !id && (
            <a
              className="button secondary"
              href={workspaceHref('data', 'create', { method: 'teleop', recipe: 'maniskill.PickCube-v1.capture.v1' })}
            >
              打开 PickCube 键鼠采集
            </a>
          )}
          {id && (
            <button
              className="button secondary"
              onClick={() => onNavigate({ execution: undefined, stream: undefined, attempt: undefined })}
            >
              <ArrowLeft size={16} aria-hidden="true" />
              返回任务总览
            </button>
          )}
        </header>
      )}
      {issues.map((issue, i) => (
        <p key={i} className="alert error" role="alert">
          {issue}
        </p>
      ))}
      {busy && <p role="status">{busy}</p>}
      {!id ? (
        <div className="native-eval-split">
          <article className="native-eval-card native-eval-config" aria-label="新建评测任务">
            <header className="native-eval-card-head">
              <h3>新建评测任务</h3>
              <a
                className="text-button"
                href={workspaceHref('evaluation', 'protocols', { page: 'new', protocol: config.protocols[0] })}
              >
                新建评测方案
              </a>
            </header>
            {options.loading && !options.data && <p role="status">正在读取方案和模型资格…</p>}
            {deferred && modelOptions.loading && !modelOptions.data && <p role="status">正在读取策略目录…</p>}
            <div className="native-eval-form">
              <label>
                任务名称
                <input
                  disabled={!!busy || !!warmupIdle}
                  value={name}
                  maxLength={160}
                  onChange={(e) => setName(e.target.value)}
                />
              </label>
              {compactPicker && (
                <label>
                  评测算法
                  <select
                    value={warmModels.some((row) => optionId(row) === modelId) ? modelId : ''}
                    disabled={!!busy}
                    onChange={(e) => chooseModel(e.target.value)}
                  >
                    <option value="">{selectedModel ? '已选择其他模型版本' : '请选择算法'}</option>
                    {warmModels.map((row) => (
                      <option key={row.id!} value={optionId(row)!}>
                        {algorithmName(row)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              <label>
                固定方案
                <select
                  disabled={!!busy}
                  value={planId}
                  onChange={(e) => {
                    replaceSelection()
                    setPlanId(e.target.value)
                  }}
                >
                  <option value="">请选择</option>
                  {planId && !options.data?.plans.items.some((row) => row.id === planId) && (
                    <option value={planId}>{planId}</option>
                  )}
                  {options.data?.plans.items
                    .filter((row) => config.protocols.includes(row.protocol_id) && !row.archived)
                    .map((row) => (
                      <option key={row.id} value={row.id}>
                        {shown(row.name)}
                      </option>
                    ))}
                </select>
              </label>
              {visualPlan && (
                <label>
                  视觉策略
                  <select disabled={!!busy} value={modelId} onChange={(e) => setModelId(e.target.value)}>
                    <option value="">选择已安装的模型</option>
                    {options.data?.models?.items
                      .filter((row) => row.status === 'INSTALLED')
                      .map((row) => (
                        <option key={row.id} value={row.id || ''}>
                          {shown(row.name)} / {(row.robots || row.tasks)?.join('、')}
                        </option>
                      ))}
                  </select>
                </label>
              )}
              {benchmark === 'robodojo' && (
                <label>
                  检查点
                  <select disabled={!!busy} value={modelId} onChange={(e) => setModelId(e.target.value)}>
                    <option value="">选择三个种子共用的权重</option>
                    {options.data?.models?.items.map((row) => (
                      <option key={row.id} value={row.id || ''}>
                        {shown(row.name)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
              {benchmark === 'robodojo' && (
                <label>
                  已安装资产范围
                  <select disabled={!!busy} value={asset} onChange={(e) => setAsset(e.target.value)}>
                    <option value="assets">完整官方资产</option>
                    <option value="assets-stack-bowls-seed0">stack_bowls / seed 0 最小组件</option>
                  </select>
                </label>
              )}
            </div>
            {options.data && (
              <Pagination
                offset={planOffset}
                total={options.data.plans.total}
                loading={!!busy || options.loading}
                onChange={setPlanOffset}
              />
            )}
            {qualifiedModel && (
              <details className="native-eval-protocol" key={compactPicker ? 'compact' : 'all'} open={!compactPicker}>
                <summary>模型版本详情</summary>
                {qualifiedModel && (
                  <label>
                    {benchmark === 'libero' ? '模型版本' : '已验证模型'}
                    <select disabled={!!busy} value={modelId} onChange={(e) => chooseModel(e.target.value)}>
                      <option value="">{benchmark === 'libero' ? '选择已有前向记录' : '选择当前前向资格'}</option>
                      {benchmark === 'libero' && modelId && models && !selectedModel && (
                        <option value={modelId} disabled>
                          当前登记不可用 / {modelId.slice(0, 8)}
                        </option>
                      )}
                      {models?.map((row) => (
                        <option
                          key={row.id || 'uninstalled'}
                          value={optionId(row) || ''}
                          disabled={row.status !== 'READY'}
                        >
                          {shown(row.name)}
                          {row.weights_sha256
                            ? ` / 权重 ${row.weights_sha256.slice(0, 8)}`
                            : row.id
                              ? ` / ${row.id.slice(0, 8)}`
                              : ''}{' '}
                          /{' '}
                          {row.status === 'READY'
                            ? '前向验证通过'
                            : row.status === 'VALIDATING'
                              ? '验证中'
                              : row.status === 'FAILED'
                                ? '前向验证失败'
                                : '需要验证'}
                          {row.warmup_idle_seconds ? ' / 支持选方案预热' : ''}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {serialModel && (
                  <div className="native-eval-note">
                    {options.data?.models?.items.map((row) => (
                      <div key={row.id || 'uninstalled'}>
                        <p>
                          {shown(row.name)}
                          {row.id && <> / {row.id.slice(0, 8)}</>}
                        </p>
                        <p role="status">
                          {row.status === 'READY'
                            ? '前向验证通过'
                            : row.status === 'VALIDATING'
                              ? '验证中'
                              : '需要验证'}
                          {row.status === 'VALIDATING' && row.validation_stage && (
                            <> / {validationStages[row.validation_stage] || row.validation_stage}</>
                          )}
                        </p>
                        {row.error && <p role="alert">{row.error}</p>}
                        {row.status === 'VALIDATING' ? (
                          <button
                            className="button secondary"
                            disabled={!!busy}
                            onClick={() =>
                              void action(
                                '正在取消前向验证…',
                                `/models/${encode(row.id!)}/cancel-validation`,
                                {},
                                () => {},
                              )
                            }
                          >
                            取消模型验证
                          </button>
                        ) : (
                          row.status !== 'READY' && (
                            <a
                              href={workspaceHref('evaluation', 'models', {
                                tab: 'install',
                                benchmark,
                                algorithm: 'pi05-libero',
                              })}
                            >
                              前往模型页验证当前版本
                            </a>
                          )
                        )}
                      </div>
                    ))}
                  </div>
                )}
                {benchmark === 'libero' && (
                  <div className="native-eval-note">
                    {selectedModel?.supported_suites && (
                      <p>该 checkpoint 支持的套件：{selectedModel.supported_suites.join('、')}</p>
                    )}
                    <p>
                      <a
                        href={workspaceHref('evaluation', 'models', {
                          tab: 'install',
                          model: modelId || undefined,
                          algorithm: selectedModel?.algorithm,
                        })}
                      >
                        {selectedModel?.status === 'READY' ? '查看权重与验证记录' : '前往模型页验证当前版本'}
                      </a>
                    </p>
                  </div>
                )}
              </details>
            )}
            <details className="native-eval-protocol">
              <summary>协议说明</summary>
              <p>{config.eyebrow}</p>
              <p>{config.instructions}</p>
              <p>{config.disclosure}</p>
            </details>
            {warmupIdle && name.trim() ? (
              <EvaluationWarmup
                key={planId + ':' + modelId}
                benchmark={benchmark as 'libero' | 'robocasa' | 'robotwin'}
                body={body}
                label={algorithmName(selectedModel!) + ' · ' + (listedPlan?.name || name)}
                idle={warmupIdle}
                selectedAt={selectedAt.current}
              />
            ) : compactPicker && !checkId && (!modelId || selectedModel?.warmup_idle_seconds) ? (
              <p className="native-eval-note">选好算法和固定方案后自动开始准备。</p>
            ) : (
              <div className="native-eval-actions">
                <button
                  className="button secondary"
                  disabled={!!busy || !planId || !name.trim() || !modelReady}
                  onClick={check}
                >
                  核验安装与方案
                </button>
                <button className="button primary" disabled={!!busy || !validPreview} onClick={create}>
                  冻结并创建任务
                </button>
              </div>
            )}
            {checkId && (
              <div role="status">
                校验 {checkId} ·{' '}
                {paused ? '本页已停止等待' : observed.error ? '状态读取失败' : observed.data?.status || '正在读取'}
                {paused && (
                  <button type="button" className="button secondary" onClick={() => setPausedCheck('')}>
                    继续查看此校验
                  </button>
                )}
                {observed.error || observed.data?.error ? <p>{observed.error || observed.data?.error}</p> : null}
                {observed.error && (
                  <button type="button" className="button secondary" onClick={() => setCheckReadRevision((v) => v + 1)}>
                    重新读取校验状态
                  </button>
                )}
                {!paused && !observed.error && observed.data && checkPending(observed.data) && (
                  <>
                    <p>项目内的相同输入共用此编号。取消项目校验会影响其他正在等待的页面。</p>
                    <button
                      type="button"
                      className="button secondary"
                      disabled={!!busy}
                      onClick={() => setPausedCheck(checkId)}
                    >
                      停止本页等待
                    </button>
                    <button
                      type="button"
                      className="button secondary"
                      disabled={!!busy || observed.data.status === 'CANCELLING'}
                      onClick={() => {
                        const row = observed.data!
                        void action(
                          '正在取消校验…',
                          '/v2/tasks/' + encode(row.id) + '/cancel',
                          { expected_revision: row.revision },
                          () => {},
                          { idempotency: 'cancel-native-' + row.id + '-' + row.revision },
                        )
                      }}
                    >
                      取消项目共享校验
                    </button>
                  </>
                )}
              </div>
            )}
            {validPreview && (
              <p role="status">
                {validPreview.preparation_id ? '安装清单与方案已核对，启动时检查文件内容。' : '当前输入核验通过。'}
                {validPreview.requested_cases}例，
                {validPreview.classification === 'custom'
                  ? '自定义方案'
                  : visualPlan
                    ? matchingPlan
                      ? 'Visual Matching 默认方案'
                      : '平台七任务方案'
                    : benchmark === 'robodojo'
                      ? 'RoboDojo 默认方案'
                      : '官方参考方案'}
                。{visualPlan && `所选模型覆盖 ${supported ?? 0} 例。`}原生验收仍待执行。
              </p>
            )}
          </article>

          <section className="native-eval-card native-eval-tasks" aria-label="任务与进度">
            <header className="native-eval-card-head">
              <h3>任务与进度</h3>
              {records.data && <span className="native-eval-count">共 {records.data.total} 项</span>}
            </header>
            {records.loading && !records.data && <p role="status">正在读取任务…</p>}
            {records.data && records.data.total > 0 && (
              <ul className="native-eval-task-list">
                {records.data.items.map((row) => {
                  const state = taskState(row)
                  return (
                    <li key={row.id}>
                      <button
                        className="native-eval-task"
                        onClick={() =>
                          onNavigate({ execution: row.id, plan: undefined, stream: undefined, attempt: undefined })
                        }
                      >
                        <span className="native-eval-task-main">
                          <strong>{shown(row.name)}</strong>
                          <small>
                            {row.requested_cases}例，
                            {row.classification === 'custom'
                              ? '自定义方案'
                              : row.protocol_id === 'robodojo-simulation42.v2'
                                ? 'RoboDojo 默认方案'
                                : '官方参考方案'}
                            {row.created_at && <> / {new Date(row.created_at).toLocaleString()}</>}
                          </small>
                        </span>
                        <span className={`badge ${state.tone}`}>{state.label}</span>
                      </button>
                    </li>
                  )
                })}
              </ul>
            )}
            {records.data?.total === 0 && <p className="native-eval-empty">暂无评测任务</p>}
            {records.data && (
              <Pagination
                offset={listOffset}
                total={records.data.total}
                loading={records.loading}
                onChange={setListOffset}
              />
            )}
          </section>
        </div>
      ) : (
        <>
          {detail.loading && !detail.data && <p role="status">正在读取冻结任务…</p>}
          {detail.data && (
            <>
              <article className="native-eval-card">
                <h3>{shown(detail.data.name)}</h3>
                {detail.data.deleted ? (
                  <DeletedEvaluationNotice />
                ) : (
                  <button
                    type="button"
                    className="text-button"
                    disabled={!!busy || detail.data.active_streams > 0}
                    title={detail.data.active_streams > 0 ? '停止并等待运行回收后可删除任务' : undefined}
                    onClick={() => setDeleteTask(true)}
                  >
                    删除评测任务
                  </button>
                )}
                {deleteTask && active && !detail.data.deleted && (
                  <DeleteEvaluationDialog
                    target={{
                      id,
                      name: detail.data.name,
                      path: base + '/' + encode(id),
                      kind: '任务',
                      location: scope,
                    }}
                    onClose={() => setDeleteTask(false)}
                    onDeleted={() => {
                      setDeleteTask(false)
                      setRevision((value) => value + 1)
                      onNavigate({ execution: undefined, stream: undefined, attempt: undefined })
                    }}
                  />
                )}
                {detail.data.checkpoint_id && detail.data.model_id && (
                  <p>
                    注册模型 <code>{detail.data.model_id}</code>，上游检查点 <code>{detail.data.checkpoint_id}</code>
                  </p>
                )}
                <p>
                  {detail.data.classification === 'custom'
                    ? '自定义方案'
                    : detail.data.protocol_id === 'libero-vla-default.v1'
                      ? '已确认 VLA 方案'
                      : detail.data.protocol_id === 'maniskill-visual-default.v1'
                        ? '平台七任务方案'
                        : detail.data.protocol_id === 'simpler-visual-matching.v1'
                          ? 'Visual Matching 默认方案'
                          : detail.data.protocol_id === 'robodojo-simulation42.v2'
                            ? 'RoboDojo 默认方案'
                            : '官方参考方案'}{' '}
                  / {detail.data.requested_cases}例
                </p>
                {detail.data.protocol_id === 'maniskill-visual-default.v1' && (
                  <p>
                    {detail.data.default_score_complete
                      ? `平台七任务均值，回合内曾成功 ${metric(detail.data.metrics?.success_once)}，回合结束成功 ${metric(detail.data.metrics?.success_at_end)}，原生回报 ${detail.data.metrics?.return?.toFixed(3)}`
                      : '完整七任务均值待全部 700 回合完成后发布。'}
                  </p>
                )}
                {detail.data.protocol_id === 'robocasa-pretrain-default.v4' && (
                  <p>
                    {detail.data.default_score_complete
                      ? `atomic_seen：${metric(detail.data.metrics?.atomic_seen)} / composite_seen：${metric(detail.data.metrics?.composite_seen)} / composite_unseen：${metric(detail.data.metrics?.composite_unseen)} / 50 任务总体成功率：${metric(detail.data.metrics?.success)}`
                      : '完整默认成绩待 50 个任务全部完成后发布。'}
                  </p>
                )}
                {detail.data.protocol_id === 'robotwin-serial-native.v4' && (
                  <p>
                    Easy：{metric(detail.data.metrics?.easy, 2)} / Hard：{metric(detail.data.metrics?.hard, 2)}，
                    两档均值：
                    {metric(detail.data.metrics?.success, 2)}
                  </p>
                )}
                {detail.data.protocol_id === 'libero-vla-default.v1' && (
                  <p>
                    {detail.data.default_score_complete
                      ? `四套件默认成功率：${metric(detail.data.metrics?.success)}`
                      : '尚无完整四套件默认总分；子集、自定义预算和未完成任务分别报告。'}
                  </p>
                )}
                {Object.entries(detail.data.robot_scores || {}).map(([robot, report]) => (
                  <section key={robot}>
                    <h4>{robot}</h4>
                    {Object.keys(report.tasks).length ? (
                      Object.entries(report.tasks).map(([task, score]) => (
                        <p key={task}>
                          {task} /{' '}
                          {score.mean_success === null ? '等待其余种子' : `三个种子平均 ${metric(score.mean_success)}`}{' '}
                          /{' '}
                          {Object.entries(score.seeds)
                            .map(([seed, rate]) => `seed ${seed} ${metric(rate)}`)
                            .join(' / ')}
                        </p>
                      ))
                    ) : (
                      <p>该机器人的默认任务成绩待其全部配置完成后发布。</p>
                    )}
                  </section>
                ))}
                {detail.data.protocol_id === 'robodojo-simulation42.v2' &&
                  (detail.data.scores ? (
                    <section>
                      <p>
                        五维等权成功率 {metric(detail.data.scores.success_rate.mean)} ±{' '}
                        {metric(detail.data.scores.success_rate.std)}，进度分{' '}
                        {detail.data.scores.progress_score.mean.toFixed(2)} ±{' '}
                        {detail.data.scores.progress_score.std.toFixed(2)}
                      </p>
                      {Object.entries(detail.data.scores.dimensions).map(([dim, row]) => (
                        <p key={dim}>
                          {dim}，成功率 {metric(row.success_rate.mean)} ± {metric(row.success_rate.std)}，进度分{' '}
                          {row.progress_score.mean.toFixed(2)} ± {row.progress_score.std.toFixed(2)}
                        </p>
                      ))}
                      {Object.entries(detail.data.scores.seeds).map(([seed, row]) => (
                        <details key={seed}>
                          <summary>
                            seed {seed}，成功率 {metric(row.success_rate)}，进度分 {row.progress_score.toFixed(2)}
                          </summary>
                          {Object.entries(row.dimensions).map(([dim, metrics]) => (
                            <p key={dim}>
                              {dim} / {metric(metrics.success_rate)} / {metrics.progress_score.toFixed(2)} 分
                            </p>
                          ))}
                        </details>
                      ))}
                    </section>
                  ) : (
                    <p>完整五维成绩待三个种子的 6,300 回合完成后发布。</p>
                  ))}
                <NativeExecutionProgress
                  execution={detail.data}
                  seedLabel={benchmark === 'simpler' ? '策略 RNG' : 'seed'}
                />
                <p>
                  <a href={workspaceHref('evaluation', 'protocols', { plan: detail.data.plan_id })}>
                    查看锁定协议、条件和方案差异
                  </a>{' '}
                  /{' '}
                  <a
                    href={workspaceHref('evaluation', 'comparisons', {
                      plan: detail.data.plan_id,
                      source: comparisonSourceForView(benchmark),
                      executions: detail.data.id,
                    })}
                  >
                    对比此执行的结果与证据
                  </a>
                </p>
                <p className="native-eval-note">
                  重试将从
                  {detail.data.protocol_id === 'libero-vla-default.v1'
                    ? '所选套件任务序列'
                    : sequence
                      ? '整个选定任务序列'
                      : '所选配置'}
                  首例重新执行，重新加载策略。旧尝试保留供诊断，不计入新尝试的汇总。
                </p>
                <label className="native-eval-budget">
                  每次调用墙钟预算（秒）
                  <input
                    type="number"
                    min="1"
                    max={maximumWall}
                    step="1"
                    value={wall}
                    onChange={(e) => setWallEdit({ execution: id, value: e.target.value })}
                  />
                </label>
                <div className="native-eval-actions">
                  <button
                    className="button primary"
                    disabled={!!busy || !detail.data.streams.some((row) => row.can_execute)}
                    onClick={() => execute(null, 'execute-pending')}
                  >
                    执行全部未开始配置
                  </button>
                  <button
                    className="button secondary"
                    disabled={
                      !!busy ||
                      !detail.data.streams.some((row) => row.can_resume && ['failed', 'cancelled'].includes(row.status))
                    }
                    onClick={() => execute(null, 'retry-failed')}
                  >
                    重试失败或取消配置
                  </button>
                  <button
                    className="button secondary"
                    disabled={!busy && !detail.data.streams.some((row) => row.can_cancel)}
                    onClick={() => execute(null, 'cancel')}
                  >
                    停止全部
                  </button>
                </div>
                <p className="native-eval-note">
                  仅将没有尝试记录的配置入队；已有成功、失败或取消记录的配置不会自动重跑。每项按上方预算和平台资源队列执行。
                </p>
                <p className="native-eval-note">
                  批量重试仅包括已结束且完成清理的失败或取消配置；每项从首例重新运行，旧尝试保留。已完成、正在运行和从未开始的配置不会重跑。
                </p>
                <div className="native-eval-grid">
                  {detail.data.streams.map((row) => (
                    <article className="native-eval-stream" key={row.stream_id}>
                      <h4>
                        {detail.data?.protocol_id === 'libero-vla-default.v1'
                          ? row.configuration_id
                          : sequence
                            ? '完整选定任务序列'
                            : row.configuration_id}
                      </h4>
                      <p>
                        {row.robot && `${row.robot} / ${row.task_id} / `}
                        {benchmark === 'simpler' ? '策略 RNG' : 'seed'} {row.eval_seed} / {row.requested_cases}例
                        {benchmark === 'robodojo' && ` / 原生 ${row.native_cases}例`} /{' '}
                        {benchmark === 'robocasa' ? '逐任务使用原生步数上限' : `步数上限 ${row.max_steps}`}
                      </p>
                      {benchmark === 'libero' && (
                        <p>
                          {row.task_ids?.length} 任务，每任务 {row.episodes_per_task} 次，
                          {row.use_mp ? `最多 ${row.num_procs} 个并行环境` : '单环境串行'}
                        </p>
                      )}
                      <p role="status">
                        {names[row.status] || row.status}
                        {executionPhase(row) !== (names[row.status] || row.status) && ` / ${executionPhase(row)}`}
                        {row.run_id && ['queued', 'running'].includes(row.status) && (
                          <>
                            {' '}
                            · <a href={workspaceHref('runs', 'history', { run: row.run_id })}>查看实时进度</a>
                          </>
                        )}
                      </p>
                      <p>
                        已记录 {row.evaluated_cases}例
                        {row.metrics
                          ? benchmark === 'simpler' || qualifiedModel
                            ? `，原生成功率 ${metric(row.metrics.success)}，执行异常 ${row.execution_errors ?? 0}次`
                            : `，回合内曾成功 ${metric(row.metrics.success_once)}，回合结束成功 ${metric(row.metrics.success_at_end)}，执行异常 ${row.execution_errors ?? 0}次`
                          : `：成功 ${row.successes}，任务失败 ${row.task_failures}`}
                      </p>
                      {row.error && <p className="alert error">{row.error}</p>}
                      <div className="native-eval-actions">
                        {row.can_execute && (
                          <button disabled={!!busy} className="button primary" onClick={() => execute(row, 'execute')}>
                            执行此配置
                          </button>
                        )}
                        {row.can_resume && (
                          <button disabled={!!busy} className="button primary" onClick={() => execute(row, 'resume')}>
                            从首例重试
                          </button>
                        )}
                        {row.can_cancel && (
                          <button className="button secondary" onClick={() => execute(row, 'cancel')}>
                            停止
                          </button>
                        )}
                        <button
                          className="button secondary"
                          onClick={() => onNavigate({ stream: row.stream_id, attempt: undefined })}
                        >
                          查看尝试
                        </button>
                      </div>
                    </article>
                  ))}
                </div>
              </article>
              {stream && (
                <article className="native-eval-card">
                  <h3>{sequence ? '完整选定任务序列' : stream.configuration_id}，尝试与案例证据</h3>
                  <div className="native-eval-actions">
                    {history.data?.items.map((row) => (
                      <button
                        className="button secondary"
                        key={row.run_id}
                        aria-pressed={runId === row.run_id}
                        onClick={() => onNavigate({ attempt: row.run_id })}
                      >
                        {names[row.status] || row.status} / {new Date(row.created_at).toLocaleString()}
                      </button>
                    ))}
                  </div>
                  {history.data && (
                    <Pagination
                      offset={attemptOffset}
                      total={history.data.total}
                      loading={history.loading}
                      onChange={setAttemptOffset}
                    />
                  )}
                  {attempt.data && !attempt.data.run_deleted && (
                    <>
                      <p>
                        尝试 {runId} / {executionPhase(attempt.data)} /{' '}
                        <a href={workspaceHref('runs', 'history', { run: runId })}>查看运行记录</a>
                      </p>
                      {attempt.data.warmup_timing && (
                        <p>
                          选定方案到首动作 {(attempt.data.warmup_timing.selection_to_action_ms / 1000).toFixed(2)} 秒
                          {' · '}点击提交到首动作 {(attempt.data.warmup_timing.click_to_action_ms / 1000).toFixed(2)} 秒
                          {' · '}对时误差上限 {(attempt.data.warmup_timing.clock_error_ms / 1000).toFixed(2)} 秒
                        </p>
                      )}
                      <nav className="native-eval-actions" aria-label="运行证据">
                        {[
                          ...(benchmark === 'robocasa' ? [['preview', '实时预览']] : []),
                          ['logs', '运行日志'],
                          ['results', benchmark === 'robocasa' ? '回合明细' : '回合与录像'],
                          ...(benchmark === 'robocasa' ? [['trajectory', '观测轨迹']] : []),
                          ['events', '平台事件'],
                        ].map(([tab, title]) => (
                          <a key={tab} href={workspaceHref('runs', 'history', { run: runId, tab })}>
                            {title}
                          </a>
                        ))}
                      </nav>
                      <NativeAttemptLogs
                        key={attemptPath}
                        path={attemptPath}
                        active={active}
                        revision={stamp}
                        policy={benchmark !== 'maniskill'}
                        polling={
                          ['queued', 'running'].includes(attempt.data.status) || attempt.data.phase === 'cleaning_up'
                        }
                      />
                    </>
                  )}
                  {attempt.data?.run_deleted ? (
                    <p>此尝试的运行产物已删除，日志和案例媒体不可用。</p>
                  ) : attempt.data?.result ? (
                    <NativeEvidence
                      result={attempt.data.result}
                      path={attemptPath}
                      protocolId={detail.data.protocol_id}
                    />
                  ) : (
                    <p>本次尚无已发布结果。正在执行或清理时可查看上方阶段；完成后显示原生案例与关联录像。</p>
                  )}
                </article>
              )}
            </>
          )}
        </>
      )}
    </section>
  )
}
