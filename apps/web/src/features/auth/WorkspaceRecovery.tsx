import { useEffect, useState } from 'react'
import { api, AUTH_REQUIRED_EVENT } from '../../shared/api'

/** Recheck access once after a render/import failure, using the normal login gate. */
export default function WorkspaceRecovery() {
  const [status, setStatus] = useState<'checking' | 'ready' | 'unreachable'>('checking')
  const [error, setError] = useState('')

  useEffect(() => {
    const controller = new AbortController()
    let active = true
    api<{ authenticated: boolean }>('/auth/session', { signal: controller.signal })
      .then((session) => {
        if (!active) return
        if (!session.authenticated)
          window.dispatchEvent(new CustomEvent(AUTH_REQUIRED_EVENT, { detail: { reloadAfterLogin: true } }))
        else setStatus('ready')
      })
      .catch((reason: Error) => {
        if (active) {
          setError(reason.message)
          setStatus('unreachable')
        }
      })
    return () => {
      active = false
      controller.abort()
    }
  }, [])

  return (
    <main className="access-gate">
      <section className="access-panel">
        <div className="access-card" role="alert">
          <h1>当前页面未能加载</h1>
          <p>页面资源加载失败或出现错误。</p>
          {status === 'checking' && <p role="status">正在检查登录状态…</p>}
          {status === 'ready' && <p>登录仍然有效。请重新加载当前页面；若仍失败，请稍后再试。</p>}
          {status === 'unreachable' && <p>无法确认登录状态：{error}</p>}
          <button className="button primary" type="button" onClick={() => window.location.reload()}>
            重新加载当前页面
          </button>
        </div>
      </section>
    </main>
  )
}
