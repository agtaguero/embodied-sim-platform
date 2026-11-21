import { useCallback, useEffect, useRef, useState } from 'react'
import {
  Box,
  Check,
  CircleHelp,
  Cpu,
  Gauge,
  HardDrive,
  Layers3,
  LoaderCircle,
  RefreshCw,
  Save,
  Settings2,
  ShieldCheck,
  Terminal,
} from 'lucide-react'
import { api } from '../../shared/api'
import type { Benchmark, Settings, SystemInfo } from '../../shared/api'
import { number } from './run-presentation'
import { Empty } from '../../shared/EmptyState'
import { shown } from '../../shared/display'

export const generationRuntimeNames: Record<string, string> = {
  'generation-maniskill': 'ManiSkill，数据合成',
  'generation-mujoco': 'MuJoCo，数据合成',
  'generation-isaacsim': 'Isaac Sim，数据合成',
}

export function SystemPanel({
  system,
  benchmarks,
  refresh,
  showNotice,
}: {
  system: SystemInfo
  benchmarks: Benchmark[]
  refresh: () => Promise<void>
  showNotice: (message: string, error?: boolean) => void
}) {
  const [settings, setSettings] = useState<Settings | null>(null)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [dirty, setDirty] = useState(false)
  const detectedRef = useRef<Record<string, { python: string; source_path: string }>>({})
  detectedRef.current = Object.fromEntries(
    [
      ...new Set([
        ...benchmarks.flatMap((b) =>
          b.backends.map((backend) => backend.runtime_id).filter((id): id is string => !!id),
        ),
        ...Object.keys(generationRuntimeNames),
      ]),
    ].map((id) => {
      const detected = system.runtimes?.find((runtime) => runtime.id === id)
      return [id, { python: detected?.python || '', source_path: detected?.source_path || '' }]
    }),
  )
  const load = useCallback(async () => {
    try {
      const configured = await api<Settings>('/settings')
      setSettings({
        runtimes: {
          ...detectedRef.current,
          ...Object.fromEntries(Object.entries(configured.runtimes).filter(([id]) => id in detectedRef.current)),
        },
      })
      setError('')
      setDirty(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : '配置读取失败')
    }
  }, [])
  useEffect(() => {
    void load()
  }, [load])
  const update = (id: string, key: string, value: string) => {
    setSettings((current) =>
      current
        ? { ...current, runtimes: { ...current.runtimes, [id]: { ...current.runtimes[id], [key]: value } } }
        : current,
    )
    setDirty(true)
  }
  const save = async (e: React.FormEvent) => {
    e.preventDefault()
    if (!settings || saving) return
    setSaving(true)
    try {
      await api('/settings', { method: 'PUT', body: JSON.stringify(settings) })
      await api('/system?refresh=true')
      await refresh()
      await load()
      showNotice('运行时配置已保存，环境能力已重新检测')
    } catch (e) {
      showNotice(e instanceof Error ? e.message : '保存配置失败', true)
    } finally {
      setSaving(false)
    }
  }
  const entries = Object.entries(settings?.runtimes || {})
  return (
    <div className="system-grid">
      <section className="section-panel hardware-panel">
        <div className="section-heading">
          <div>
            <h2>
              <Gauge size={18} />
              硬件与系统
            </h2>
            <p>本机服务的最近硬件快照</p>
          </div>
          <span className="badge status-succeeded">
            <span className="status-dot" />
            {system.runtime_inspection && !system.runtime_inspection.checked_at ? '基础信息' : '已检测'}
          </span>
        </div>
        <div className="hardware-list">
          <div>
            <span className="hardware-icon blue">
              <Cpu size={20} />
            </span>
            <div>
              <strong>CPU</strong>
              <small>{system.platform || '系统信息不可用'}</small>
            </div>
            <b>
              {system.cpu_count ?? '—'} <small>线程</small>
            </b>
          </div>
          <div>
            <span className="hardware-icon purple">
              <HardDrive size={20} />
            </span>
            <div>
              <strong>系统内存</strong>
              <small>可用 {number(system.memory_available_gb)} GB</small>
            </div>
            <b>
              {number(system.memory_total_gb)} <small>GB</small>
            </b>
          </div>
          <div>
            <span className="hardware-icon green">
              <Layers3 size={20} />
            </span>
            <div>
              <strong>GPU</strong>
              <small>
                {system.runtime_inspection && !system.runtime_inspection.checked_at
                  ? 'GPU 信息尚未检查'
                  : system.gpus
                      ?.map(
                        (g) =>
                          `${shown(g.name)}${g.memory_total_mb ? ` / ${number(g.memory_total_mb / 1024)} GB` : ''}`,
                      )
                      .join(' / ') || '未检测到可用 GPU'}
              </small>
            </div>
            <b>
              {system.runtime_inspection && !system.runtime_inspection.checked_at
                ? '—'
                : system.gpu_available
                  ? system.gpus?.length || 0
                  : 0}{' '}
              <small>块</small>
            </b>
          </div>
          <div>
            <span className="hardware-icon orange">
              <Terminal size={20} />
            </span>
            <div>
              <strong>控制面 Python</strong>
              <small>各仿真器使用独立的运行时环境</small>
            </div>
            <b className="python-version">{system.python_version || '—'}</b>
          </div>
        </div>
        {system.gpu_error && (
          <div className="hardware-note">
            <CircleHelp size={15} />
            <span>{system.gpu_error}</span>
          </div>
        )}
        <div className="system-info-card">
          <ShieldCheck size={18} />
          <p>环境就绪状态按已配置的解释器与依赖检测。真实运行结果以 Worker 日志为准。</p>
        </div>
      </section>
      <section className="section-panel runtime-panel">
        <div className="section-heading">
          <div>
            <h2>
              <Settings2 size={18} />
              运行时配置
            </h2>
            <p>独立解释器，隔离各引擎依赖</p>
          </div>
          {dirty && <span className="unsaved-label">有未保存更改</span>}
        </div>
        {error ? (
          <div className="runtime-error">
            <p>{error}</p>
            <button className="button secondary" onClick={() => void load()}>
              <RefreshCw size={14} />
              重新读取
            </button>
          </div>
        ) : !settings ? (
          <div className="inline-loading">
            <LoaderCircle size={18} className="spin" />
            读取运行时配置…
          </div>
        ) : (
          <form onSubmit={(e) => void save(e)}>
            <div className="runtime-configs">
              {entries.map(([id, config]) => {
                const matching = benchmarks
                  .flatMap((b) => b.backends.map((backend) => ({ benchmark: b, backend })))
                  .filter((x) => x.backend.runtime_id === id || x.benchmark.id === id)
                const available = matching.some((x) => x.backend.available)
                return (
                  <fieldset className="runtime-config" key={id}>
                    <legend>
                      <span className="runtime-name">
                        <Box size={16} />
                        {generationRuntimeNames[id] || matching[0]?.benchmark.name || id}
                      </span>
                      <span className={`availability ${available ? 'available' : ''}`}>
                        <span />
                        {id in generationRuntimeNames
                          ? '按生成配方验收'
                          : system.runtime_inspection && !system.runtime_inspection.checked_at
                            ? '尚未检查'
                            : available
                              ? '上次检查可运行'
                              : '待配置 / 检测'}
                      </span>
                    </legend>
                    <label className="field">
                      Python 解释器路径
                      <input
                        className="path-input"
                        value={String(config.python || '')}
                        onChange={(e) => update(id, 'python', e.target.value)}
                        placeholder={
                          id in generationRuntimeNames ? '留空使用默认生成环境' : '/path/to/environment/bin/python'
                        }
                        autoComplete="off"
                        spellCheck={false}
                      />
                    </label>
                    {!(id in generationRuntimeNames) && (
                      <label className="field">
                        源码目录
                        <input
                          className="path-input"
                          value={String(config.source_path || '')}
                          onChange={(e) => update(id, 'source_path', e.target.value)}
                          placeholder="/path/to/benchmark（如需要）"
                          autoComplete="off"
                          spellCheck={false}
                        />
                      </label>
                    )}
                    {id in generationRuntimeNames && (
                      <p className="runtime-reason">修改解释器后需重新验收对应生成配方。</p>
                    )}
                    {matching.find((x) => !x.backend.available && x.backend.reason) && (
                      <p className="runtime-reason">
                        {matching.find((x) => !x.backend.available && x.backend.reason)?.backend.reason}
                      </p>
                    )}
                  </fieldset>
                )
              })}
              {!entries.length && <Empty icon={Settings2} title="暂无运行时配置" text="请检查后端配置" />}
            </div>
            {entries.length > 0 && (
              <div className="settings-actions">
                <span>
                  {dirty ? (
                    '保存后重新检测本机环境'
                  ) : (
                    <>
                      <Check size={14} />
                      配置已同步
                    </>
                  )}
                </span>
                <button type="submit" className="button primary" disabled={saving || !dirty}>
                  {saving ? <LoaderCircle size={15} className="spin" /> : <Save size={15} />}{' '}
                  {saving ? '保存并检测中…' : '保存并检查'}
                </button>
              </div>
            )}
          </form>
        )}
      </section>
    </div>
  )
}
