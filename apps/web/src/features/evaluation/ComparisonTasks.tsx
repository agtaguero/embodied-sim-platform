import { useEffect, useRef, useState } from 'react'
import { fetchApi, readJsonResponse } from '../../shared/api'
import type { ComparedExecution } from './ProtocolComparisonPanel'
import { checkpointLabel, comparisonStatuses } from './protocol-comparison-state'

type Evidence = {
  case_id: string
  configuration_id: string
  status: string
  success: boolean | null
  run_deleted: boolean
  videos: Record<string, { url: string }>
  actual: Record<string, unknown> | null
  native_outcome?: string
}
type Episode = { key: string; eval_seed: number; episode_index: number; cases: Record<string, Evidence> }
type EpisodePage = { task_id: string; offset: number; total: number; items: Episode[] }
const pageSize = 10
const percentage = (value: number) => (value * 100).toLocaleString('zh-CN', { maximumFractionDigits: 2 })
const resultLabel = (item: Evidence) => {
  if (item.status !== 'succeeded' || item.success == null) return comparisonStatuses[item.status] || item.status
  if (item.success) return '任务成功'
  return item.native_outcome === 'rollout_error' ? '计分失败（原生动作异常）' : '任务失败'
}

function ModelHeading({ model }: { model: ComparedExecution }) {
  return (
    <>
      {model.model_name}
      <small title={model.checkpoint_versions?.join('、')}>{checkpointLabel(model)}</small>
      <small title={model.id}>执行 {model.id.slice(-8)}</small>
    </>
  )
}

function EpisodeMedia({ evidence }: { evidence: Evidence }) {
  const [failed, setFailed] = useState<string[]>([])
  const actual = evidence.actual || {}
  const initial =
    actual.initial_state_sha256 ??
    actual.native_reset_sha256 ??
    actual.reference_state_sha256 ??
    actual.layout_sha256 ??
    actual.native_episode_seed ??
    actual.native_episode_id ??
    actual.seed
  return (
    <div className="pc-episode-media">
      <small>配置 {evidence.configuration_id}</small>
      {initial != null && <small title={String(initial)}>初态或原生回合 {String(initial).slice(0, 16)}</small>}
      {evidence.run_deleted ? (
        <small>关联运行已删除，录像不可用</small>
      ) : Object.keys(evidence.videos).length === 0 ? (
        <small>此回合没有登记录像</small>
      ) : (
        Object.entries(evidence.videos).map(([camera, video]) => (
          <div key={camera}>
            <video
              controls
              playsInline
              preload="metadata"
              src={video.url}
              aria-label={camera + ' 回合录像'}
              onError={() => setFailed((old) => (old.includes(camera) ? old : [...old, camera]))}
            />
            <a href={video.url} target="_blank" rel="noreferrer">
              打开 {camera} 录像
            </a>
            {failed.includes(camera) && <small role="status">录像读取失败，请检查关联运行的附件。</small>}
          </div>
        ))
      )}
    </div>
  )
}

