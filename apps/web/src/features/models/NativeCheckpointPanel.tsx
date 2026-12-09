import { useState } from 'react'
import { api } from '../../shared/api'
import { usePolledResource } from '../../shared/usePolledResource'
import { navigateWorkspace, workspaceHref } from '../../shared/workspace-navigation'
import { useRegistryAction } from './external-models'

type Target = 'robotwin' | 'robocasa' | 'robodojo'
type Checkpoint = {
  id: string | null
  name: string
  status: string
  validation_stage?: string
  error?: string
  execution_profile: string
  weights_sha256?: string
}
type Options = { models: { items: Checkpoint[] } }
const names = { robotwin: 'RoboTwin', robocasa: 'RoboCasa', robodojo: 'RoboDojo' }
const pollValidating = (value: Options) => value.models.items.some((row) => row.status === 'VALIDATING')
const stages: Record<string, string> = {
  queued: '等待计算资源',
  installation_identity: '核验权重与环境',
  native_observation: '采集原生观测',
  checkpoint_forward: '执行模型前向',
}

export default function NativeCheckpointPanel({
  benchmark,
  refreshToken,
}: {
  benchmark: Target
  refreshToken: number
}) {
  const dojo = benchmark === 'robodojo'
  const base = dojo ? '/robodojo-executions' : `/${benchmark}-serial-executions`
  const options = usePolledResource<Options>(`${base}/options?limit=1`, {
    refreshToken,
    intervalMs: 2500,
    pollWhile: pollValidating,
  })
  const { busy, error, act } = useRegistryAction()
  const [notice, setNotice] = useState('')
  const validate = (row: Checkpoint) => {
    const cancel = row.status === 'VALIDATING'
    void act(cancel ? '正在取消' : '正在提交', async (signal) => {
      setNotice('')
      const path = cancel
        ? `/models/${encodeURIComponent(row.id!)}/cancel-validation`
        : `/native-models/${benchmark}/validate`
      const result = await api<Checkpoint>(path, { method: 'POST', body: '{}', signal, persistSubmission: true })
      if (signal.aborted) return
      if (result.execution_profile !== row.execution_profile) throw new Error('返回的记录与所选权重不符，请刷新。')
      setNotice(cancel ? '已请求取消验证' : result.status === 'VALIDATING' ? '前向验证已提交' : '')
      await options.refresh()
    })
  }
  const prepareEpisode = (model: string) => {
    void act('正在准备方案', async (signal) => {
      const protocol = await api<{ id: string; sha256: string }>('/evaluation-protocols/robodojo-simulation42.v2', {
        signal,
      })
      const record = await api<{ id: string }>('/protocol-plans', {
        method: 'POST',
        signal,
        persistSubmission: true,
        body: JSON.stringify({
          name: 'RoboDojo 单回合验证 · ' + model,
          selection: {
            protocol_id: protocol.id,
            expected_sha256: protocol.sha256,
            configuration_ids: ['stack_bowls'],
            overrides: { episodes: 1, eval_seeds: [0] },
          },
        }),
      })
      if (!signal.aborted)
        navigateWorkspace('evaluation', 'robodojo', { model, plan: record.id, asset: 'assets-stack-bowls-seed0' })
    })
  }
  return (
    <section className="model-install-panel" aria-label={names[benchmark] + ' 检查点'}>
      <h2>{names[benchmark]} · π0.5 权重</h2>
      <p className="model-install-note">
        {dojo
          ? '三个训练种子各对应一组 ARX X5 权重。单回合验证使用叠碗任务和布局种子 0，创建方案后可在评测页启动。'
          : '使用所选基准的原生观测执行前向，通过后可在评测中选择当前版本。'}
      </p>
      {options.loading && <p role="status">正在读取权重…</p>}
      {(error || options.error) && (
        <p className="model-install-error" role="alert">
          {error || options.error}
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      {options.data?.models.items.length === 0 && <p>当前服务尚未登记此基准的权重。</p>}
      {options.data?.models.items.map((row) => (
        <article className="model-install-result" key={row.id || benchmark}>
          <div>
            <h3>{row.name}</h3>
            <code>{row.id || row.execution_profile}</code>
            <p role="status">
              {dojo
                ? '已登记原生检查点'
                : row.status === 'READY'
                  ? '前向验证通过'
                  : row.status === 'VALIDATING'
                    ? stages[row.validation_stage || ''] || '验证中'
                    : row.status === 'NOT_INSTALLED'
                      ? '尚未安装'
                      : '待前向验证'}
            </p>
            {row.error && <p className="model-install-error">{row.error}</p>}
            {row.weights_sha256 && (
              <details>
                <summary>权重摘要</summary>
                <code>{row.weights_sha256}</code>
              </details>
            )}
          </div>
          <div className="model-install-actions">
            {dojo && row.id ? (
              <button
                type="button"
                className="button secondary"
                disabled={!!busy || !!options.error}
                onClick={() => prepareEpisode(row.id!)}
              >
                准备单回合验证
              </button>
            ) : (
              <button
                type="button"
                className="button secondary"
                disabled={
                  !!busy ||
                  !!options.error ||
                  row.status === 'NOT_INSTALLED' ||
                  (row.status === 'VALIDATING' && !row.id)
                }
                onClick={() => validate(row)}
              >
                {row.status === 'VALIDATING' ? '取消前向验证' : '验证当前权重'}
              </button>
            )}
            {row.id && (dojo || row.status === 'READY') && (
              <a className="button primary" href={workspaceHref('evaluation', benchmark, { model: row.id })}>
                使用此权重评测
              </a>
            )}
          </div>
        </article>
      ))}
      <button
        type="button"
        className="text-button"
        disabled={!!busy || options.refreshing}
        onClick={() => void options.refresh()}
      >
        刷新权重状态
      </button>
    </section>
  )
}
