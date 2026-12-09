import { ArrowRight, LoaderCircle, RefreshCw, ShieldCheck, Square } from 'lucide-react'
import type { Model, PretrainedModel } from '../../shared/api'
import { MODEL_ALGORITHMS, isSingleArmModel } from './external-models'
import type { ModelAlgorithm } from './external-models'
import { modelVersionScope } from './model-version-scope'
import './pretrained-install.css'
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
  if (item.status === 'READY' && item.validated_installation_matches === true) return '前向检查通过'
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
  const selected =
    ready &&
    models.find(
      (model) =>
        model.id === item.model_id &&
        model.status === 'READY' &&
        model.model_kind === 'vision_language_action' &&
        isSingleArmModel(model),
    )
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
    <section className="model-install-panel" aria-label="公开检查点安装与验证">
      <div className="model-install-heading">
        <div>
          <h2>{name}，安装与验证</h2>
          <p>公开检查点 → LIBERO 单臂前向检查 → 固定模型版本</p>
        </div>
        <span className="model-install-scope">LIBERO 单臂</span>
      </div>
      <p className="model-install-note">
        本页管理公开 LIBERO 检查点。算法下的 RoboTwin、RoboCasa 版本使用各自的任务接口与验证记录。
      </p>
      {!item ? (
        <p role="status">{loading ? '正在读取安装与验证状态…' : '尚未取得当前算法的安装信息，请刷新目录后重试。'}</p>
      ) : (
        <>
          {unavailable && (
            <p className="model-install-warning" role="alert">
              目录读取失败，以下为上次状态；刷新成功后再操作。
            </p>
          )}
          <div className="model-install-steps">
            <article aria-label="安装状态">
              <div className="model-install-heading">
                <h3>{cluster ? '1，集群模型输入' : '1，本机安装'}</h3>
                <strong>
                  {staged
                    ? '固定对象版本已登记'
                    : installed
                      ? '权重完整'
                      : item.installation_status === 'INVALID'
                        ? '安装校验失败'
                        : '输入未就绪'}
                </strong>
              </div>
              <p>{shown(item.name)}</p>
              <p className="model-install-note">
                {cluster ? '固定输入大小' : '权重文件占用'}{' '}
                {Number.isFinite(item.installed_bytes)
                  ? (item.installed_bytes / 1024 ** 3).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
                  : '—'}{' '}
                GiB。依赖环境与输入样本在提交验证时检查。
              </p>
              {item.installation_error && (
                <p className="model-install-error" role="alert">
                  {item.installation_error}
                </p>
              )}
              {!cluster && (
                <details key={`${algorithm}:${installed}`} open={!installed}>
                  <summary>{installed ? '查看安装与修复步骤' : '安装步骤'}</summary>
                  <p>在平台所在机器的工程根目录运行：</p>
                  <p>{item.access_note}</p>
                  {algorithm === 'groot17-libero10' && (
                    <p>先完成 Cosmos 的访问授权和本机登录；以下两步分别准备公开权重与必需的 Cosmos 依赖。</p>
                  )}
                  <pre>{installers[algorithm]}</pre>
                  <p>脚本安装固定版本依赖和权重。终端完成后点击“刷新安装状态”，再进行前向检查。</p>
                  {repository && (
                    <a href={repository} target="_blank" rel="noreferrer">
                      查看官方来源
                    </a>
                  )}
                </details>
              )}
              <button className="button secondary" disabled={!!busy} onClick={onRefresh}>
                <RefreshCw size={14} />
                刷新安装状态
              </button>
            </article>
            <article aria-label="前向验证状态">
              <div className="model-install-heading">
                <h3>2，前向验证</h3>
                <strong role="status">{validationLabel(item)}</strong>
              </div>
              <p className="model-install-note">
                使用真实观测样本检查模型输出。验证会使用计算资源，通过后生成固定版本；任务执行资格在任务页检查。
              </p>
              {!cluster && (
                <details>
                  <summary>首次部署：准备真实观测样本</summary>
                  <p>缺少 LIBERO 环境或输入样本时，在工程根目录依次运行。已有有效样本无需重复生成。</p>
                  <pre>
                    {
                      'bash scripts/setup/setup_libero.sh\n.runtimes/envs/libero/bin/python scripts/dev/create_vla_fixture.py'
                    }
                  </pre>
                  <p>该步骤从原生环境采集验证输入；它不运行模型评测。准备完成后再提交前向验证。</p>
                </details>
              )}
              {item.validation_created_at && (
                <p className="model-install-note">
                  最近发起：{new Date(item.validation_created_at).toLocaleString('zh-CN')}
                </p>
              )}
              {item.error && item.error !== item.installation_error && (
                <p className="model-install-error" role="alert">
                  {item.error}
                </p>
              )}
              {validating ? (
                <div className="model-install-actions">
                  <span>
                    <LoaderCircle size={16} className="spin" />
                    状态自动更新
                  </span>
                  {item.model_id && (
                    <button
                      className="button secondary"
                      disabled={!!busy || unavailable}
                      onClick={() => void onCancel(item.model_id!)}
                    >
                      <Square size={14} />
                      停止本次验证
                    </button>
                  )}
                </div>
              ) : (
                <div className="model-install-actions">
                  <button
                    className="button primary"
                    disabled={(!installed && !staged) || !!busy || unavailable}
                    onClick={() => void onValidate(item)}
                  >
                    {busy === item.key ? <LoaderCircle size={16} className="spin" /> : <ShieldCheck size={16} />}{' '}
                    {staged ? '验证集群模型输入' : item.model_id ? '重新验证当前安装' : '验证当前安装'}
                  </button>
                  {!installed && !staged && (
                    <span>{cluster ? '等待管理员登记固定模型输入' : '先完成安装并刷新状态'}</span>
                  )}
                </div>
              )}
              {item.model_id && (
                <details>
                  <summary>验证记录身份</summary>
                  <p>
                    <code>{item.model_id}</code>
                  </p>
                  <p>重新验证会产生新的登记记录，既有固定版本和历史任务保持原身份。</p>
                </details>
              )}
            </article>
          </div>
          <div className="model-install-result">
            <div>
              <h3>3，使用固定版本</h3>
              <p>
                {selected
                  ? `当前已通过检查的 LIBERO 版本：${selected.id.slice(0, 8)}`
                  : validating
                    ? '本次验证尚未完成，完成后可选择对应版本。'
                    : ready
                      ? '验证已通过，固定版本目录尚未同步，请刷新后再选择。'
                      : '当前安装通过前向检查后，在这里选择对应的固定版本。'}
              </p>
            </div>
            <button
              className="button secondary"
              disabled={!selected || unavailable || !!busy}
              onClick={() => {
                if (selected) onSelect(selected.id)
              }}
            >
              选择已验证版本
              <ArrowRight size={14} />
            </button>
          </div>
        </>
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
    </section>
  )
}
