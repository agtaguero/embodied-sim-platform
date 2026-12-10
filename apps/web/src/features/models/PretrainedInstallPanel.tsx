import { ArrowRight } from 'lucide-react'
import { workspaceHref } from '../../shared/workspace-navigation'
import { CheckpointCard, CheckpointPanel } from './CheckpointPanel'
import type { Model, PretrainedModel } from '../../shared/api'
import { MODEL_ALGORITHMS, canValidateInstallation, isSingleArmModel } from './external-models'
import type { ModelAlgorithm } from './external-models'
import { modelVersionScope } from './model-version-scope'
import { shown } from '../../shared/display'

const installers: Record<ModelAlgorithm, string> = {
  'pi05-libero': 'bash scripts/setup/setup_pi05.sh',
  'groot17-libero10': 'bash scripts/setup/setup_groot17.sh --all\nbash scripts/setup/setup_groot17.sh --cosmos',
  'oft-libero10': 'bash scripts/setup/setup_oft.sh',
}
export function validationLabel(item: PretrainedModel) {
  if (item.status === 'VALIDATING')
    return item.validation_stage === 'queued'
      ? '排队等待计算资源'
      : item.validation_stage === 'checkpoint_forward'
        ? '正在进行真实前向检查'
        : '验证进行中'
  if (item.installation_status !== 'INSTALLED' && item.installation_status !== 'STAGED') return '等待安装完成'
  if (item.validated_installation_matches === false) return '安装已变化，需重新验证'
  if (item.status === 'BLOCKED' && item.qualified_status === 'READY') return '历史前向检查已通过，本机资格待复验'
  if (item.status === 'READY' && item.validated_installation_matches === true) return '前向验证通过'
  if (item.validation_stage === 'cancelled') return '验证已取消'
  if (item.status === 'REJECTED') return '验证未通过'
  return '尚未验证当前安装'
}

