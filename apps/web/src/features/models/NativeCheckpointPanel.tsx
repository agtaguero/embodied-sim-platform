import { useState } from 'react'
import { api } from '../../shared/api'
import { usePolledResource } from '../../shared/usePolledResource'
import { navigateWorkspace, workspaceHref } from '../../shared/workspace-navigation'
import { CheckpointCard, CheckpointPanel } from './CheckpointPanel'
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
type Options = { items: Checkpoint[] }
const names = { robotwin: 'RoboTwin', robocasa: 'RoboCasa', robodojo: 'RoboDojo' }
const pollValidating = (value: Options) => value.items.some((row) => row.status === 'VALIDATING')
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
  const options = usePolledResource<Options>(`${base}/model-options`, {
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
    <CheckpointPanel
      benchmark={names[benchmark]}
      algorithm="π0.5"
      note={
        dojo
          ? '三个训练种子各对应一组 ARX X5 权重。单回合验证使用叠碗任务和布局种子 0，创建方案后可在评测页启动。'
          : '首次安装或权重、运行环境变化时，在后台执行一次真实前向验证。通过后可直接评测。'
      }
      refreshing={!!busy || options.refreshing}
      onRefresh={() => void options.refresh()}
    >
      {options.loading && <p role="status">正在读取权重…</p>}
      {(error || options.error) && (
        <p className="model-install-error" role="alert">
          {error || options.error}
        </p>
      )}
      {notice && <p role="status">{notice}</p>}
      {options.data?.items.length === 0 && <p>当前服务尚未登记此基准的权重。</p>}
      {options.data?.items.map((row) => (
        <CheckpointCard key={row.id || benchmark}>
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
            {(row.weights_sha256 || (!dojo && row.status === 'READY')) && (
              <details>
                <summary>权重与验证详情</summary>
                {row.weights_sha256 && <code>{row.weights_sha256}</code>}
                {!dojo && row.status === 'READY' && (
                  <button className="text-button" disabled={!!busy || !!options.error} onClick={() => validate(row)}>
                    重新运行前向验证
                  </button>
                )}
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
              !dojo &&
              row.status !== 'READY' && (
                <button
                  type="button"
                  className="button primary"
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
              )
            )}
            {row.id && (dojo || row.status === 'READY') && (
              <a className="button primary" href={workspaceHref('evaluation', benchmark, { model: row.id })}>
                使用此权重评测
              </a>
            )}
          </div>
        </CheckpointCard>
      ))}
    </CheckpointPanel>
  )
}
