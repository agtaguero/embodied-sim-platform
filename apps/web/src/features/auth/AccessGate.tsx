import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { Box, BrainCircuit, Eye, EyeOff, FlaskConical, LockKeyhole, LogOut } from 'lucide-react'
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
  const [showToken, setShowToken] = useState(false)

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
      <section className="access-intro" aria-label="产品介绍">
        <div className="access-brand">
          <span className="brand-mark">
            <Box size={22} strokeWidth={1.8} />
          </span>
          <strong>SimLab</strong>
        </div>
        <div className="access-headline">
          <h1>具身仿真工作台</h1>
          <p>在本机或集群上用固定版本管理资产、评测模型、合成数据，每一次运行都可以追溯和复现。</p>
        </div>
        <ul className="access-features">
          <li>
            <span className="access-feature-icon">
              <Box size={18} />
            </span>
            <span>
              <strong>资产与场景</strong>
              <span>机器人、物体、场景和任务按版本组织，引用关系清楚。</span>
            </span>
          </li>
          <li>
            <span className="access-feature-icon">
              <BrainCircuit size={18} />
            </span>
            <span>
              <strong>模型评测</strong>
              <span>六个基准的原生评测流程，结果按方案冻结、逐任务对比。</span>
            </span>
          </li>
          <li>
            <span className="access-feature-icon">
              <FlaskConical size={18} />
            </span>
            <span>
              <strong>数据合成</strong>
              <span>官方专家、回放与扩增生成轨迹，导出 HDF5 与 LeRobot。</span>
            </span>
          </li>
        </ul>
      </section>
      <section className="access-panel">
        <form className="access-card" onSubmit={(event) => void submit(event)} aria-label="平台登录">
          <div>
            <h2>登录</h2>
            {access === 'checking' && <p role="status">正在检查登录状态…</p>}
            {access === 'required' && (
              <p>
                输入平台访问令牌。令牌由部署方提供，或位于数据根目录的 <code>auth-token</code> 文件。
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
                    {showToken ? <EyeOff size={18} /> : <Eye size={18} />}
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
              <p className="access-note">
                <LockKeyhole size={14} aria-hidden="true" />
                令牌只用于换取 12 小时的会话，不会保存在浏览器中；更换令牌会让所有会话失效。
              </p>
            </>
          )}
        </form>
      </section>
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
