import { lazy, Suspense } from 'react'
import { ExternalLink, LoaderCircle, RefreshCw } from 'lucide-react'
import { assetTypes } from './asset-capabilities'
import type { AssetCapabilitySummary, CapabilityStage } from './asset-capabilities'
import type { Reference, Resource } from './ResourceCenter'
import './AssetCapabilityCard.css'
import { shown } from '../../shared/display'

const AssetThumbnail = lazy(() => import('./AssetThumbnail'))
type SummaryProps = {
  summary: AssetCapabilitySummary
  onOpenReference?: (reference: Reference) => void
  busy?: boolean
}
const stageNames = { static: '格式与依赖', engine_load: '引擎加载', short_step: '短步物理', task: '任务适配' } as const
const methodName = (method: AssetCapabilitySummary['method']) =>
  method === 'native' ? '原生' : method === 'converted' ? '转换' : '方式未声明'
const date = (value: string) => new Date(value).toLocaleString('zh-CN', { hour12: false })
const stageText = (stage: CapabilityStage) => {
  if (stage.validity === 'stale') return '记录已过期'
  if (stage.status === 'passed') return stage.validity === 'historical' ? '本版本上次通过' : '通过记录待核实'
  return { failed: '上次失败', unsupported: '不支持', not_checked: '未检查', unknown: '未知' }[stage.status]
}
const stageTone = (stage: CapabilityStage) =>
  stage.validity === 'stale'
    ? 'stale'
    : stage.status === 'passed' && stage.validity !== 'historical'
      ? 'unknown'
      : stage.status
const evidenceURL = (raw: string) => (raw.startsWith('/api/') && !raw.includes('\\') ? raw : null)

function StageList({ summary, detailed = false }: { summary: AssetCapabilitySummary; detailed?: boolean }) {
  return (
    <dl className={`asset-capability-stages${detailed ? ' detailed' : ''}`} aria-label="分阶段历史检查结果">
      {Object.entries(stageNames).map(([key, label]) => {
        const stage = summary.stages[key as keyof typeof stageNames]
        const href = stage.evidence && evidenceURL(stage.evidence.url)
        return (
          <div key={key}>
            <dt>{label}</dt>
            <dd>
              <span className={`asset-capability-status ${stageTone(stage)}`}>{stageText(stage)}</span>
              {detailed && (
                <>
                  <p>{stage.reason}</p>
                  {stage.evidence && (
                    <small className="asset-capability-evidence">
                      {href ? (
                        <a href={href} target="_blank" rel="noreferrer">
                          历史报告 <ExternalLink size={11} />
                        </a>
                      ) : (
                        <span>历史报告</span>
                      )}
                      <time dateTime={stage.evidence.created_at}>{date(stage.evidence.created_at)}</time>
                      <code title={stage.evidence.id}>{stage.evidence.id}</code>
                    </small>
                  )}
                </>
              )}
            </dd>
          </div>
        )
      })}
    </dl>
  )
}

function Dependencies({ summary }: { summary: AssetCapabilitySummary }) {
  const { files, interpreter, runtime } = summary.dependencies
  return (
    <div className="asset-capability-dependencies">
      <strong>本机依赖</strong>
      <p className={files.missing || files.unsafe ? 'asset-capability-problem' : ''}>
        文件声明 {files.declared}，缺失 {files.missing}，不安全 {files.unsafe}
      </p>
      <p>
        已查看 {files.examined} 项，其中存在但未核验字节 {files.present_unverified} 项。
        {files.truncated && '其余声明未查看。'}
      </p>
      <p>
        <span className={interpreter.status === 'missing' ? 'asset-capability-problem' : ''}>
          解释器：
          {interpreter.status === 'missing'
            ? '缺失'
            : interpreter.status === 'present_unverified'
              ? '存在，未验证可运行'
              : '未知'}
        </span>{' '}
        ，运行依赖：未知
      </p>
      <small>
        {interpreter.reason}
        <br />
        {runtime.reason}
      </small>
    </div>
  )
}

