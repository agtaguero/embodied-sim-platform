// A reload can replay admission for this exact session. Its control token stays in memory.
type QueuedCapture = {
  id: string
  key: string
  body: string
  protocol: string
  recipe: string
  device: string
}
const slot = 'sim-platform.capture.queued'

export function readQueuedCapture(): QueuedCapture | null {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(slot) || 'null')
    if (
      value &&
      /^cap-[a-f0-9]{32}$/.test(value.id) &&
      typeof value.key === 'string' &&
      value.key.length <= 128 &&
      typeof value.body === 'string' &&
      typeof value.protocol === 'string' &&
      typeof value.recipe === 'string' &&
      typeof value.device === 'string'
    )
      return value
  } catch {
    // Storage can be unavailable in private browsing.
  }
  return null
}

export function rememberQueuedCapture(value: QueuedCapture | null) {
  try {
    if (value) window.sessionStorage.setItem(slot, JSON.stringify(value))
    else window.sessionStorage.removeItem(slot)
  } catch {
    // The current page still owns its in-memory session.
  }
}
