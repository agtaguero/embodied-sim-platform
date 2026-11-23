import { createContext, useContext, useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Box, Eye, EyeOff, LogOut } from 'lucide-react'
import { api, AUTH_REQUIRED_EVENT } from '../../shared/api'
import { rememberQueuedCapture } from '../../shared/pending-capture'
import './AccessGate.css'

type Access = 'checking' | 'required' | 'ready' | 'unreachable'
type Session = {
  authenticated: boolean
  mode?: 'oidc'
  project?: string
  can_register_resources?: boolean
  projects?: { id: string; name: string; origin: string }[]
}
const IdentityContext = createContext<Session | null>(null)

/** Shows the workbench only with a session; the token itself never reaches page storage. */
export default function AccessGate({ children }: { children: ReactNode }) {
  const [access, setAccess] = useState<Access>('checking')
  const [session, setSession] = useState<Session | null>(null)
  const [token, setToken] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const [showToken, setShowToken] = useState(false)

  useEffect(() => {
    let active = true
    api<Session>('/auth/session')
      .then((value) => {
        if (active) {
          setSession(value)
          setAccess(value.authenticated ? 'ready' : 'required')
        }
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
    const required = () => {
      rememberQueuedCapture(null)
      setAccess('required')
    }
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

  if (access === 'ready') return <IdentityContext.Provider value={session}>{children}</IdentityContext.Provider>
  return (
    <main className="access-gate">
      <section className="access-panel">
        <form className="access-card" onSubmit={(event) => void submit(event)} aria-label="平台登录">
          <div className="access-brand">
            <span className="brand-mark">
              <Box size={14} strokeWidth={2} />
            </span>
            <strong>SimLab</strong>
          </div>
          <div>
            <h1>登录</h1>
            {access === 'checking' && <p role="status">正在检查登录状态…</p>}
            {access === 'required' && (
              <p>
                使用部署方提供的令牌，或数据根目录下 <code>auth-token</code> 文件中的令牌。
              </p>
            )}
          </div>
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
              <label className="access-field">
                <span>访问令牌</span>
                <span className="access-input">
                  <input
                    type={showToken ? 'text' : 'password'}
                    autoComplete="current-password"
                    spellCheck={false}
                    value={token}
                    disabled={busy}
                    onChange={(event) => setToken(event.target.value)}
                    aria-label="访问令牌"
                    required
                  />
                  <button
                    type="button"
                    className="icon-button"
                    aria-label={showToken ? '隐藏令牌' : '显示令牌'}
                    aria-pressed={showToken}
                    onClick={() => setShowToken((value) => !value)}
                  >
                    {showToken ? <EyeOff size={16} /> : <Eye size={16} />}
                  </button>
                </span>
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
      </section>
    </main>
  )
}

export function useResourceRegistrationAllowed() {
  const session = useContext(IdentityContext)
  return session?.mode !== 'oidc' || session.can_register_resources !== false
}

export function ProjectSelector() {
  const session = useContext(IdentityContext)
  if (session?.mode !== 'oidc' || !session.projects?.length) return null
  return (
    <label className="project-switch">
      <span>项目</span>
      <select
        aria-label="当前项目"
        value={session.project}
        onChange={(event) => {
          const project = session.projects?.find((item) => item.id === event.target.value)
          if (project) window.location.assign(project.origin)
        }}
      >
        {session.projects.map((project) => (
          <option key={project.id} value={project.id}>
            {project.name}
          </option>
        ))}
      </select>
    </label>
  )
}

export function LogoutButton({ onError }: { onError: (message: string) => void }) {
  const [busy, setBusy] = useState(false)
  const logout = async () => {
    setBusy(true)
    try {
      const result = await api<{ redirect?: string }>('/auth/logout', { method: 'POST' })
      rememberQueuedCapture(null)
      if (result.redirect === '/oauth2/sign_out?rd=%2Fsigned-out') {
        window.location.assign(result.redirect)
        return
      }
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
      <LogOut size={16} />
    </button>
  )
}