function Limitations({ items }: { items: string[] }) {
  return (
    <div className="asset-capability-limitations">
      <strong>限制与适用范围</strong>
      {items.length ? (
        <ul>
          {items.map((item, index) => (
            <li key={index}>{item}</li>
          ))}
        </ul>
      ) : (
        <p>尚无已登记限制；不代表没有限制。</p>
      )}
    </div>
  )
}

function EngineLabel({ summary }: { summary: AssetCapabilitySummary }) {
  return (
    <span className="asset-capability-engine">
      {summary.engine || '引擎未声明'} {summary.engine_version || '版本未声明'} /{' '}
      {summary.resource.kind === 'asset' ? '历史检查引擎' : `${methodName(summary.method)}（声明）`}
    </span>
  )
}

export function AssetCapabilityDetails({ summary, onOpenReference, busy }: SummaryProps) {
  return (
    <div className="asset-capability-details">
      <p className="asset-capability-history-note">
        “本版本上次通过”仅是历史检查结果；当前环境和文件字节尚未复核，执行前仍须重新核对。
      </p>
      {(summary.engine || summary.resource.kind === 'adaptation') && <EngineLabel summary={summary} />}
      {summary.source_asset && (
        <div className="asset-capability-source">
          <span>源资产固定版本</span>
          <code>{summary.source_asset.version_id}</code>
          {onOpenReference && (
            <button
              type="button"
              className="text-button"
              disabled={busy}
              onClick={() => onOpenReference(summary.source_asset!)}
            >
              查看源资产
            </button>
          )}
        </div>
      )}
      <StageList summary={summary} detailed />
      <Dependencies summary={summary} />
      <Limitations items={summary.limitations} />
      {summary.resource.kind === 'asset' && (
        <section className="asset-capability-adaptations" aria-label="关联引擎适配">
          <strong>固定源版本的引擎适配，{summary.adaptations.total}</strong>
          {summary.adaptations.items.length ? (
            summary.adaptations.items.map((adaptation) => (
              <details key={adaptation.resource.version_id}>
                <summary>
                  <EngineLabel summary={adaptation} />
                  <span>{shown(adaptation.name)}</span>
                </summary>
                <div className="asset-capability-adaptation-body">
                  <div className="asset-capability-source">
                    <code>{adaptation.resource.version_id}</code>
                    {onOpenReference && (
                      <button
                        type="button"
                        className="text-button"
                        disabled={busy}
                        onClick={() => onOpenReference(adaptation.resource)}
                      >
                        查看适配版本
                      </button>
                    )}
                  </div>
                  <StageList summary={adaptation} detailed />
                  <Dependencies summary={adaptation} />
                  <Limitations items={adaptation.limitations} />
                </div>
              </details>
            ))
          ) : (
            <p>此源资产版本尚未登记引擎适配。</p>
          )}
          {summary.adaptations.truncated && <p>摘要仅展示部分适配，请在引擎适配库查看其余记录。</p>}
        </section>
      )}
    </div>
  )
}

