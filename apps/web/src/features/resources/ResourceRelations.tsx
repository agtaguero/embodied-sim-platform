import { useEffect, useEffectEvent, useState } from 'react'
import { api } from '../../shared/api'
import type { Reference, Resource } from './ResourceCenter'
import { sameReference } from '../generation/generation-navigation'
import { shown } from '../../shared/display'

type Edge = { reference: Reference; label: string }
type Usage = { source: Reference; path: string }
type ExternalUsage = { owner_kind: string; owner_id: string; version_id: string }
type Props = {
  resource: Resource
  busy: boolean
  onOpen: (reference: Reference) => void
  onTrial: (id: string, composed?: boolean) => void
}
const names: Record<string, string> = {
  asset: '资产',
  adaptation: '引擎适配',
  scene: '场景',
  task: '任务',
  instance: '实例',
}
const failure = (error: unknown) => (error instanceof Error ? error.message : '读取关联资源失败')
const ref = (value: unknown): value is Reference =>
  !!value &&
  typeof value === 'object' &&
  ['kind', 'resource_id', 'version_id', 'content_sha256'].every(
    (key) => typeof (value as Record<string, unknown>)[key] === 'string',
  )
const asRef = (resource: Resource): Reference => ({
  kind: resource.kind,
  resource_id: resource.resource_id,
  version_id: resource.version_id,
  content_sha256: resource.content_sha256,
})

export function resourceDependencies(resource: Resource): Edge[] {
  const edges: Edge[] = []
  const add = (value: unknown, label: string) => {
    if (ref(value)) edges.push({ reference: value, label })
  }
  if (resource.kind === 'adaptation') add(resource.data.asset, '适配的资产')
  if (resource.kind === 'task') add(resource.data.scene, '使用的场景')
  if (resource.kind === 'instance') add(resource.data.task, '所属任务')
  if (resource.kind === 'scene' && Array.isArray(resource.data.objects))
    for (const node of resource.data.objects) {
      add(node.asset, `场景节点 ${node.node_id}，资产`)
      add(node.adaptation, `场景节点 ${node.node_id}，引擎适配`)
    }
  if (resource.derived_from) add(resource.derived_from, '派生来源')
  return edges
}

async function resolve(reference: Reference, signal: AbortSignal) {
  const resource = await api<Resource>(
    `/resources/${encodeURIComponent(reference.resource_id)}/versions/${encodeURIComponent(reference.version_id)}`,
    { signal },
  )
  if (!sameReference(resource, reference)) throw new Error('固定引用身份不匹配，未替换为其他版本')
  return resource
}

export function ResourceReferenceLink({
  reference,
  label,
  busy,
  onOpen,
}: {
  reference: Reference
  label?: string
  busy: boolean
  onOpen: Props['onOpen']
}) {
  const [resource, setResource] = useState<Resource | null>(null)
  const [error, setError] = useState('')
  const { kind, resource_id: resourceId, version_id: versionId, content_sha256: contentSha256 } = reference
  useEffect(() => {
    const controller = new AbortController()
    setResource(null)
    setError('')
    const pinned = { kind, resource_id: resourceId, version_id: versionId, content_sha256: contentSha256 }
    void resolve(pinned, controller.signal)
      .then((value) => {
        if (!controller.signal.aborted) setResource(value)
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setError(failure(cause))
      })
    return () => controller.abort()
  }, [kind, resourceId, versionId, contentSha256])
  return (
    <div className="resource-relation-card">
      <span>{label || names[reference.kind]}</span>
      {error ? (
        <p className="registry-error" role="alert">
          {error}
          <br />
          <code>{reference.version_id}</code>
        </p>
      ) : (
        <button type="button" className="text-button" disabled={busy || !resource} onClick={() => onOpen(reference)}>
          {resource ? `${shown(resource.name)} / v${resource.revision}` : '正在读取固定版本…'}
        </button>
      )}
    </div>
  )
}

