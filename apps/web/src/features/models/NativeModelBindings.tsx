import { useRegistryResource } from './external-models'
import { workspaceHref } from '../../shared/workspace-navigation'
import './NativeModelBindings.css'
import { shown } from '../../shared/display'

const benchmarks = [
  {
    id: 'maniskill',
    protocol: 'maniskill-visual-default.v1',
    name: 'ManiSkill',
    description:
      'PPO 使用 ManiSkill 官方状态权重。七任务视觉方案支持单独登记的 RGB 策略，例如社区发布的 PickCube RGB SAC。',
  },
  {
    id: 'simpler',
    protocol: 'simpler-visual-matching.v1',
    name: 'SimplerEnv',
    description:
      'Small 和 Base 权重由 Octo 团队发布。Visual Matching 支持 Google Robot 和 WidowX，Bridge 参考方案将每份 Octo 权重用于四个 WidowX 任务。',
  },
  {
    id: 'robodojo',
    protocol: 'robodojo-simulation42.v2',
    name: 'RoboDojo',
    description:
      'Pi05 的 ARX X5 双臂专用检查点，每次执行选择一个检查点供三个评测种子共用。三路 RGB、双臂关节与夹爪语义遵循原生配置。',
  },
] as const
type Binding = {
  id: string
  name?: string
  tasks?: string[]
  task_id?: string
  configuration_id?: string
  robot_id?: string
  robots?: string[]
  robot_ids?: string[]
  control_mode?: string
  checkpoint_sha256?: string
  status: string
  execution_profile: string
}
type Options = { items: Binding[]; error?: string }
const statusLabels: Record<string, string> = {
  INSTALLED: '已登记，待核验安装',
  NATIVE_VALIDATION_PENDING: '待原生验收',
}

function groupPolicies(benchmark: string, bindings: Binding[]) {
  const groups = new Map<string, { name: string; weights: Map<string, Binding[]> }>()
  for (const binding of bindings) {
    let key = `model:${binding.id}`
    let name = binding.name || binding.id
    if (benchmark === 'maniskill' && binding.execution_profile === 'maniskill-ppo-state.v1') {
      key = 'ppo'
      name = 'PPO'
    } else if (benchmark === 'simpler' && ['octo-small', 'octo-base'].includes(binding.id)) {
      key = 'octo'
      name = 'Octo 1.0'
    }
    let group = groups.get(key)
    if (!group) {
      group = { name, weights: new Map() }
      groups.set(key, group)
    }
    const rows = group.weights.get(binding.id)
    if (rows) rows.push(binding)
    else group.weights.set(binding.id, [binding])
  }
  return groups
}

function bindingDetails(item: Binding) {
  const robots = (item.robots || item.robot_ids)?.join('、') || item.robot_id
  const tasks = item.tasks?.join('、') || item.task_id
  return (
    <div key={item.configuration_id || item.execution_profile} className="native-model-configuration">
      <p className="native-model-status" data-status={item.status}>
        {statusLabels[item.status] || item.status}
      </p>
      <dl>
        {tasks && (
          <>
            <dt>任务</dt>
            <dd>{tasks}</dd>
          </>
        )}
        {robots && (
          <>
            <dt>机器人</dt>
            <dd>{robots}</dd>
          </>
        )}
        {item.control_mode && (
          <>
            <dt>控制模式</dt>
            <dd>{item.control_mode}</dd>
          </>
        )}
        <dt>执行配置</dt>
        <dd>{item.execution_profile}</dd>
        {item.configuration_id && (
          <>
            <dt>配置 ID</dt>
            <dd>
              <code>{item.configuration_id}</code>
            </dd>
          </>
        )}
        {item.checkpoint_sha256 && (
          <>
            <dt>Checkpoint SHA256</dt>
            <dd>
              <code>{item.checkpoint_sha256}</code>
            </dd>
          </>
        )}
      </dl>
    </div>
  )
}

