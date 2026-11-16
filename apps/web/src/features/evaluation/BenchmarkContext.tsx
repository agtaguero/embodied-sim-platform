export type BenchmarkContextValue = {
  schema: string
  benchmark_id: string
  protocol_id: string
  checkpoint: { repository?: string; revision?: string; path?: string }
  training: { track: string; status: string; task_group: string | null; data_fraction: number | null }
  evaluation: { splits: string[]; role: string }
  comparability: {
    official_score_available: boolean
    reference_pipeline_conformance: string
    official_track_qualified: boolean
    reasons: string[]
  }
  sha256: string
}

const tracks: Record<string, string> = {
  cotrain_unspecified: '官方联合训练模型 · 训练数据口径待核实',
  multitask_pretraining: '官方多任务预训练模型',
}
const roles: Record<string, string> = {
  pretraining_only_transfer: '仅预训练模型的迁移评测',
  multitask_evaluation: '多任务学习评测',
  multitask_pretraining: '多任务学习评测',
  cotrain_evaluation: '联合训练模型评测',
}

export function BenchmarkContext({
  value,
  historical = true,
}: {
  value?: BenchmarkContextValue | null
  historical?: boolean
}) {
  if (!value)
    return (
      <p className="tw-note">
        {historical
          ? '此历史记录未冻结训练与评测口径，官方赛道资格待核实。'
          : '训练与评测口径尚不可用，请先完成模型资格检查。'}
      </p>
    )
  return (
    <div aria-label="训练与评测口径">
      <dl className="tw-facts">
        <div>
          <dt>模型训练口径</dt>
          <dd>{tracks[value.training.track] || '训练口径待核实'}</dd>
        </div>
        <div>
          <dt>本次评测用途</dt>
          <dd>{roles[value.evaluation.role] || '原生任务评测'}</dd>
        </div>
        <div>
          <dt>评测环境划分</dt>
          <dd>{value.evaluation.splits.join(' / ') || '待核实'}</dd>
        </div>
        <div>
          <dt>官方成绩资格</dt>
          <dd>{value.comparability.official_score_available ? '可用' : '尚未取得'}</dd>
        </div>
      </dl>
      {value.evaluation.role === 'pretraining_only_transfer' && (
        <p className="tw-note">当前模型未声明经过 target 数据微调；结果按仅预训练迁移实验记录。</p>
      )}
      <details>
        <summary>成绩对比条件与模型来源</summary>
        <p>
          官方赛道要求：{value.comparability.official_track_qualified ? '已核实' : '待核实'}；官方流程等价性：
          {value.comparability.reference_pipeline_conformance === 'NOT_VERIFIED'
            ? '待验证'
            : value.comparability.reference_pipeline_conformance}
          。
        </p>
        {!!value.comparability.reasons.length && (
          <ul>
            {value.comparability.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
        )}
        <p>
          模型来源：{value.checkpoint.repository || '未记录'}
          <br />
          权重：{value.checkpoint.path || '未记录'}
        </p>
        {value.checkpoint.revision && (
          <p>
            权重版本：<code>{value.checkpoint.revision}</code>
          </p>
        )}
        <p>
          口径摘要：<code>{value.sha256}</code>
        </p>
      </details>
    </div>
  )
}
