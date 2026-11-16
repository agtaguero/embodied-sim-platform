import { ArrowDownToLine, Database, ShieldCheck } from 'lucide-react'
import type { Run } from '../../shared/api'
import { number, isModelEvaluation, completedCount } from './run-presentation'
import { Empty } from '../../shared/EmptyState'

export function Results({ run }: { run: Run }) {
  const result = run.result
  if (run.source_kind === 'robocasa_native_stream') {
    const completed = result?.cursor
    return (
      <div className="results-view" aria-label="RoboCasa 原生顺序评测结果">
        <div className="evaluation-result-context">
          <ShieldCheck size={19} />
          <div>
            <strong>RoboCasa 原生顺序评测结果</strong>
            <p>逐回合结果、初末三相机画面和恢复状态请在「模型评测 → π0.5 → RoboCasa 工作台」查看。</p>
            <code>
              执行 {run.robocasa_execution_id || '见来源记录'} · 种子流 {run.robocasa_stream_id || '见来源记录'}
            </code>
          </div>
        </div>
        <div className="result-summary">
          <div>
            <span>请求案例</span>
            <strong>{run.episodes}</strong>
          </div>
          <div>
            <span>累计完成案例</span>
            <strong>{completed ?? '—'}</strong>
          </div>
          <div>
            <span>本批新增完成</span>
            <strong>{result?.new_cases ?? '—'}</strong>
          </div>
          <div>
            <span>请求内未执行</span>
            <strong>{completed == null ? '—' : Math.max(0, run.episodes - completed)}</strong>
          </div>
        </div>
        <p className="partial-evaluation-note">
          完成案例同时包含任务成功和正常失败。中断案例保留到显式恢复；重放 {number(result?.replayed_actions, 0)}{' '}
          个动作不增加计分次数。分批结果不代表完整协议成绩。尚未发布的数字显示为“—”，实际累计进度请查看工作台。
        </p>
        {result ? (
          <details className="provenance">
            <summary>查看本批运行结果与恢复摘要</summary>
            <pre>{JSON.stringify(result, null, 2)}</pre>
          </details>
        ) : (
          <p className="partial-evaluation-note">本批结果尚未落盘；实时案例状态见 RoboCasa 工作台。</p>
        )}
      </div>
    )
  }
  if (run.source_kind === 'robotwin_native') {
    const completed = completedCount(run),
      requested = result?.requested_slots ?? run.episodes
    return (
      <div className="results-view" aria-label="RoboTwin 原生双臂配置结果">
        <div className="evaluation-result-context">
          <ShieldCheck size={19} />
          <div>
            <strong>RoboTwin 原生双臂配置结果</strong>
            <p>双臂有效位置、候选账本与三相机首尾图请在「模型评测 → RoboTwin 原生双臂工作台」查看。</p>
            <code>
              执行 {run.robotwin_execution_id || '见来源记录'} · 配置流 {run.robotwin_stream_id || '见来源记录'}
            </code>
          </div>
        </div>
        <div className="result-summary">
          <div>
            <span>此配置完整分母</span>
            <strong>{result?.official_denominator ?? 100}</strong>
          </div>
          <div>
            <span>请求有效位置</span>
            <strong>{requested}</strong>
          </div>
          <div>
            <span>已计分位置</span>
            <strong>{completed}</strong>
          </div>
          <div>
            <span>请求内未执行</span>
            <strong>{Math.max(0, requested - completed)}</strong>
          </div>
        </div>
        <p className="partial-evaluation-note">
          候选拒绝、计分成功与失败分别保留在双臂账本中；配置子集不代表完整协议成绩。
        </p>
        {result ? (
          <details className="provenance">
            <summary>查看原始配置结果与状态</summary>
            <pre>{JSON.stringify(result, null, 2)}</pre>
          </details>
        ) : (
          <p className="partial-evaluation-note">配置结果尚未落盘；当前候选与执行状态见双臂工作台。</p>
        )}
      </div>
    )
  }
  if (!result?.episodes?.length)
    return (
      <Empty
        icon={Database}
        title="暂无回合结果"
        text="运行完成并生成结果后，将显示每个回合的真实奖励、步数与终止原因。"
      />
    )
  const episodes = result.episodes
  const totalSteps = episodes.reduce((sum, episode) => sum + episode.steps, 0)
  const meanReward = episodes.reduce((sum, episode) => sum + episode.reward, 0) / episodes.length
  const evaluation = isModelEvaluation(run)
  const vlaEvaluation =
    evaluation && ['libero', 'maniskill', 'simpler', 'robocasa', 'robotwin'].includes(run.benchmark_id)
  const coverage = run.episodes ? episodes.length / run.episodes : 0
  const successes = episodes.filter((episode) => episode.success === true).length
  const successDefined = episodes.every((episode) => typeof episode.success === 'boolean')
  return (
    <div className="results-view">
      {evaluation && (
        <div className="evaluation-result-context">
          <ShieldCheck size={19} />
          <div>
            <strong>{vlaEvaluation ? `VLA 模型评测 · ${run.benchmark_id}` : '固定协议模型评测 · 连续控制基线'}</strong>
            <p>
              {vlaEvaluation
                ? `成功由原生任务条件判定；最多 ${run.max_steps} 次控制命令。结果覆盖当前任务与案例，适配模式和实际模拟时长见执行来源。`
                : `成功定义为存活至 ${run.max_steps} 个控制步；采用平台协议，不等同于官方 success 指标。`}
            </p>
            <code>
              模型 {run.model_id || String(result.model_identity?.model_id || '身份见来源记录')} · {run.task_id}
            </code>
          </div>
          <span className={`coverage-badge ${coverage >= 1 ? 'complete' : ''}`}>
            {coverage >= 1 ? '用例已覆盖' : '部分结果'}
          </span>
        </div>
      )}
      <div className="result-summary">
        <div>
          <span>{evaluation ? '用例覆盖率' : '已记录回合'}</span>
          <strong>{evaluation ? `${number(coverage * 100, 0)}%` : episodes.length}</strong>
          {evaluation && (
            <small>
              {episodes.length} / {run.episodes} 回合
            </small>
          )}
        </div>
        <div>
          <span>{evaluation ? '已记录回合协议成功率' : '累计控制步'}</span>
          <strong>
            {evaluation
              ? successDefined
                ? `${number((successes / episodes.length) * 100, 1)}%`
                : '—'
              : number(totalSteps, 0)}
          </strong>
          {evaluation && (
            <small>
              {successDefined
                ? `${successes} / ${episodes.length} 回合${vlaEvaluation ? '完成任务' : '存活至上限'}`
                : '成功字段未完整提供'}
            </small>
          )}
        </div>
        <div>
          <span>平均回合奖励</span>
          <strong>{number(meanReward, 3)}</strong>
        </div>
        <div>
          <span>{evaluation ? '累计控制步' : '验证类型'}</span>
          <strong className={evaluation ? '' : 'summary-text'}>
            {evaluation ? number(totalSteps, 0) : '环境冒烟测试'}
          </strong>
        </div>
      </div>
      {evaluation && coverage < 1 && (
        <p className="partial-evaluation-note">
          当前仅覆盖部分计划用例，上述成功率仅描述已记录回合，不能作为完整评测成绩。
        </p>
      )}
      {vlaEvaluation && run.status === 'succeeded' && !!result.provenance?.action_trace && (
        <p>
          <a
            className="button secondary"
            href={`/api/runs/${encodeURIComponent(run.id)}/artifacts/policy-actions.jsonl`}
            download
          >
            <ArrowDownToLine size={14} />
            下载逐步动作记录
          </a>
        </p>
      )}
      <div className="table-scroll">
        <table className="run-table result-table">
          <thead>
            <tr>
              <th>回合</th>
              <th>累计奖励</th>
              <th>控制步数</th>
              <th>{evaluation ? '协议成功' : '任务成功'}</th>
              {evaluation && <th>评测结论</th>}
              <th>环境终止</th>
              <th>截断（Truncated）</th>
            </tr>
          </thead>
          <tbody>
            {episodes.map((episode, index) => (
              <tr key={`${episode.episode}-${index}`}>
                <td className="mono">{episode.episode}</td>
                <td className="mono">{number(episode.reward, 4)}</td>
                <td className="mono">{episode.steps}</td>
                <td>{typeof episode.success === 'boolean' ? (episode.success ? '是' : '否') : '未定义'}</td>
                {evaluation && (
                  <td title={episode.policy_error || undefined}>
                    {episode.outcome === 'POLICY_ERROR'
                      ? '策略错误（有效失败）'
                      : episode.outcome === 'SUCCESS'
                        ? '成功'
                        : episode.outcome
                          ? '未达成协议目标'
                          : '—'}
                  </td>
                )}
                <td>{episode.terminated ? '是' : '否'}</td>
                <td>{episode.truncated ? '是' : '否'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {(result.provenance || result.model_identity || result.evaluation_protocol || (evaluation && result.summary)) && (
        <details className="provenance">
          <summary>{evaluation ? '查看模型身份、评测协议与执行来源' : '查看执行来源与版本信息'}</summary>
          <pre>
            {JSON.stringify(
              evaluation
                ? {
                    model_identity: result.model_identity,
                    protocol: result.evaluation_protocol,
                    summary: result.summary,
                    provenance: result.provenance,
                  }
                : result.provenance,
              null,
              2,
            )}
          </pre>
        </details>
      )}
    </div>
  )
}
