import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Box, KeyRound, LogOut } from 'lucide-react'
import { api, AUTH_REQUIRED_EVENT } from '../../shared/api'
import './AccessGate.css'

type Access = 'checking' | 'required' | 'ready' | 'unreachable'

/** Shows the workbench only with a session; the token itself never reaches page storage. */
export default function AccessGate({ children }: { children: ReactNode }) {
  const [access, setAccess] = useState<Access>('checking')
  const [token, setToken] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let active = true
    api<{ authenticated: boolean }>('/auth/session')
      .then((value) => {
        if (active) setAccess(value.authenticated ? 'ready' : 'required')
      })
      .catch((reason: Error) => {
        if (active) {
          setError(reason.message)
          setAccess('unreachable')
        }
      })
    return () => {
      active = false
    }
  }, [attempt])

  useEffect(() => {
    const required = () => setAccess('required')
    window.addEventListener(AUTH_REQUIRED_EVENT, required)
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, required)
  }, [])

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await api('/auth/login', { method: 'POST', body: JSON.stringify({ token }) })
      setToken('')
      setAccess('ready')
    } catch (reason) {
      setError((reason as Error).message)
    } finally {
      setBusy(false)
    }
  }

  if (access === 'ready') return <>{children}</>
  return (
    <main className="access-gate">
      <form className="access-card" onSubmit={(event) => void submit(event)} aria-label="平台登录">
        <div className="access-brand" aria-hidden="true">
          <span className="brand-mark">
            <Box size={21} strokeWidth={1.65} />
          </span>
          <span>
            <strong>
              SIM<span>LAB</span>
            </strong>
            <small>具身仿真工作台</small>
          </span>
        </div>
        <h1>
          <KeyRound size={20} />
          本地仿真工作台
        </h1>
        {access === 'checking' && <p role="status">正在检查登录状态…</p>}
        {access === 'unreachable' && (
          <p className="access-error" role="alert">
            无法连接平台服务：{error}
            <button
              type="button"
              className="text-button"
              onClick={() => {
                setError('')
                setAccess('checking')
                setAttempt((value) => value + 1)
              }}
            >
              重试
            </button>
          </p>
        )}
        {access === 'required' && (
          <>
            <p>
              请输入平台访问令牌。令牌由部署方提供，或位于数据根目录的 <code>auth-token</code> 文件。
            </p>
            <label>
              访问令牌
              <input
                type="password"
                autoComplete="current-password"
                value={token}
                disabled={busy}
                onChange={(event) => setToken(event.target.value)}
                aria-label="访问令牌"
                required
              />
            </label>
            {error && (
              <p className="access-error" role="alert">
                {error}
              </p>
            )}
            <button className="button primary" type="submit" disabled={busy || !token}>
              {busy ? '正在登录…' : '登录'}
            </button>
          </>
        )}
      </form>
    </main>
  )
}

export function LogoutButton({ onError }: { onError: (message: string) => void }) {
  const [busy, setBusy] = useState(false)
  const logout = async () => {
    setBusy(true)
    try {
      await api('/auth/logout', { method: 'POST' })
      window.dispatchEvent(new Event(AUTH_REQUIRED_EVENT))
    } catch (reason) {
      onError(`退出登录失败，会话仍可能有效：${reason instanceof Error ? reason.message : '请求失败，请重试'}`)
    } finally {
      setBusy(false)
    }
  }
  return (
    <button
      type="button"
      className="icon-button"
      aria-label="退出登录"
      title="退出登录"
      disabled={busy}
      onClick={() => void logout()}
    >
      <LogOut size={15} />
    </button>
  )
}
