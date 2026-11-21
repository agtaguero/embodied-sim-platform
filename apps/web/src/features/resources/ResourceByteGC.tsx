import { useEffect, useState } from 'react'
import { api } from '../../shared/api'
import { shown } from '../../shared/display'

type GCFile = { path: string; size_bytes: number; sha256: string }
type Deletion = {
  id: string
  created_at: string
  resource: {
    name: string
    resource_id: string
    version_id: string
    content_sha256: string
    data: { files?: GCFile[] }
  }
}
type GCPlan = {
  id: string
  created_at: string
  sha256: string
  status: string
  file_count: number
  byte_count: number
  removed_bytes: number
  unknown_retained: number
  error?: string
  objects: { name: string; kind: string; files: GCFile[] }[]
  retained: { name: string; reason: string }[]
}
const labels: Record<string, string> = {
  preview: '待执行',
  executing: '恢复处理中',
  completed: '已完成',
  blocked: '已保留剩余文件',
}
const size = (value: number) => `${value.toLocaleString()} B`
export function ResourceByteGC({
  busy,
  onBusy,
  revision,
}: {
  busy: boolean
  onBusy: (value: boolean) => void
  revision: number
}) {
  const [items, setItems] = useState<GCPlan[]>([])
  const [deletions, setDeletions] = useState<Deletion[]>([])
  const [selected, setSelected] = useState<GCPlan | null>(null)
  const [error, setError] = useState('')
  const [confirmed, setConfirmed] = useState(false)
  const [refresh, setRefresh] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    void Promise.all([
      api<{ items: GCPlan[] }>('/resource-byte-gc', { signal: controller.signal }),
      api<{ items: Deletion[] }>('/resource-byte-gc/deletions', { signal: controller.signal }),
    ])
      .then(([history, deleted]) => {
        setItems(history.items)
        setDeletions(deleted.items)
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(String(err.message || err))
      })
    return () => controller.abort()
  }, [revision, refresh])
  const act = async (operation: () => Promise<GCPlan>) => {
    onBusy(true)
    setError('')
    setConfirmed(false)
    try {
      setSelected(await operation())
      setRefresh((value) => value + 1)
    } catch (err) {
      setError(err instanceof Error ? err.message : '资源字节回收失败')
      setRefresh((value) => value + 1)
    } finally {
      onBusy(false)
    }
  }
  return (
    <section className="registry-panel" aria-label="资源字节回收">
      <div className="registry-panel-header">
        <h3>资源字节回收</h3>
        <button
          className="button secondary"
          disabled={busy}
          onClick={() => void act(() => api<GCPlan>('/resource-byte-gc/preview', { method: 'POST' }))}
        >
          预览可回收文件
        </button>
      </div>
      <div className="registry-panel-body">
        <p>
          删除登记后，可在这里回收平台上传区中已无版本引用的文件和中断上传暂存。历史版本与引用继续保护文件；未知归属文件保留。环境、模型和官方下载缓存不在此范围。字节计数为移除文件长度，实际磁盘释放空间可能不同。
        </p>
        {error && (
          <p className="registry-error" role="alert">
            {error}
          </p>
        )}
        {selected && (
          <div>
            <p role="status">
              {labels[selected.status]} / {selected.file_count} 个文件，可回收 {size(selected.byte_count)}，已回收{' '}
              {size(selected.removed_bytes)}
            </p>
            <p>
              未知归属保留：{selected.unknown_retained} 项；引用或身份变化保留：{selected.retained.length} 项。
            </p>
            <details>
              <summary>逐文件清单与摘要</summary>
              <p style={{ overflowWrap: 'anywhere' }}>清单 SHA-256：{selected.sha256}</p>
              <div className="registry-table-wrap">
                <table className="registry-table">
                  <thead>
                    <tr>
                      <th>文件</th>
                      <th>字节数</th>
                      <th>SHA-256</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selected.objects
                      .flatMap((item) => item.files)
                      .map((file) => (
                        <tr key={file.path}>
                          <td style={{ overflowWrap: 'anywhere' }}>{file.path}</td>
                          <td>{file.size_bytes}</td>
                          <td style={{ overflowWrap: 'anywhere' }}>{file.sha256}</td>
                        </tr>
                      ))}
                  </tbody>
                </table>
              </div>
              {selected.retained.map((item) => (
                <p key={item.name} style={{ overflowWrap: 'anywhere' }}>
                  {shown(item.name)}：{item.reason}
                </p>
              ))}
            </details>
            {selected.error && <p className="registry-error">{selected.error}</p>}
            {selected.status === 'preview' && selected.objects.length > 0 && (
              <>
                <label>
                  <input
                    type="checkbox"
                    checked={confirmed}
                    disabled={busy}
                    onChange={(event) => setConfirmed(event.target.checked)}
                  />
                  我已核对清单，确认永久删除这些字节
                </label>
                <button
                  className="button danger"
                  disabled={busy || !confirmed}
                  onClick={() =>
                    void act(() =>
                      api<GCPlan>(`/resource-byte-gc/${selected.id}/execute`, {
                        method: 'POST',
                        body: JSON.stringify({ sha256: selected.sha256 }),
                      }),
                    )
                  }
                >
                  按此清单执行回收
                </button>
              </>
            )}
          </div>
        )}
        <details>
          <summary>登记删除记录（最近100项）</summary>
          {deletions.length ? (
            deletions.map((item) => (
              <details key={item.id}>
                <summary>
                  {shown(item.resource.name)} / {new Date(item.created_at).toLocaleString()}
                </summary>
                <p style={{ overflowWrap: 'anywhere' }}>
                  资源：{item.resource.resource_id}
                  <br />
                  版本：{item.resource.version_id}
                  <br />
                  内容摘要：{item.resource.content_sha256}
                </p>
                {item.resource.data.files?.map((file) => (
                  <p key={file.path} style={{ overflowWrap: 'anywhere' }}>
                    {file.path} / {size(file.size_bytes)}
                    <br />
                    {file.sha256}
                  </p>
                ))}
              </details>
            ))
          ) : (
            <p>暂无登记删除记录。</p>
          )}
        </details>
        <details>
          <summary>最近回收记录（含预览）</summary>
          {items.length ? (
            items.map((item) => (
              <p key={item.id}>
                <button
                  className="button secondary"
                  disabled={busy}
                  onClick={() => {
                    setSelected(item)
                    setConfirmed(false)
                    setError('')
                  }}
                >
                  {new Date(item.created_at).toLocaleString()} / {labels[item.status]} / {size(item.removed_bytes)}
                </button>
              </p>
            ))
          ) : (
            <p>暂无回收记录。</p>
          )}
        </details>
      </div>
    </section>
  )
}
