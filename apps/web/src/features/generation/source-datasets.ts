import { useEffect, useState } from 'react'
import { api } from '../../shared/api'

type SourceRecipe = { method: string; source_kind?: string }
export const needsDataset = (recipe?: SourceRecipe) =>
  !!recipe &&
  (recipe.source_kind === 'dataset' || (recipe.method === 'DEMO_AUGMENT' && recipe.source_kind !== 'official'))

type Source = { id: string; task_id: string; split: 'TRAIN' | 'DEV'; accepted_episodes: number }
type Page = { items: Source[]; pages: number }
const empty: Source[] = []

export function useSourceDatasets(tasks: string[], refreshToken = 0) {
  const key = JSON.stringify([...new Set(tasks)].sort())
  const [result, setResult] = useState({ key: '', items: empty, error: '' })
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    async function load() {
      const rows = new Map<string, Source>()
      for (const task of JSON.parse(key) as string[]) {
        let page = 1
        let pages = 1
        while (page <= pages && !controller.signal.aborted) {
          const params = new URLSearchParams({ task_id: task, page: String(page) })
          const result = await api<Page>(`/generation-source-datasets?${params}`, { signal: controller.signal })
          for (const item of result.items) rows.set(item.id, item)
          pages = result.pages
          page++
        }
      }
      if (!controller.signal.aborted) setResult({ key, items: [...rows.values()], error: '' })
    }
    if (key !== '[]')
      void load().catch((reason: unknown) => {
        if (!controller.signal.aborted)
          setResult({ key, items: empty, error: reason instanceof Error ? reason.message : '请求失败' })
      })
    return () => controller.abort()
  }, [key, refreshToken, attempt])
  return {
    items: result.key === key ? result.items : empty,
    error: result.key === key ? result.error : '',
    refresh: () => setAttempt((value) => value + 1),
  }
}
