import { useEffect, useState } from 'react'
import { LoaderCircle, RefreshCw, Save } from 'lucide-react'
import { api, type Benchmark, type Settings, type SystemInfo } from '../../shared/api'

const generationRuntimeNames: Record<string, string> = {
  'generation-maniskill': 'ManiSkill 数据合成',
  'generation-mujoco': 'MuJoCo 数据合成',
  'generation-isaacsim': 'Isaac Sim 数据合成',
}

export function SystemPanel({
  system,
  benchmarks,
  runtimeId,
  selectRuntime,
  refresh,
  onProbe,
  showNotice,
}: {
  system: SystemInfo
  benchmarks: Benchmark[]
  runtimeId: string | null
  selectRuntime: (id: string) => void
  refresh: () => Promise<void>
  onProbe: (saved?: boolean) => Promise<void>
  showNotice: (message: string, error?: boolean) => void
}) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [saving, setSaving] = useState(false)
  const [changes, setChanges] = useState<Settings['runtimes']>({})
  useEffect(() => {
    const controller = new AbortController()
    void api<Settings>('/settings', { signal: controller.signal })
      .then((value) => {
        if (!controller.signal.aborted) {
          setSettings(value)
          setError('')
        }
      })
      .catch((cause) => {
        if (!controller.signal.aborted) setError(cause instanceof Error ? cause.message : '配置读取失败')
      })
    return () => controller.abort()
  }, [retry])

  const runtimes = new Map<string, string>()
  for (const benchmark of benchmarks)
    for (const backend of benchmark.backends) if (backend.runtime_id) runtimes.set(backend.runtime_id, benchmark.name)
  for (const [id, name] of Object.entries(generationRuntimeNames)) runtimes.set(id, name)
  const id = runtimeId || runtimes.keys().next().value || ''
  const recipe = Object.hasOwn(generationRuntimeNames, id)
  const saved = settings?.runtimes[id] || {}
  const fields = changes[id] || {}
  const config = { ...saved, ...fields }
  const detected = system.runtimes?.find((item) => item.id === id)
  const backend = benchmarks.flatMap((benchmark) => benchmark.backends).find((item) => item.runtime_id === id)
  const dirty = Object.keys(fields).length > 0
  const update = (edits: Settings['runtimes'][string]) => {
    setChanges((current) => {
      const next = { ...current[id], ...edits }
      for (const key of ['python', 'source_path'] as const) if (next[key] === (saved[key] || '')) delete next[key]
      return { ...current, [id]: next }
    })
  }
  const save = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!settings || !runtimes.has(id) || saving || !dirty) return
    setSaving(true)
    try {
      const result = await api<Settings>('/settings', {
        method: 'PATCH',
        body: JSON.stringify({ runtimes: { [id]: fields } }),
      })
      setSettings(result)
      setChanges((current) => {
        const next = { ...current }
        delete next[id]
        return next
      })
      if (recipe) {
        showNotice('解释器设置已保存，请重新验收对应生成配方')
        await refresh()
      } else {
        await onProbe(true)
      }
    } catch (cause) {
      showNotice(cause instanceof Error ? cause.message : '保存配置失败', true)
    } finally {
      setSaving(false)
    }
  }
  if (error)
    return (
      <div className="runtime-error" role="alert">
        {error}{' '}
        <button className="text-button" onClick={() => setRetry((value) => value + 1)}>
          <RefreshCw size={14} />
          重新读取
        </button>
      </div>
    )
  if (!settings)
    return (
      <p role="status" className="inline-loading">
        <LoaderCircle className="spin" size={16} />
        读取运行时配置…
      </p>
    )
  return (
    <form className="runtime-editor" onSubmit={(event) => void save(event)}>
      <fieldset disabled={saving}>
        <label className="field">
          运行时
          <select aria-label="运行时" value={id} onChange={(event) => selectRuntime(event.target.value)}>
            {!runtimes.has(id) && <option value={id}>{id}（当前目录不可用）</option>}
            {Array.from(runtimes, ([key, name]) => (
              <option key={key} value={key}>
                {name}
                {Object.keys(changes[key] || {}).length ? '（未保存）' : ''}
              </option>
            ))}
          </select>
        </label>
        {runtimes.has(id) && (
          <>
            {backend && system.runtime_inspection?.checked_at && !backend.available && (
              <p className="capacity-message error">{backend.reason || '此运行时在上次探测中不可用。'}</p>
            )}
            <label className="field">
              Python 解释器路径
              <input
                className="path-input"
                value={String(config.python || '')}
                placeholder={(!saved.python && detected?.python) || '留空使用默认解释器'}
                onChange={(event) => update({ python: event.target.value })}
                autoComplete="off"
                spellCheck={false}
              />
            </label>
            {!recipe && (
              <label className="field">
                源码目录
                <input
                  className="path-input"
                  value={String(config.source_path || '')}
                  placeholder={(!saved.source_path && detected?.source_path) || '留空使用默认源码位置'}
                  onChange={(event) => update({ source_path: event.target.value })}
                  autoComplete="off"
                  spellCheck={false}
                />
              </label>
            )}
            <p className="runtime-reason">
              {recipe ? '更换解释器后需重新验收对应生成配方。' : '留空使用默认安装位置。外部安装可填写绝对路径。'}
            </p>
            <div className="capacity-actions">
              <button
                type="button"
                className="button secondary"
                disabled={!config.python && !config.source_path}
                onClick={() => update(recipe ? { python: '' } : { python: '', source_path: '' })}
              >
                恢复默认路径
              </button>
              <button type="submit" className="button primary" disabled={!dirty || saving}>
                {saving ? <LoaderCircle size={14} className="spin" /> : <Save size={14} />}
                {saving ? '保存中…' : recipe ? '保存设置' : '保存并探测'}
              </button>
            </div>
          </>
        )}
      </fieldset>
    </form>
  )
}
