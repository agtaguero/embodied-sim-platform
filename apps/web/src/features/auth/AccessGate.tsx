import { createContext, useContext, useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { Box, Eye, EyeOff, LogOut } from 'lucide-react'
import { api, AUTH_REQUIRED_EVENT } from '../../shared/api'
import { forgetWarmups } from '../evaluation/warmup-session'
import { rememberQueuedCapture } from '../../shared/pending-capture'
import { normalizeWorkspaceHash, workspaceSections, type WorkspaceSection } from '../../shared/workspace-navigation'
import './AccessGate.css'

type Access = 'checking' | 'required' | 'ready' | 'unreachable'
type Session = {
  authenticated: boolean
  mode?: 'oidc'
  project?: string
  can_register_resources?: boolean
  project_registration?: boolean
  site_owner?: boolean
  projects?: { id: string; name: string; origin: string }[]
}
const IdentityContext = createContext<Session | null>(null)
const returnRouteKey = 'sim-platform.auth.return-route'

function isWorkspaceHash(hash: unknown): hash is string {
  if (typeof hash !== 'string' || !hash.startsWith('#/')) return false
  const [section, view, rest] = normalizeWorkspaceHash(hash).slice(2).split('?', 1)[0].split('/')
  return (
    rest === undefined &&
    Object.hasOwn(workspaceSections, section) &&
    (view === undefined || Object.hasOwn(workspaceSections[section as WorkspaceSection].views, view))
  )
}

function reopenProjectLogin(project?: string) {
  try {
    const { hash } = window.location
    if (project && isWorkspaceHash(hash)) {
      window.sessionStorage.setItem(returnRouteKey, JSON.stringify({ project, hash }))
    } else {
      window.sessionStorage.removeItem(returnRouteKey)
    }
  } catch {
    // The entry page is available even if the browser blocks storage.
  }
  // The root document owns login. Keep the route in this tab across its fixed callback.
  window.history.replaceState(null, '', '/')
  window.location.reload()
}

function restoreProjectRoute(project: string) {
  try {
    const saved = window.sessionStorage.getItem(returnRouteKey)
    if (!saved) return
    window.sessionStorage.removeItem(returnRouteKey)
    const { project: savedProject, hash } = JSON.parse(saved)
    if (savedProject === project && !window.location.hash && isWorkspaceHash(hash)) {
      window.history.replaceState(null, '', hash)
    }
  } catch {
    // Continue at the current address when storage is unavailable or invalid.
  }
}

/** Shows the workbench only with a session; the token itself never reaches page storage. */
export default function AccessGate({ children }: { children: ReactNode }) {
  const [access, setAccess] = useState<Access>('checking')
  const [session, setSession] = useState<Session | null>(null)
  const [token, setToken] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [attempt, setAttempt] = useState(0)
  const reloadAfterLogin = useRef(false)
  const [showToken, setShowToken] = useState(false)

  useEffect(() => {
    let active = true
    api<Session>('/auth/session')
      .then((value) => {
        if (active) {
          if (value.authenticated && value.mode === 'oidc' && value.project) restoreProjectRoute(value.project)
          if (!value.authenticated) forgetWarmups()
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
    const required = (event: Event) => {
      if ((event as CustomEvent).detail?.reloadAfterLogin) reloadAfterLogin.current = true
      rememberQueuedCapture(null)
      forgetWarmups()
      setAccess('required')
    }
    window.addEventListener(AUTH_REQUIRED_EVENT, required)
    return () => window.removeEventListener(AUTH_REQUIRED_EVENT, required)
  }, [])

  const oidc = session?.mode === 'oidc'
  const oidcRequired = access === 'required' && oidc
  const tokenRequired = access === 'required' && !oidc
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (oidc) return
    setBusy(true)
    setError('')
    try {
      const result = await api<Session>('/auth/login', { method: 'POST', body: JSON.stringify({ token }) })
      setToken('')
      if (result?.authenticated !== true) throw new Error('未确认登录状态，请重新登录。')
      setSession(result)
      if (reloadAfterLogin.current) window.location.reload()
      else setAccess('ready')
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
            {oidcRequired && <p role="status">请重新登录工作台。</p>}
            {tokenRequired && (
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
          {oidcRequired && (
            <button className="button primary" type="button" onClick={() => reopenProjectLogin(session?.project)}>
              使用本人账号登录
            </button>
          )}
          {tokenRequired && (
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

export function useWorkspaceProject() {
  return useContext(IdentityContext)?.project || 'local'
}

export function useResourceRegistrationAllowed() {
  const session = useContext(IdentityContext)
  return session?.mode !== 'oidc' || session.can_register_resources !== false
}

// The invited workbench routes expose cancellation but no task retry endpoint.
export function useTaskRetryAvailable() {
  const session = useContext(IdentityContext)
  return session?.authenticated === true && session.mode !== 'oidc'
}

export function ProjectSelector() {
  const session = useContext(IdentityContext)
  if (session?.mode !== 'oidc' || !session.projects?.length) return null
  return (
    <>
      {session.project_registration && (
        <a className="project-access-link" href="/access">
          {session.site_owner ? '项目审批' : '项目权限'}
        </a>
      )}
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
    </>
  )
}

export function LogoutButton({ onError }: { onError: (message: string) => void }) {
  const [busy, setBusy] = useState(false)
  const logout = async () => {
    setBusy(true)
    try {
      const result = await api<{ redirect?: string }>('/auth/logout', { method: 'POST' })
      rememberQueuedCapture(null)
      forgetWarmups()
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
