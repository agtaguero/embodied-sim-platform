import { useMemo } from 'react'
import { api } from '../../shared/api'
import { usePolledResource } from '../../shared/usePolledResource'

export type CatalogRefreshReceipt = {
  id: string
  outcome: 'running' | 'complete' | 'partial' | 'failed'
  completed_at: string | null
  error?: string
}

type Snapshot = {
  catalog_status: {
    state: string
    refreshing: boolean
    checked_at?: string | null
    error?: string | null
    evidence_unavailable?: boolean
    explicit_refresh?: CatalogRefreshReceipt
  }
  catalog_revision?: string
}

type Unchanged<T extends Snapshot> = {
  unchanged: true
  catalog_revision: string
  catalog_status: T['catalog_status']
}

export const catalogPath = '/generation-recipes?background=true'
const refreshPath = catalogPath + '&refresh=true'
const staleReadLimit = 12
export const catalogPending = (catalog: Snapshot) =>
  catalog.catalog_status.state === 'loading' || catalog.catalog_status.refreshing

async function readCatalog<T extends Snapshot>(path: string, signal: AbortSignal, previous?: T): Promise<T> {
  const revision = previous?.catalog_revision
  const url = revision ? path + '&known_revision=' + encodeURIComponent(revision) : path
  const response = await api<T | Unchanged<T>>(url, { signal })
  if ('unchanged' in response) {
    if (!previous || response.catalog_revision !== revision) throw new Error('配方目录版本不匹配，请刷新目录')
    return { ...previous, catalog_status: response.catalog_status }
  }
  return response
}

const checkedAt = (catalog?: Snapshot) => Date.parse(catalog?.catalog_status.checked_at || '') || -Infinity

function readError<T extends Snapshot>(catalog: T, error: string): T {
  return {
    ...catalog,
    catalog_status: {
      ...catalog.catalog_status,
      state: 'error',
      refreshing: false,
      evidence_unavailable: false,
      error,
    },
  }
}

function checking<T extends Snapshot>(catalog: T): T {
  return { ...catalog, catalog_status: { ...catalog.catalog_status, refreshing: true, error: null } }
}

function catalogReader<T extends Snapshot>() {
  let waiting: { receiptId?: string; checkedAt: number; revision?: string; staleReads: number } | null = null
  return async (path: string, signal: AbortSignal, previous?: T): Promise<T> => {
    let catalog: T
    try {
      catalog = await readCatalog(path, signal, previous)
    } catch (error) {
      if (signal.aborted || !waiting || !previous) throw error
      waiting = null
      return readError(previous, error instanceof Error ? error.message : '目录读取失败')
    }
    if (signal.aborted) return catalog
    const status = catalog.catalog_status
    const receipt = status.explicit_refresh
    if (path === refreshPath) {
      waiting = (receipt ? receipt.outcome === 'running' : status.refreshing)
        ? {
            receiptId: receipt?.id,
            checkedAt: Math.max(checkedAt(previous), checkedAt(catalog)),
            revision: catalog.catalog_revision,
            staleReads: 0,
          }
        : null
      return waiting ? checking(previous && checkedAt(previous) > checkedAt(catalog) ? previous : catalog) : catalog
    }
    if (!waiting) return catalog
    if (waiting.receiptId) {
      if (receipt?.id === waiting.receiptId) {
        if (receipt.outcome !== 'running' && receipt.completed_at) {
          waiting = null
          return receipt.error ? readError(catalog, receipt.error) : catalog
        }
        waiting.staleReads = 0
        return checking(previous ?? catalog)
      }
    } else if (!receipt) {
      // A pre-receipt server can still report later verified evidence or a settled failure on the same snapshot.
      if (status.refreshing) return checking(catalog)
      if (
        checkedAt(catalog) > waiting.checkedAt ||
        (status.state === 'error' && waiting.revision && catalog.catalog_revision === waiting.revision)
      ) {
        waiting = null
        return catalog
      }
    }

    // Catalog revisions belong to a process. Keep the last observed rows until the requested scan settles.
    const lastChecked = previous ?? catalog
    waiting.staleReads += 1
    if (waiting.staleReads >= staleReadLimit) {
      waiting = null
      return readError(lastChecked, '暂未读到刷新结果，仍显示上次检查')
    }
    return checking(lastChecked)
  }
}

export function useGenerationCatalog<T extends Snapshot>(refreshToken: number, enabled = true) {
  const read = useMemo(() => (enabled ? catalogReader<T>() : readCatalog<T>), [enabled])
  return usePolledResource<T>(catalogPath, {
    enabled,
    intervalMs: 2000,
    refreshToken,
    pollWhile: catalogPending,
    read,
  })
}