export default function AssetCapabilityCard({
  resource,
  summary,
  loading,
  error,
  selected,
  busy,
  onSelect,
  onRetry,
  onOpenReference,
}: {
  resource: Resource
  summary: AssetCapabilitySummary | null
  loading: boolean
  error: string
  selected: boolean
  busy: boolean
  onSelect: () => void
  onRetry: () => void
  onOpenReference: (reference: Reference) => void
}) {
  const assetType = summary?.asset_type || String(resource.data.asset_type || '')
  const typeName = assetTypes[assetType as keyof typeof assetTypes] || '类型未知'
  const format = summary?.format || (resource.kind === 'asset' ? String(resource.data.format || '') : '')
  return (
    <article
      className={`asset-capability-card${selected ? ' selected' : ''}`}
      aria-label={`${shown(resource.name)}能力卡片`}
    >
      <button
        type="button"
        className="asset-capability-select"
        aria-pressed={selected}
        disabled={busy}
        onClick={onSelect}
      >
        <Suspense
          fallback={
            <span className="asset-capability-thumbnail-loading" role="status">
              正在准备缩略图…
            </span>
          }
        >
          <AssetThumbnail
            name={resource.name}
            preview={summary?.preview || null}
            reason={
              loading
                ? '正在读取预览信息…'
                : error
                  ? '能力摘要未读取，暂无法预览'
                  : summary?.preview_reason || '暂无可读预览'
            }
          />
        </Suspense>
        <span className="asset-capability-heading">
          <span className="asset-capability-title">
            <strong>{shown(resource.name)}</strong>
            <small>v{resource.revision}</small>
          </span>
          {resource.description && <span className="asset-capability-description">{resource.description}</span>}
          <span className="registry-chips">
            <span className="registry-chip">{typeName}</span>
            {format && <span className="registry-chip">{format.toUpperCase()}</span>}
            <span className="registry-chip">
              {resource.source.origin === 'official' ? '官方来源声明，未核实' : '自定义'}
            </span>
            {resource.tags.map((tag) => (
              <span className="registry-chip" key={tag}>
                {tag}
              </span>
            ))}
          </span>
        </span>
      </button>
      <div className="asset-capability-card-body">
        {loading ? (
          <p className="asset-capability-loading" role="status">
            <LoaderCircle size={14} className="spin" />
            正在读取历史能力摘要…
          </p>
        ) : error ? (
          <div className="asset-capability-load-error">
            <p>能力摘要未能读取</p>
            <button type="button" className="text-button" onClick={onRetry}>
              <RefreshCw size={13} />
              重试本页
            </button>
          </div>
        ) : summary ? (
          <>
            <div className="asset-capability-engines">
              {(summary.engine || resource.kind === 'adaptation') && <EngineLabel summary={summary} />}{' '}
              {resource.kind === 'asset' &&
                (summary.adaptations.items.length ? (
                  <>
                    {summary.adaptations.items.slice(0, 3).map((item) => (
                      <EngineLabel key={item.resource.version_id} summary={item} />
                    ))}
                    {summary.adaptations.total > 3 && <span>另 {summary.adaptations.total - 3} 条适配</span>}
                  </>
                ) : (
                  <span>尚未登记此版本的引擎适配</span>
                ))}
            </div>
            <StageList summary={summary} />
            {(!!summary.dependencies.files.missing ||
              !!summary.dependencies.files.unsafe ||
              summary.dependencies.interpreter.status === 'missing') && (
              <p className="asset-capability-dependency-line asset-capability-problem">
                {!!(summary.dependencies.files.missing || summary.dependencies.files.unsafe) &&
                  `文件缺失 ${summary.dependencies.files.missing}，不安全 ${summary.dependencies.files.unsafe}`}
                {summary.dependencies.interpreter.status === 'missing' && ' 解释器缺失'}
              </p>
            )}
            <details className="asset-capability-expand">
              <summary>能力、限制与历史证据</summary>
              <p className="asset-capability-history-note">
                历史检查结果，执行前复核环境与文件。已查看文件：缺失 {summary.dependencies.files.missing}，不安全{' '}
                {summary.dependencies.files.unsafe}
                {summary.dependencies.files.truncated && '，尚有未查看项'}；解释器
                {summary.dependencies.interpreter.status === 'missing'
                  ? '缺失'
                  : summary.dependencies.interpreter.status === 'present_unverified'
                    ? '存在未验证'
                    : '未知'}
                ，运行依赖未知。
              </p>
              <AssetCapabilityDetails summary={summary} busy={busy} onOpenReference={onOpenReference} />
            </details>
          </>
        ) : (
          <p>暂无能力摘要，请刷新列表后重试。</p>
        )}
      </div>
    </article>
  )
}
