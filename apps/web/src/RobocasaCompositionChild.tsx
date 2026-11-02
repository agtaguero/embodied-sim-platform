import {useEffect, useState} from 'react'
import {api} from './api'

type Stream = {stream_id: string; eval_seed: number; task_count: number; requested_cases: number; official_denominator: number; scored: number; success: number; failure: number; interrupted: number; unexecuted: number; status: string; state: {cursor: number; sequence: number}; reasons: string[]}
type Execution = {streams: Stream[]; status: string; reference_pipeline_conformance: string}
type Attempt = {attempt_id: string; case_id: string; case_index: number; status: string; outcome: string | null; steps: number | null; completed: boolean}
type Detail = {media: {name: string; url: string}[]; initial: unknown; final: unknown; [key: string]: unknown}
const encode = encodeURIComponent
const message = (error: unknown) => error instanceof Error ? error.message : '读取失败'
const outcomes: Record<string, string> = {success: '任务成功', task_failure: '正常步数上限失败', cancelled: '已取消', error: '执行异常', budget_exhausted: '本次预算耗尽', interrupted: '中断待重试'}
export default function RobocasaCompositionChild({executionId, revision, onClose}: {executionId: string; revision: number; onClose: () => void}) {
  const [execution, setExecution] = useState<Execution | null>(null), [streamId, setStreamId] = useState('')
  const [page, setPage] = useState<{items: Attempt[]; total: number}>({items: [], total: 0}), [offset, setOffset] = useState(0)
  const [attemptId, setAttemptId] = useState(''), [detail, setDetail] = useState<Detail | null>(null), [error, setError] = useState('')
  const base = `/robocasa-executions/${encode(executionId)}`, sequence = execution?.streams.find(s => s.stream_id === streamId)?.state.sequence
  useEffect(() => {
    const controller = new AbortController(); let timer = 0
    setError(''); setExecution(null)
    const poll = async () => {
      try {const value = await api<Execution>(base, {signal: controller.signal}); if (!controller.signal.aborted) {setExecution(value); if (value.status === 'RUNNING') timer = window.setTimeout(() => void poll(), 3000)}}
      catch (error) {if (!controller.signal.aborted) setError(message(error))}
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [base, revision])
  useEffect(() => {
    const controller = new AbortController(); setPage({items: [], total: 0}); setDetail(null); setError('')
    if (streamId) void api<{items: Attempt[]; total: number}>(`${base}/streams/${encode(streamId)}/attempts?offset=${offset}&limit=25`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setPage(value)}).catch(error => {if (!controller.signal.aborted) setError(message(error))})
    return () => controller.abort()
  }, [base, streamId, offset, revision, sequence])
  useEffect(() => {
    const controller = new AbortController(); setDetail(null)
    if (streamId && attemptId) void api<Detail>(`${base}/streams/${encode(streamId)}/attempts/${encode(attemptId)}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setDetail(value)}).catch(error => {if (!controller.signal.aborted) setError(message(error))})
    return () => controller.abort()
  }, [base, streamId, attemptId, revision, sequence])
  return <div className="ce-child" aria-label="RoboCasa 组合子执行详情"><div className="ce-heading"><h3>原生厨房顺序流与尝试</h3><button className="text-button" onClick={onClose}>收起子执行</button></div><p><code>{executionId}</code> · 参考管线 {execution?.reference_pipeline_conformance || 'NOT_VERIFIED'}</p><p>同一种子跨任务按原生重置顺序执行。只有成功或正常步数上限失败推进案例；取消、异常和预算耗尽保留原游标，每任务参考分母为 50。</p>{error && <p role="alert" className="ce-error">{error}</p>}<div className="ce-members">{execution?.streams.map(stream => <article key={stream.stream_id} className="ce-member"><h4>种子 {stream.eval_seed} · {stream.status}</h4><p>{stream.task_count} 个任务 · 已完成 {stream.scored} / 请求 {stream.requested_cases} · 参考分母 {stream.official_denominator}<br/>成功 {stream.success} · 正常失败 {stream.failure} · 未执行 {stream.unexecuted} · 中断尝试 {stream.interrupted}</p>{!!stream.reasons.length && <p>{stream.reasons.join('；')}</p>}<button className="button secondary" aria-pressed={streamId === stream.stream_id} onClick={() => {setStreamId(stream.stream_id); setOffset(0); setAttemptId('')}}>查看种子 {stream.eval_seed} 尝试</button></article>)}</div>{streamId && <><h4>顺序尝试历史</h4>{page.items.map(item => <p key={item.attempt_id}>案例 {item.case_index + 1} · {outcomes[item.outcome || ''] || item.status} · 动作数 {item.steps ?? '—'} · {item.completed ? '已正常完成' : '未计分'} <button className="text-button" onClick={() => setAttemptId(item.attempt_id)}>查看尝试证据</button></p>)}<div className="ce-pagination"><button className="text-button" disabled={!offset} onClick={() => {setOffset(old => old - 25); setAttemptId('')}}>上一页尝试</button><span>{page.total ? offset + 1 : 0}–{Math.min(offset + 25, page.total)} / {page.total}</span><button className="text-button" disabled={offset + 25 >= page.total} onClick={() => {setOffset(old => old + 25); setAttemptId('')}}>下一页尝试</button></div></>}{detail && <div className="ce-evidence"><h4>原生尝试首尾证据</h4><div className="ce-images">{detail.media.map(item => <figure key={item.name}><img src={item.url} alt={item.name}/><figcaption>{item.name}</figcaption></figure>)}</div><details><summary>初始与最终边界</summary><pre>{JSON.stringify({initial: detail.initial, final: detail.final}, null, 2)}</pre></details><details><summary>完整尝试与轨迹证据索引</summary><pre>{JSON.stringify(detail, null, 2)}</pre></details></div>}</div>
}
