import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, Link2, LoaderCircle, Plus } from 'lucide-react'
import { api } from '../../shared/api'
import { workspaceHref } from '../../shared/workspace-navigation'
import type { Resource } from './ResourceCenter'

type Plan = {
  snapshot_sha256: string
  files: { path: string; sha256: string; size_bytes: number }[]
  total_bytes: number
  can_add_to_scene: boolean
  can_create_task: boolean
  robot_available: boolean
  reason: string
}
export type BenchmarkReference = {
  asset: Resource
  original: Resource
  scene?: Resource
  task?: Resource
  can_add_to_scene: boolean
  placement_height_m: number
}
const errorText = (cause: unknown) => (cause instanceof Error ? cause.message : '引用失败')
const resourceHref = (resource: Resource, panel = 'overview') =>
  workspaceHref(
    'resources',
    { asset: 'assets', scene: 'scenes', task: 'tasks', adaptation: 'adaptations', instance: 'instances' }[
      resource.kind
    ],
    {
      resource: resource.resource_id,
      version: resource.version_id,
      digest: resource.content_sha256,
      panel,
    },
  )

export default function BenchmarkReferencePanel({
  benchmark,
  identifier,
  onReferenced,
  disabled = false,
  onBusy,
}: {
  benchmark: string
  identifier: string
  onReferenced?: (result: BenchmarkReference) => void
  disabled?: boolean
  onBusy?: (busy: boolean) => void
}) {
  const [plan, setPlan] = useState<Plan | null>(null)
  const [loading, setLoading] = useState(false),
    [busy, setBusy] = useState(false)
  const [error, setError] = useState(''),
    [check, setCheck] = useState<{ base: string } | null>(null)
  const [result, setResult] = useState<BenchmarkReference | null>(null)
  const pending = useRef(false)
  const base = `/benchmark-resources/${benchmark}/assets/${identifier}`
  useEffect(() => {
    setPlan(null)
    setError('')
    setResult(null)
    if (check?.base !== base) {
      setLoading(false)
      return
    }
    const abort = new AbortController()
    setLoading(true)
    void api<Plan>(base + '/reference-plan', { signal: abort.signal })
      .then((value) => {
        if (!abort.signal.aborted) setPlan(value)
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setError(errorText(cause))
      })
      .finally(() => {
        if (!abort.signal.aborted) setLoading(false)
      })
    return () => abort.abort()
  }, [base, check])
  const create = async (createTask: boolean) => {
    if (!plan || pending.current || disabled) return
    pending.current = true
    setBusy(true)
    onBusy?.(true)
    setError('')
    try {
      const saved = await api<BenchmarkReference>(base + '/references', {
        method: 'POST',
        body: JSON.stringify({ snapshot_sha256: plan.snapshot_sha256, create_task: createTask }),
      })
      setResult(saved)
      onReferenced?.(saved)
    } catch (cause) {
      setError(errorText(cause))
    } finally {
      pending.current = false
      setBusy(false)
      onBusy?.(false)
    }
  }
  return (
    <section className="benchmark-section benchmark-reference" aria-label="引用 Benchmark 资产">
      <h3>引用到自建场景</h3>
      <p>固定保存官方文件及依赖。后续场景、任务和实例引用同一版本；官方安装更新不会改变已保存的任务。</p>
      {loading && <p role="status">正在检查依赖和场景适配…</p>}
      {plan && (
        <>
          <p>{plan.reason}</p>
          <small>
            {plan.files.length} 个文件 · {(plan.total_bytes / 1024 ** 2).toFixed(1)} MiB · 尚未原生验证
          </small>
          <div className="registry-actions">
            <button
              className="button secondary"
              disabled={busy || disabled || (!!onReferenced && !plan.can_add_to_scene)}
              onClick={() => void create(false)}
            >
              {busy ? <LoaderCircle size={14} className="spin" /> : <Link2 size={14} />}
              {onReferenced ? '引用并加入场景草稿' : '保存固定资产引用'}
            </button>
            {!onReferenced && (
              <button
                className="button primary"
                disabled={busy || disabled || !plan.can_create_task || !plan.robot_available}
                onClick={() => void create(true)}
              >
                <Plus size={14} />
                创建场景与推物任务
              </button>
            )}
          </div>
          {plan.can_create_task && !plan.robot_available && (
            <p role="status">推物模板的 Panda 模型尚未安装；可先保存资产引用。</p>
          )}
          {!onReferenced && (
            <p className="registry-section-note">
              推物模板使用完整 Panda 机器人、平面和目标区域。创建后可编辑场景，采样固定初态，再进行配置试运行。
            </p>
          )}
        </>
      )}
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      {!loading && !busy && (
        <button className="button secondary" disabled={disabled} onClick={() => setCheck({ base })}>
          {check?.base === base ? '重新检查引用' : '检查固定引用'}
        </button>
      )}
      {result && (
        <div className="registry-notice" role="status">
          <p>
            {result.task
              ? '已创建独立场景和新任务。下一步采样原生初态，再试运行。'
              : onReferenced
                ? '固定资产已加入场景草稿；保存新版本后生效。'
                : '已保存固定引用，可在场景编辑器的资产版本库中选用。'}
          </p>
          <div className="registry-actions">
            <a className="button secondary" href={resourceHref(result.asset)}>
              查看固定资产 <ArrowUpRight size={14} />
            </a>
            {result.scene && (
              <a className="button secondary" href={resourceHref(result.scene, 'configure')}>
                编辑自建场景
              </a>
            )}
            {result.task && (
              <a className="button primary" href={resourceHref(result.task, 'validate')}>
                采样实例并试运行 <ArrowUpRight size={14} />
              </a>
            )}
          </div>
        </div>
      )}
    </section>
  )
}
