export type ResourcePageResult<T> = { items: T[]; total: number; page: number; total_pages: number }

/**
 * Reads every page of one resource listing. Offset paging shifts when a record is
 * created or deleted between requests, so any drift in the total, page numbers or
 * identities fails instead of silently duplicating or dropping a resource.
 */
export async function loadAllResourcePages<T extends { resource_id: string }>(
  fetchPage: (page: number) => Promise<ResourcePageResult<T>>,
): Promise<T[]> {
  const rows: T[] = [],
    ids = new Set<string>()
  let total = -1,
    pages = 1
  for (let page = 1; page <= pages; page++) {
    const result = await fetchPage(page)
    if (
      result.page !== page ||
      !Number.isSafeInteger(result.total) ||
      result.total < 0 ||
      (total >= 0 && result.total !== total)
    )
      throw new Error('资源列表在读取期间发生变化，请刷新重试')
    total = result.total
    pages = result.total_pages
    for (const row of result.items) {
      if (ids.has(row.resource_id)) throw new Error('资源列表在读取期间发生变化，请刷新重试')
      ids.add(row.resource_id)
      rows.push(row)
    }
  }
  if (rows.length !== total) throw new Error('资源列表在读取期间发生变化，请刷新重试')
  return rows
}