export default function PretrainedInstallPanel({
  algorithm,
  item,
  models,
  loading,
  unavailable,
  busy,
  onValidate,
  onCancel,
  onSelect,
  onRefresh,
}: {
  algorithm: ModelAlgorithm
  item?: PretrainedModel
  models: Model[]
  loading: boolean
  unavailable: boolean
  busy: string
  onValidate: (item: PretrainedModel) => Promise<void>
  onCancel: (id: string) => Promise<void>
  onSelect: (id: string) => void
  onRefresh: () => void
}) {
  const name = MODEL_ALGORITHMS.find((value) => value.id === algorithm)!.name
  const installed = item?.installation_status === 'INSTALLED'
  const staged = item?.installation_status === 'STAGED'
  const cluster = item?.input_source === 'cluster_artifact'
  const validating = item?.status === 'VALIDATING'
  const ready = item?.status === 'READY' && item.validated_installation_matches === true
  const readyId = item?.ready_model_id || (ready ? item.model_id : null)
  const qualifiedId = models.find(
    (model) =>
      model.id === readyId &&
      model.status === 'READY' &&
      model.model_kind === 'vision_language_action' &&
      isSingleArmModel(model),
  )?.id
  const adaptations = models.filter(
    (model) => model.model_kind === 'vision_language_action' && !isSingleArmModel(model),
  )
  const repository =
    item &&
    (/^https:\/\/(huggingface\.co|github\.com)\//.test(item.repository)
      ? item.repository
      : /^[\w.-]+\/[\w.-]+$/.test(item.repository)
        ? `https://huggingface.co/${item.repository}`
        : '')
  return (
    <CheckpointPanel
      benchmark="LIBERO"
      algorithm={name}
      note="首次安装或权重、运行环境变化时，在后台执行一次真实前向验证。通过后可直接评测。"
      refreshing={!!busy || loading}
      onRefresh={onRefresh}
    >
      {unavailable && (
        <p className="model-install-warning" role="alert">
          目录读取失败，请刷新权重状态。
        </p>
      )}
      {!item ? (
        <p role="status">{loading ? '正在读取权重…' : '尚未取得当前算法的安装信息。'}</p>
      ) : (
        <CheckpointCard>
          <div>
            <h3>{shown(item.name)}</h3>
            <code>{item.model_id || item.key}</code>
            <p role="status">{validationLabel(item)}</p>
            {item.installation_error && (
              <p className="model-install-error" role="alert">
                {item.installation_error}
              </p>
            )}
            {item.error && item.error !== item.installation_error && (
              <p className="model-install-error" role="alert">
                {item.error}
              </p>
            )}
            {readyId && !qualifiedId && <p>固定版本目录尚未同步，请刷新权重状态。</p>}
            <details key={algorithm + item.installation_status} open={!installed && !staged}>
              <summary>{cluster ? '固定输入与验证记录' : '安装与验证说明'}</summary>
              <p>
                {staged
                  ? '固定对象版本已登记'
                  : installed
                    ? '权重完整'
                    : item.installation_status === 'INVALID'
                      ? '安装校验失败'
                      : '输入未就绪'}
                {Number.isFinite(item.installed_bytes) &&
                  ' · ' +
                    (item.installed_bytes / 1024 ** 3).toLocaleString('zh-CN', { maximumFractionDigits: 2 }) +
                    ' GiB'}
              </p>
              {!cluster && (
                <>
                  <p>在工程根目录运行安装脚本，然后刷新权重状态。</p>
                  <p>{item.access_note}</p>
                  {algorithm === 'groot17-libero10' && <p>先完成 Cosmos 的访问授权和本机登录，再准备权重和依赖。</p>}
                  <pre>{installers[algorithm]}</pre>
                  {repository && (
                    <a href={repository} target="_blank" rel="noreferrer">
                      查看官方来源
                    </a>
                  )}
                  <p>首次准备 LIBERO 验证环境和真实观测样本时，依次运行以下命令。</p>
                  <pre>
                    {
                      'bash scripts/setup/setup_libero.sh\n.runtimes/envs/libero/bin/python scripts/dev/create_vla_fixture.py'
                    }
                  </pre>
                </>
              )}
              {item.validation_created_at && (
                <p>最近发起验证于 {new Date(item.validation_created_at).toLocaleString('zh-CN')}</p>
              )}
              <button
                type="button"
                className="text-button"
                disabled={!qualifiedId || unavailable || !!busy}
                onClick={() => {
                  if (qualifiedId) onSelect(qualifiedId)
                }}
              >
                选择已验证版本
              </button>
              {ready && (
                <button
                  type="button"
                  className="text-button"
                  disabled={!!busy || unavailable}
                  onClick={() => void onValidate(item)}
                >
                  重新运行前向验证
                </button>
              )}
            </details>
          </div>
          <div className="model-install-actions">
            {validating ? (
              <button
                type="button"
                className="button secondary"
                disabled={!!busy || unavailable || !item.model_id}
                onClick={() => {
                  if (item.model_id) void onCancel(item.model_id)
                }}
              >
                取消前向验证
              </button>
            ) : (
              !ready && (
                <button
                  type="button"
                  className="button primary"
                  disabled={!canValidateInstallation(item) || !!busy || unavailable}
                  onClick={() => void onValidate(item)}
                >
                  验证当前权重
                </button>
              )
            )}
            {qualifiedId && !unavailable && (
              <a className="button primary" href={workspaceHref('evaluation', 'libero', { model: qualifiedId })}>
                使用此权重评测
              </a>
            )}
          </div>
        </CheckpointCard>
      )}
      {!!adaptations.length && (
        <details className="model-install-adaptations">
          <summary>此算法的其他任务适配版本（{adaptations.length}）</summary>
          <p>这些版本独立验证，不由上方的 LIBERO 验证更新。</p>
          {adaptations.map((model) => (
            <div key={model.id}>
              <span>
                {modelVersionScope(model).label} / {model.id.slice(0, 8)}
              </span>
              <button className="text-button" disabled={unavailable || !!busy} onClick={() => onSelect(model.id)}>
                查看固定版本
                <ArrowRight size={13} />
              </button>
            </div>
          ))}
        </details>
      )}
    </CheckpointPanel>
  )
}
