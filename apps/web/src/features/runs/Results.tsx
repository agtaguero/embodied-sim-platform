import { ArrowDownToLine, Database, ShieldCheck } from 'lucide-react'
import type { Run } from '../../shared/api'
import { number, isModelEvaluation } from './run-presentation'
import { Empty } from '../../shared/EmptyState'

export function Results({ run }: { run: Run }) {
  const result = run.result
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
