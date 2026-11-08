export type LiberoTaskPage = 'list' | 'new' | 'detail'

export function liberoTaskPage(params: URLSearchParams): LiberoTaskPage {
  if (params.get('execution')) return 'detail'
  if (params.get('page') === 'new' || params.get('plan')) return 'new'
  if (!params.get('page') && params.get('model')) return 'new'
  return 'list'
}

export function taskOffset(raw: string | null, size = 20): number {
  const value = Number(raw || 0)
  return Number.isSafeInteger(value) && value >= 0 ? Math.floor(value / size) * size : 0
}
