import { api } from '../../shared/api'
import { usePolledResource } from '../../shared/usePolledResource'

type Snapshot = {
  catalog_status: { state: string; refreshing: boolean }
  catalog_revision?: string
}

type Unchanged<T extends Snapshot> = {
  unchanged: true
  catalog_revision: string
  catalog_status: T['catalog_status']
}

export const catalogPath = '/generation-recipes?background=true'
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

export function useGenerationCatalog<T extends Snapshot>(refreshToken: number, enabled = true) {
  return usePolledResource<T>(catalogPath, {
    enabled,
    intervalMs: 2000,
    refreshToken,
    pollWhile: catalogPending,
    read: readCatalog,
  })
}