export default function ResourceRelations({ resource, busy, onOpen, onTrial }: Props) {
  const [incoming, setIncoming] = useState<Usage[]>([])
  const [external, setExternal] = useState<ExternalUsage[]>([])
  const [chain, setChain] = useState<Resource[]>([])
  const [loading, setLoading] = useState(true),
    [error, setError] = useState('')
  const [page, setPage] = useState(1),
    [dependencyPage, setDependencyPage] = useState(1)
  const dependencies = resourceDependencies(resource)
  const loadRelations = useEffectEvent(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    setIncoming([])
    setExternal([])
    setChain([])
    setPage(1)
    setDependencyPage(1)
    const load = async () => {
      const value = await api<{ items: Usage[]; external_items: ExternalUsage[] }>(
        `/resources/${encodeURIComponent(resource.resource_id)}/references?version_id=${encodeURIComponent(resource.version_id)}`,
        { signal: controller.signal },
      )
      if (controller.signal.aborted) return
      setIncoming(value.items)
      setExternal(value.external_items || [])
      const parents: Resource[] = []
      let current = resource
      // The containment chain is instance -> task -> scene. Assets branch from the scene.
      for (let depth = 0; depth < 2; depth++) {
        const parent =
          current.kind === 'instance' ? current.data.task : current.kind === 'task' ? current.data.scene : null
        if (!ref(parent)) break
        current = await resolve(parent, controller.signal)
        parents.push(current)
      }
      if (!controller.signal.aborted) setChain(parents.reverse())
    }
    void load()
      .catch((cause) => {
        if (!controller.signal.aborted) setError(failure(cause))
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  })
  useEffect(() => loadRelations(), [resource.resource_id, resource.version_id, resource.content_sha256])
  const pages = Math.max(1, Math.ceil(incoming.length / 10)),
    dependencyPages = Math.max(1, Math.ceil(dependencies.length / 10))
  const externalNames: Record<string, string> = {
    resource_trial: '配置试运行',
    composed_task_trial: '组合任务试运行',
    asset_inspection: '资源检查',
    resource_evaluation_plan: '模型评测计划',
    resource_evaluation_run: '模型评测运行',
    resource_generation_plan: '数据生成计划',
  }
  return (
    <section className="resource-relations" aria-label="资源版本关系">
      <p>
        以下关系只对应当前 v{resource.revision}
        。一个场景可以复用到多个任务，一个任务可以采样多个实例；更新上游资源不会替换已有固定引用。
      </p>
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      {chain.length > 0 && (
        <nav className="resource-chain" aria-label="场景任务实例链">
          {chain.map((parent) => (
            <span key={parent.version_id}>
              <button className="text-button" disabled={busy} onClick={() => onOpen(asRef(parent))}>
                {names[parent.kind]}：{shown(parent.name)} / v{parent.revision}
              </button>
              <span aria-hidden="true"> → </span>
            </span>
          ))}
          <strong>
            {names[resource.kind]}：{shown(resource.name)} / v{resource.revision}
          </strong>
        </nav>
      )}
      <h3>使用的资源</h3>
      <div className="resource-relation-grid">
        {dependencies.slice((dependencyPage - 1) * 10, dependencyPage * 10).map((edge, index) => (
          <ResourceReferenceLink key={`${edge.reference.version_id}-${index}`} {...edge} busy={busy} onOpen={onOpen} />
        ))}
      </div>
      {!dependencies.length && <p>此版本没有上游资源引用。</p>}
      {dependencyPages > 1 && (
        <div className="registry-pagination">
          <span>
            第 {dependencyPage} / {dependencyPages} 页
          </span>
          <button
            className="button secondary"
            disabled={busy || dependencyPage <= 1}
            onClick={() => setDependencyPage((value) => value - 1)}
          >
            上一页
          </button>
          <button
            className="button secondary"
            disabled={busy || dependencyPage >= dependencyPages}
            onClick={() => setDependencyPage((value) => value + 1)}
          >
            下一页
          </button>
        </div>
      )}
      <h3>使用此版本的资源</h3>
      {loading ? (
        <p role="status">正在读取当前版本的关联…</p>
      ) : (
        !incoming.length && <p>当前没有其他资源直接引用此版本。</p>
      )}
      <div className="resource-relation-grid">
        {incoming.slice((page - 1) * 10, page * 10).map((usage, index) => (
          <ResourceReferenceLink
            key={`${usage.source.version_id}-${index}`}
            reference={usage.source}
            label={`${names[usage.source.kind]} / ${usage.path === 'derived_from' ? '派生副本' : '固定引用当前版本'}`}
            busy={busy}
            onOpen={onOpen}
          />
        ))}
      </div>
      {pages > 1 && (
        <div className="registry-pagination">
          <span>
            第 {page} / {pages} 页，{incoming.length} 项
          </span>
          <button
            className="button secondary"
            disabled={busy || page <= 1}
            onClick={() => setPage((value) => value - 1)}
          >
            上一页
          </button>
          <button
            className="button secondary"
            disabled={busy || page >= pages}
            onClick={() => setPage((value) => value + 1)}
          >
            下一页
          </button>
        </div>
      )}
      <details>
        <summary>验证与作业引用（{external.length}）</summary>
        {external.map((item) => (
          <div className="resource-relation-card" key={`${item.owner_kind}-${item.owner_id}`}>
            <span>{externalNames[item.owner_kind] || item.owner_kind}</span>
            <code>{item.owner_id}</code>
            {['resource_trial', 'composed_task_trial'].includes(item.owner_kind) && (
              <button
                className="text-button"
                disabled={busy}
                onClick={() => onTrial(item.owner_id, item.owner_kind === 'composed_task_trial')}
              >
                查看试运行记录
              </button>
            )}
          </div>
        ))}
      </details>
    </section>
  )
}