function weightDetails(rows: Binding[]) {
  const first = rows[0]
  const label =
    first.execution_profile === 'maniskill-ppo-state.v1'
      ? [first.task_id, first.control_mode].filter(Boolean).join(' / ') || first.id
      : first.name || first.id
  return (
    <details key={first.id} className="native-model-weight">
      <summary>
        {label}
        {rows.length > 1 && `（${rows.length} 项登记）`}
      </summary>
      <p>
        权重 ID <code>{first.id}</code>
      </p>
      {rows.map(bindingDetails)}
    </details>
  )
}

export default function NativeModelBindings({
  active,
  benchmarkId,
  refreshToken,
  onBenchmark,
}: {
  active: boolean
  benchmarkId: string
  refreshToken: number
  onBenchmark: (id: string) => void
}) {
  const benchmark = benchmarks.find((item) => item.id === benchmarkId) || benchmarks[0]
  const resource = useRegistryResource<Options>(`/${benchmark.id}-executions/model-options`, refreshToken, 0, active)
  const error = resource.error || resource.data?.error
  const bindings = resource.data?.items || []
  const policies = groupPolicies(benchmark.id, bindings)
  return (
    <section className="native-model-bindings" aria-label="基准固定模型">
      <header>
        <h2>基准固定模型</h2>
        <p>按策略查看权重及其适用任务、机器人和控制配置。</p>
      </header>
      <nav className="native-model-benchmarks" aria-label="固定模型基准">
        {benchmarks.map((item) => (
          <button
            key={item.id}
            type="button"
            aria-pressed={item.id === benchmark.id}
            onClick={() => onBenchmark(item.id)}
          >
            {shown(item.name)}
          </button>
        ))}
      </nav>
      <p className="native-model-description">{benchmark.description}</p>
      <p className="native-model-disclosure">
        以下是已登记的候选组合。登记不代表安装完成、原生流程验收通过或可与官方成绩比较；执行前仍须核验当前安装与固定方案。
      </p>
      {resource.loading && <p role="status">正在读取固定检查点与任务绑定…</p>}
      {error && (
        <p role="alert" className="alert error">
          {error}。可使用上方刷新按钮重新读取。
        </p>
      )}
      {resource.data && !error && (
        <p>
          {policies.size < bindings.length && `${policies.size} 组策略，`}
          {new Set(bindings.map((item) => item.id)).size} 个固定检查点，{bindings.length} 项登记
        </p>
      )}
      <div className="native-model-grid">
        {Array.from(policies, ([key, group]) => {
          const weights = Array.from(group.weights.values())
          const [firstWeight] = weights
          return (
            <article key={key}>
              <h3>{group.name}</h3>
              {(key === 'ppo' || key === 'octo') && (
                <p className="native-model-status">
                  {Array.from(new Set(weights.flat().map((item) => statusLabels[item.status] || item.status))).join(
                    ' / ',
                  )}
                </p>
              )}
              {key === 'ppo' ? (
                <details className="native-model-family">
                  <summary>
                    查看 {new Set(weights.map(([row]) => row.task_id)).size} 个任务的 {weights.length} 份权重
                  </summary>
                  {weights.map(weightDetails)}
                </details>
              ) : key === 'octo' ? (
                weights.map(weightDetails)
              ) : (
                <>
                  {group.name !== firstWeight[0].id && (
                    <p>
                      权重 ID <code>{firstWeight[0].id}</code>
                    </p>
                  )}
                  {firstWeight.map(bindingDetails)}
                </>
              )}
            </article>
          )
        })}
      </div>
      {resource.data && !error && !bindings.length && <p>此基准尚无登记的固定模型组合。</p>}
      <footer>
        <a
          className="button secondary"
          href={workspaceHref('evaluation', 'protocols', { page: 'new', protocol: benchmark.protocol })}
        >
          创建固定评测方案
        </a>
        <a className="button primary" href={workspaceHref('evaluation', benchmark.id)}>
          进入 {shown(benchmark.name)} 原生评测
        </a>
        <p>在方案中查看版本、任务范围、观测与动作约束；完整验收状态以对应新执行的证据为准。</p>
      </footer>
    </section>
  )
}
