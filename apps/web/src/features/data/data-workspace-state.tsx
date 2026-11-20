import { useCallback, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import { useWorkspaceRoute, workspaceHref, normalizeDataRoute } from '../../shared/workspace-navigation'
import type { WorkspaceRoute } from '../../shared/workspace-navigation'

// Drafts live for this browser session without keeping inactive panels or polls mounted.
const drafts = new Map<string, unknown>()
export function useDataDraft<T>(key: string, initial: T | (() => T)): [T, Dispatch<SetStateAction<T>>] {
  const [value, setValue] = useState<T>(() =>
    drafts.has(key) ? (drafts.get(key) as T) : typeof initial === 'function' ? (initial as () => T)() : initial,
  )
  const update = useCallback<Dispatch<SetStateAction<T>>>(
    (next) =>
      setValue((previous) => {
        const value = typeof next === 'function' ? (next as (previous: T) => T)(previous) : next
        drafts.set(key, value)
        return value
      }),
    [key],
  )
  return [value, update]
}

const returnKeys: Record<string, string> = {
  jobs: 'job_id',
  batches: 'batch_id',
  model: 'plan_id',
  versions: 'version_id',
  datasets: 'dataset_id',
}
export function dataReturnParams(route: WorkspaceRoute): Record<string, string> {
  if (route.section !== 'data') return {}
  const values = Object.fromEntries(route.params)
  let target = workspaceHref('data', route.view, values)
  // Preserve the previous level even when a pasted, deeply nested URL is too large.
  if (target.length > 16000) {
    delete values.return_to
    target = workspaceHref('data', route.view, values)
  }
  return { return_to: target }
}

export function dataReturnTarget(params: URLSearchParams): { href: string; label: string } | null {
  const target = params.get('return_to')
  if (target && target.length <= 20000) {
    const match = /^#\/data\/([a-z]+)(?:\?(.*))?$/.exec(target)
    if (match) {
      const route = normalizeDataRoute(match[1], new URLSearchParams(match[2] || ''))
      const label = (
        { create: '新建生成', tasks: '生成任务', datasets: '数据集', sources: '来源管理' } as Record<string, string>
      )[route.view]
      if (label)
        return {
          href: workspaceHref('data', route.view, Object.fromEntries(route.params)),
          label: route.view === 'create' && route.params.get('method') === 'choose' ? '任务目录' : label,
        }
    }
  }
  const view = params.get('return_view') || ''
  if (!Object.hasOwn(returnKeys, view) && !['sources', 'import', 'tasks', 'create'].includes(view)) return null
  return {
    href: workspaceHref('data', view, { [returnKeys[view] || 'asset_id']: params.get('return_id') || undefined }),
    label: (
      {
        jobs: '生成任务',
        batches: '生成批次',
        model: '模型采集计划',
        versions: '数据版本',
        datasets: '数据集',
        sources: '来源管理',
        import: '导入数据',
        tasks: '生成任务',
        create: '新建生成',
      } as Record<string, string>
    )[view],
  }
}
export function DataReturnLink() {
  const { params } = useWorkspaceRoute()
  const target = dataReturnTarget(params)
  return target ? (
    <a className="data-return-link" href={target.href}>
      ← 返回{target.label}
    </a>
  ) : null
}
