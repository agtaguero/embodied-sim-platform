import { ArrowRight, FileCheck2, LoaderCircle } from 'lucide-react'
import type { Benchmark, Model } from '../../shared/api'
import { modelVersionScope, modelExecutionHref, modelAdmissionLabel } from './model-version-scope'
import { shown } from '../../shared/display'

const benchmarkNames: Record<string, string> = {
  libero: 'LIBERO',
  maniskill: 'ManiSkill',
  simpler: 'SIMPLER',
  robotwin: 'RoboTwin',
  robocasa: 'RoboCasa',
}
const registeredAt = (value: string) =>
  Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '登记时间未提供'

export default function ModelVersionCatalog({
  models,
  selectedId,
  loading,
  benchmarks,
  benchmarkId,
  onBenchmark,
  onSelect,
  onInstall,
}: {
  models: Model[]
  selectedId: string
  loading: boolean
  benchmarks: Benchmark[]
  benchmarkId: string
  onBenchmark: (id: string) => void
  onSelect: (id: string) => void
  onInstall: () => void
}) {
  const selected = selectedId ? models.find((item) => item.id === selectedId) : models[0]
  const scope = selected && modelVersionScope(selected)
  const target = scope?.benchmarkIds.includes(benchmarkId) ? benchmarkId : scope?.benchmarkIds[0]
  const native = scope?.view !== 'libero'
  return (
    <section className="model-version-catalog" aria-label="固定模型版本">
      <div className="model-version-list">
        <div className="model-version-list-heading">
          <h2>固定版本</h2>
          <span>{models.length} 个版本</span>
          {!!models.length && (
            <button className="text-button" onClick={onInstall}>
              查看权重与前向验证
            </button>
          )}
        </div>
        {!!models.length && (
          <label className="model-version-mobile-picker">
            选择固定版本
            <select
              aria-label="固定模型版本"
              value={selected?.id || ''}
              onChange={(event) => onSelect(event.target.value)}
            >
              {!selected && <option value="">请选择版本</option>}
              {models.map((item) => (
                <option key={item.id} value={item.id}>
                  {modelVersionScope(item).label} / {shown(item.name)} / {item.id.slice(0, 8)}
                </option>
              ))}
            </select>
          </label>
        )}
        {loading && !models.length ? (
          <p role="status">
            <LoaderCircle size={16} className="spin" /> 正在读取版本…
          </p>
        ) : !models.length ? (
          <div className="model-version-empty">
            <FileCheck2 size={20} />
            <strong>尚无可用的固定版本</strong>
            <button className="button secondary" onClick={onInstall}>
              查看安装与验证
            </button>
          </div>
        ) : (
          models.map((item) => {
            const itemScope = modelVersionScope(item)
            return (
              <button
                key={item.id}
                className="model-version-option"
                aria-pressed={item.id === selected?.id}
                onClick={() => onSelect(item.id)}
              >
                <span className="model-version-profile">{itemScope.label}</span>
                <strong>{shown(item.name)}</strong>
                <span>
                  {item.model_kind === 'external_policy_v2'
                    ? `${item.family_name} / v${item.version}，外部服务`
                    : '本地权重'}{' '}
                  / {item.id.slice(0, 8)}
                </span>
                <small>{modelAdmissionLabel(item)}</small>
              </button>
            )
          })
        )}
      </div>
      <div className="model-version-detail">
        {selectedId && !selected && !loading ? (
          <div className="model-version-empty" role="alert">
            <strong>指定版本当前不可用</strong>
            <p>版本 {selectedId} 不在此算法的当前目录中。请检查资格，或明确选择其他版本。</p>
          </div>
        ) : selected && scope && target ? (
          <>
            <div className="model-version-heading">
              <div>
                <span>
                  {scope.label} / {selected.id.slice(0, 8)}
                </span>
                <h2>{shown(selected.name)}</h2>
              </div>
              <span className="model-admission-status">{modelAdmissionLabel(selected)}</span>
            </div>
            <dl className="model-version-facts">
              <div>
                <dt>机器人与控制</dt>
                <dd>{scope.robot}</dd>
              </div>
              <div>
                <dt>观测与动作</dt>
                <dd>{scope.io}</dd>
              </div>
              <div>
                <dt>版本来源</dt>
                <dd>
                  {selected.model_kind === 'external_policy_v2'
                    ? `${selected.family_name} / v${selected.version}，外部服务`
                    : '本地固定权重'}
                </dd>
              </div>
              <div>
                <dt>登记时间</dt>
                <dd>{registeredAt(selected.created_at)}</dd>
              </div>
            </dl>
            <div className="model-version-target">
              <label>
                评测目标
                <select
                  aria-label="模型版本评测目标"
                  value={target}
                  onChange={(event) => onBenchmark(event.target.value)}
                >
                  {scope.benchmarkIds.map((id) => (
                    <option key={id} value={id}>
                      {benchmarks.find((item) => item.id === id)?.name || benchmarkNames[id] || id}
                    </option>
                  ))}
                </select>
              </label>
              <p>{scope.description}</p>
              <a className="button primary" href={modelExecutionHref(selected, target)}>
                选择固定方案并检查资格
                <ArrowRight size={16} />
              </a>
              <small>检查通过表示当前接口已验证；执行资格在下一步确认，任务成功率由实际评测产生。</small>
            </div>
            <details className="model-version-evidence" key={selected.id}>
              <summary>版本身份与验证证据</summary>
              <dl>
                <div>
                  <dt>固定版本 ID</dt>
                  <dd>
                    <code>{selected.id}</code>
                  </dd>
                </div>
                <div>
                  <dt>{selected.model_kind === 'external_policy_v2' ? '服务方声明的权重 SHA256' : '权重 SHA256'}</dt>
                  <dd>
                    <code>{selected.weights_sha256 || '未提供'}</code>
                  </dd>
                </div>
                <div>
                  <dt>内容 / 清单 SHA256</dt>
                  <dd>
                    <code>{selected.content_sha256 || selected.manifest_sha256 || '未提供'}</code>
                  </dd>
                </div>
                {selected.deployment && (
                  <div>
                    <dt>当前部署</dt>
                    <dd>
                      修订 {selected.deployment.revision} / {selected.deployment.endpoint_url}
                    </dd>
                  </div>
                )}
              </dl>
              {!native && (
                <div className="model-version-downloads">
                  {[
                    ['manifest.json', selected.model_kind === 'external_policy_v2' ? '服务声明' : '模型清单'],
                    ['validation.json', '验证报告'],
                  ].map(([file, label]) => (
                    <a key={file} href={`/api/models/${encodeURIComponent(selected.id)}/artifacts/${file}`} download>
                      {label}
                    </a>
                  ))}
                </div>
              )}
              {(selected.error || selected.validation?.error) && (
                <p role="alert">{selected.error || selected.validation?.error}</p>
              )}
              {selected.validation && (
                <details>
                  <summary>{native ? '模型前向检查记录' : '完整验证报告'}</summary>
                  <pre>{JSON.stringify(selected.validation, null, 2)}</pre>
                </details>
              )}
            </details>
          </>
        ) : (
          !loading && <p className="model-version-placeholder">未选择版本</p>
        )}
      </div>
    </section>
  )
}