function TaskEpisodes({
  reportId,
  task,
  models,
  expired,
  onExpired,
}: {
  reportId: string
  task: string
  models: ComparedExecution[]
  expired: boolean
  onExpired: (expired: boolean) => void
}) {
  const [offset, setOffset] = useState(0)
  const [revision, setRevision] = useState(0)
  const [expanded, setExpanded] = useState('')
  const [page, setPage] = useState<EpisodePage | null>(null)
  const [error, setError] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => {
    heading.current?.focus()
  }, [task])
  useEffect(() => {
    if (expired) return
    const controller = new AbortController()
    const params = new URLSearchParams({ task_id: task, offset: String(offset), limit: String(pageSize) })
    setError('')
    setPage(null)
    void fetchApi('/api/protocol-comparisons/' + encodeURIComponent(reportId) + '/episodes?' + params, {
      signal: controller.signal,
    })
      .then(async (response) => {
        if (controller.signal.aborted) return
        if (response.status === 410) {
          onExpired(true)
          return
        }
        const result = await readJsonResponse<EpisodePage>(response)
        if (result.task_id !== task || result.offset !== offset || result.items.length > pageSize)
          throw new Error('回合分页与当前任务不一致')
        if (!controller.signal.aborted) setPage(result)
      })
      .catch((reason: unknown) => {
        if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : '回合读取失败')
      })
    return () => controller.abort()
  }, [reportId, task, offset, revision, expired, onExpired])
  const visible = page?.offset === offset && page.task_id === task ? page : null
  const go = (next: number) => {
    setExpanded('')
    setOffset(next)
  }
  return (
    <section className="pc-task-episodes" aria-label="任务回合对照">
      <h5 ref={heading} tabIndex={-1}>
        回合对照 · {task}
      </h5>
      {expired ? (
        <p role="status">快照已失效，请更新后查看回合。</p>
      ) : error ? (
        <p role="alert">
          {error}{' '}
          <button className="text-button" onClick={() => setRevision(revision + 1)}>
            重试回合分页
          </button>
        </p>
      ) : !visible ? (
        <p role="status">正在读取任务回合…</p>
      ) : (
        <>
          {visible.items.some((episode) => Object.keys(episode.cases).length < models.length) && (
            <p className="pc-muted">“无匹配回合”表示该执行缺少与本行配置、种子和实际初态相符的唯一记录。</p>
          )}
          <div className="pc-table-scroll">
            <table className="pc-matrix">
              <thead>
                <tr>
                  <th scope="col">回合与种子</th>
                  {models.map((m) => (
                    <th scope="col" key={m.id}>
                      <ModelHeading model={m} />
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {visible.items.map((episode) => (
                  <tr key={episode.key}>
                    <th scope="row">
                      <button
                        className="text-button"
                        aria-expanded={expanded === episode.key}
                        onClick={() => setExpanded(expanded === episode.key ? '' : episode.key)}
                      >
                        回合 {episode.episode_index + 1} · {expanded === episode.key ? '收起录像' : '查看录像'}
                      </button>
                      <small>评测种子 {episode.eval_seed}</small>
                    </th>
                    {models.map((m) => {
                      const item = episode.cases[m.id]
                      return (
                        <td key={m.id}>
                          {item ? (
                            <>
                              <strong>{resultLabel(item)}</strong>
                              {expanded === episode.key && <EpisodeMedia evidence={item} />}
                            </>
                          ) : (
                            '无匹配回合'
                          )}
                        </td>
                      )
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {visible.total > pageSize && (
            <div className="protocol-actions">
              <button className="button secondary" disabled={offset === 0} onClick={() => go(offset - pageSize)}>
                上一页回合
              </button>
              <span>
                {offset + 1}–{Math.min(offset + pageSize, visible.total)} / {visible.total}
              </span>
              <button
                className="button secondary"
                disabled={offset + pageSize >= visible.total}
                onClick={() => go(offset + pageSize)}
              >
                下一页回合
              </button>
            </div>
          )}
        </>
      )}
    </section>
  )
}

export default function ComparisonTasks({
  reportId,
  models,
  canCompare,
  indexed,
  expired,
  onExpired,
}: {
  reportId: string
  models: ComparedExecution[]
  canCompare: boolean
  indexed: boolean
  expired: boolean
  onExpired: (expired: boolean) => void
}) {
  const [selected, setSelected] = useState('')
  const columns = models.map((m) => new Map((m.group_summaries?.tasks || []).map((g) => [g.id, g])))
  const tasks = [...new Set(columns.flatMap((column) => [...column.keys()]))]
  if (!tasks.length) return null
  return (
    <section className="pc-tasks" aria-label="分任务结果对照">
      <h4>分任务结果</h4>
      <p className="pc-muted">
        各列显示成功回合 / 计划回合。{canCompare && '差值为首列成功率减去该列成功率，单位为百分点。'}
      </p>
      {!indexed && <p className="pc-muted">此快照保留原始案例证据。当前来源可更新比较快照后查看同一回合的录像对照。</p>}
      <div className="pc-table-scroll">
        <table className="pc-matrix">
          <thead>
            <tr>
              <th scope="col">任务</th>
              {models.map((m) => (
                <th scope="col" key={m.id}>
                  <ModelHeading model={m} />
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {tasks.map((task) => {
              const groups = columns.map((column) => column.get(task))
              const first = groups[0]?.progress.success_rate
              const robot = groups.find((g) => g?.robot)?.robot
              return (
                <tr key={task}>
                  <th scope="row">
                    {robot && <small>{robot}</small>}
                    {indexed ? (
                      <button
                        className="text-button"
                        aria-expanded={selected === task}
                        disabled={expired}
                        onClick={() => setSelected(selected === task ? '' : task)}
                      >
                        {task}
                      </button>
                    ) : (
                      task
                    )}
                  </th>
                  {groups.map((g, i) => {
                    const rate = g?.progress.success_rate
                    const difference = canCompare && i > 0 && first != null && rate != null ? first - rate : null
                    return (
                      <td key={models[i].id}>
                        {g ? (
                          <>
                            <strong>
                              {g.progress.successes} / {g.progress.denominator}
                            </strong>
                            <small>
                              覆盖 {percentage(g.progress.coverage)}%
                              {rate != null && ' · 成功率 ' + percentage(rate) + '%'}
                            </small>
                            {difference != null && (
                              <small>
                                差值 {difference > 0 ? '+' : ''}
                                {percentage(difference)} 个百分点
                              </small>
                            )}
                          </>
                        ) : (
                          '未选此任务'
                        )}
                      </td>
                    )
                  })}
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      {selected && indexed && (
        <TaskEpisodes
          key={selected}
          reportId={reportId}
          task={selected}
          models={models}
          expired={expired}
          onExpired={onExpired}
        />
      )}
    </section>
  )
}
