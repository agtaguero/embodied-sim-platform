import { useEffect, useState } from 'react'
import { api } from '../../shared/api'
import { workspaceHref } from '../../shared/workspace-navigation'
import BenchmarkReferencePanel from './BenchmarkReferencePanel'
import type { BenchmarkReference } from './BenchmarkReferencePanel'

type Catalog = {
  items: { id: string; name: string; format: string; preview_unavailable?: string; reference_unavailable?: string }[]
  total_pages: number
  total: number
}
export default function BenchmarkAssetPicker({
  disabled,
  onReferenced,
  onBusy,
}: {
  disabled: boolean
  onReferenced: (result: BenchmarkReference) => void
  onBusy: (busy: boolean) => void
}) {
  const [benchmark, setBenchmark] = useState('libero'),
    [query, setQuery] = useState('')
  const [search, setSearch] = useState(''),
    [page, setPage] = useState(1),
    [selected, setSelected] = useState('')
  const [catalog, setCatalog] = useState<Catalog | null>(null),
    [error, setError] = useState('')
  useEffect(() => {
    const abort = new AbortController()
    setCatalog(null)
    setSelected('')
    setError('')
    const params = new URLSearchParams({ kind: 'asset', query, page: String(page), page_size: '12' })
    void api<Catalog>(`/benchmark-resources/${benchmark}?${params}`, { signal: abort.signal })
      .then((value) => {
        if (!abort.signal.aborted) setCatalog(value)
      })
      .catch((cause) => {
        if (!abort.signal.aborted) setError(cause instanceof Error ? cause.message : '读取失败')
      })
    return () => abort.abort()
  }, [benchmark, query, page])
  return (
    <section aria-label="从 Benchmark 选取资产" className="benchmark-section">
      <h4>从 Benchmark 选取资产</h4>
      <div className="registry-actions">
        <label>
          Benchmark{' '}
          <select
            aria-label="引用资产的 Benchmark"
            disabled={disabled}
            value={benchmark}
            onChange={(e) => {
              setBenchmark(e.target.value)
              setPage(1)
            }}
          >
            {['libero', 'robotwin', 'robocasa', 'maniskill', 'simpler', 'robodojo'].map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </label>
        <label>
          资产名称{' '}
          <input
            aria-label="查找 Benchmark 资产"
            value={search}
            disabled={disabled}
            onChange={(e) => setSearch(e.target.value)}
          />
        </label>
        <button
          className="button secondary"
          disabled={disabled}
          onClick={() => {
            setQuery(search)
            setPage(1)
          }}
        >
          查找资产
        </button>
      </div>
      {error && (
        <p className="registry-error" role="alert">
          {error}
        </p>
      )}
      {catalog && (
        <>
          <label>
            官方模型{' '}
            <select
              aria-label="Benchmark 资产选择"
              disabled={disabled}
              value={selected}
              onChange={(e) => setSelected(e.target.value)}
            >
              <option value="">选择模型（共 {catalog.total} 项）</option>
              {catalog.items.map((item) => (
                <option
                  key={item.id}
                  value={item.id}
                  disabled={Boolean(item.preview_unavailable || item.reference_unavailable || item.format === 'yaml')}
                >
                  {item.name} · {item.format}
                  {item.preview_unavailable || item.reference_unavailable || item.format === 'yaml'
                    ? '（仅供浏览）'
                    : ''}
                </option>
              ))}
            </select>
          </label>
          <div className="registry-actions">
            <button className="button secondary" disabled={disabled || page <= 1} onClick={() => setPage((v) => v - 1)}>
              上一页
            </button>
            <small>
              {page} / {catalog.total_pages}
            </small>
            <button
              className="button secondary"
              disabled={disabled || page >= catalog.total_pages}
              onClick={() => setPage((v) => v + 1)}
            >
              下一页
            </button>
          </div>
        </>
      )}
      {selected && (
        <>
          <a
            href={workspaceHref('resources', 'benchmarks', { benchmark, kind: 'asset', id: selected })}
            target="_blank"
            rel="noreferrer"
          >
            打开实际模型预览与官方来源
          </a>
          <BenchmarkReferencePanel
            key={`${benchmark}/${selected}`}
            benchmark={benchmark}
            identifier={selected}
            disabled={disabled}
            onBusy={onBusy}
            onReferenced={onReferenced}
          />
        </>
      )}
    </section>
  )
}
