import { useRegistryResource } from './external-models'
import { workspaceHref } from '../../shared/workspace-navigation'
import './NativeModelBindings.css'
import { shown } from '../../shared/display'

const benchmarks = [
  {
    id: 'maniskill',
    protocol: 'maniskill-visual-default.v1',
    name: 'ManiSkill',
    description: '默认七任务方案按模型支持范围评测原生 RGB。固定 PPO 参考方案使用 state 输入。',
  },
  {
    id: 'simpler',
    protocol: 'simpler-visual-matching.v1',
    name: 'SimplerEnv',
    description: '默认 Visual Matching 可选择已安装模型，按 Google Robot 和 WidowX 分别评测。',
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
type Options = { models: { items: Binding[] }; protocol_ids: string[] }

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
  // Reuse each native service's declared checkpoint bindings. Reading options
  // does not download models or perform the expensive execution preflight.
  const resource = useRegistryResource<Options>(`/${benchmark.id}-executions/options?limit=1`, refreshToken, 0, active)
  const bindings = resource.data?.models.items || []
  return (
    <section className="native-model-bindings" aria-label="基准固定模型">
      <header>
        <h2>基准固定模型</h2>
        <p>按基准查看已登记的模型及其适用任务、机器人和控制配置。</p>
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
      {resource.error && (
        <p role="alert" className="alert error">
          {resource.error}。可使用上方刷新按钮重新读取。
        </p>
      )}
      {resource.data && (
        <p>
          {new Set(bindings.map((item) => item.id)).size} 个固定检查点，{bindings.length} 项登记
        </p>
      )}
      <div className="native-model-grid">
        {bindings.map((item) => (
          <article key={item.configuration_id || item.id}>
            <h3>{item.name || item.id}</h3>
            <p className="native-model-status">
              {item.status === 'NATIVE_VALIDATION_PENDING' ? '待原生验收' : `服务状态：${item.status}`}
            </p>
            <dl>
              {(item.tasks || item.task_id) && (
                <>
                  <dt>任务</dt>
                  <dd>{item.tasks?.join('、') || item.task_id}</dd>
                </>
              )}
              {(item.robots || item.robot_ids || item.robot_id) && (
                <>
                  <dt>机器人</dt>
                  <dd>{(item.robots || item.robot_ids)?.join('、') || item.robot_id}</dd>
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
              {item.checkpoint_sha256 && (
                <>
                  <dt>Checkpoint SHA256</dt>
                  <dd>
                    <code>{item.checkpoint_sha256}</code>
                  </dd>
                </>
              )}
            </dl>
          </article>
        ))}
      </div>
      {resource.data && !bindings.length && <p>此基准尚无登记的固定模型组合。</p>}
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
