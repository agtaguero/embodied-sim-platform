import { useCallback, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'
import { useWorkspaceRoute, workspaceHref } from './workspace-navigation'

// Drafts live for this browser session without keeping inactive panels or polls mounted.
const drafts = new Map<string, unknown>()
export function useDataDraft<T>(key: string, initial: T | (() => T)): [T, Dispatch<SetStateAction<T>>] {
  const [value, setValue] = useState<T>(() => drafts.has(key) ? drafts.get(key) as T : typeof initial === 'function' ? (initial as () => T)() : initial)
  const update = useCallback<Dispatch<SetStateAction<T>>>(next => setValue(previous => {
    const value = typeof next === 'function' ? (next as (previous: T) => T)(previous) : next
    drafts.set(key, value)
    return value
  }), [key])
  return [value, update]
}

const returnKeys: Record<string, string> = {jobs: 'job_id', batches: 'batch_id', model: 'plan_id', versions: 'version_id', datasets: 'dataset_id'}
export function DataReturnLink() {
  const {params} = useWorkspaceRoute()
  const view = params.get('return_view') || ''
  if (!Object.hasOwn(returnKeys, view) && view !== 'sources' && view !== 'import') return null
  return <a className="data-return-link" href={workspaceHref('data', view, {[returnKeys[view] || 'asset_id']: params.get('return_id') || undefined})}>← 返回{({jobs: '生成记录', batches: '批次', model: '模型采集计划', versions: '数据版本', datasets: '数据集', sources: '数据来源', import: '导入数据'} as Record<string, string>)[view]}</a>
}
