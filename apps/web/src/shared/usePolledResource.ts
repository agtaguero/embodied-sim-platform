import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from './api'

type Options<T> = {
  enabled?: boolean
  intervalMs?: number
  refreshToken?: number
  pollWhile?: (value: T) => boolean
  read?: (path: string, signal: AbortSignal, previous?: T) => Promise<T>
}

/** One request at a time; schedule from completion, and ignore disposed responses. */
export function usePolledResource<T>(
  path: string,
  { enabled = true, intervalMs = 0, refreshToken = 0, pollWhile, read }: Options<T> = {},
) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(enabled)
  const [refreshing, setRefreshing] = useState(false)
  const lastResponse = useRef<T | undefined>(undefined)
  const resourcePath = useRef(path)
  const refreshRef = useRef<(requestPath?: string) => Promise<void>>(async () => {})
  const refresh = useCallback((requestPath?: string) => refreshRef.current(requestPath), [])

  useEffect(() => {
    if (resourcePath.current !== path) {
      resourcePath.current = path
      lastResponse.current = undefined
      setData(null)
      setError('')
    }
    if (!enabled) {
      refreshRef.current = async () => {}
      setLoading(false)
      setRefreshing(false)
      return
    }
    let disposed = false,
      timer = 0
    let controller: AbortController | null = null
    let pending: Promise<void> | null = null
    let queuedPath: string | null = null
    const refreshWaiters = new Set<() => void>()
    const settle = (waiters: (() => void)[]) =>
      waiters.forEach((resolve) => {
        refreshWaiters.delete(resolve)
        resolve()
      })
    const poll = (requestPath = path): Promise<void> => {
      if (disposed) return Promise.resolve()
      if (pending) return pending
      window.clearTimeout(timer)
      controller = new AbortController()
      setLoading(lastResponse.current === undefined)
      setRefreshing(true)
      pending = (async () => {
        // Resources with a completion predicate stop on errors until explicitly retried.
        let again = !pollWhile
        try {
          const signal = controller!.signal
          const value = read
            ? await read(requestPath, signal, lastResponse.current)
            : await api<T>(requestPath, { signal })
          if (disposed || queuedPath !== null) return
          lastResponse.current = value
          setData(value)
          setError('')
          again = !pollWhile || pollWhile(value)
        } catch (reason) {
          if (!disposed && queuedPath === null) setError(reason instanceof Error ? reason.message : '请求失败')
        } finally {
          pending = null
          if (disposed) {
            settle([...refreshWaiters])
          } else if (queuedPath !== null) {
            const nextPath = queuedPath
            queuedPath = null
            // Every explicit caller waits for the final displayable result,
            // including callers whose request was superseded more than once.
            void poll(nextPath)
          } else {
            setLoading(false)
            setRefreshing(false)
            settle([...refreshWaiters])
            if (intervalMs > 0 && again) timer = window.setTimeout(() => void poll(), intervalMs)
          }
        }
      })()
      return pending
    }
    refreshRef.current = (requestPath = path) => {
      if (disposed) return Promise.resolve()
      return new Promise((resolve) => {
        refreshWaiters.add(resolve)
        if (!pending) {
          void poll(requestPath)
          return
        }
        // Merge explicit refreshes behind the current request. Keep a special query
        // (e.g. refresh=true) when a later caller requests only the ordinary path.
        if (queuedPath === null || queuedPath === path || requestPath !== path) queuedPath = requestPath
      })
    }
    void poll()
    return () => {
      disposed = true
      controller?.abort()
      window.clearTimeout(timer)
      settle([...refreshWaiters])
    }
  }, [path, enabled, intervalMs, refreshToken, pollWhile, read])

  return { data, setData, error, loading, refreshing, refresh }
}
