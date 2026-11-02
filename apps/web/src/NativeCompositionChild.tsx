import {useEffect, useState} from 'react'
import {api} from './api'

type Stream = {stream_id: string; configuration_id: string; scored: number; success: number; failure: number; rejected: number; unexecuted: number; requested_slots: number; full_denominator: number; status: string; run_id?: string; reasons: string[]}
type NativeExecution = {streams: Stream[]; status: string; reference_pipeline_conformance: string}
type Candidate = {candidate_seed: number; attempt: number; slot_index: number; status: string; outcome: string | null; returned_actions: number | null}
type Detail = {media: {name: string; url: string}[]; [key: string]: unknown}
const encode = encodeURIComponent
const message = (error: unknown) => error instanceof Error ? error.message : '读取失败'
export default function NativeCompositionChild({executionId, revision, onClose}: {executionId: string; revision: number; onClose: () => void}) {
  const [execution, setExecution] = useState<NativeExecution | null>(null), [streamId, setStreamId] = useState('')
  const [page, setPage] = useState<{items: Candidate[]; total: number}>({items: [], total: 0}), [offset, setOffset] = useState(0)
  const [detail, setDetail] = useState<Detail | null>(null), [candidateKey, setCandidateKey] = useState(''), [error, setError] = useState('')
  const base = `/robotwin-executions/${encode(executionId)}`
  useEffect(() => {
    const controller = new AbortController(); let timer = 0
    setError(''); setExecution(null)
    const poll = async () => {
      try {const value = await api<NativeExecution>(base, {signal: controller.signal}); if (!controller.signal.aborted) {setExecution(value); if (value.status === 'RUNNING') timer = window.setTimeout(() => void poll(), 5000)}}
      catch (error) {if (!controller.signal.aborted) setError(message(error))}
    }
    void poll(); return () => {controller.abort(); window.clearTimeout(timer)}
  }, [base, revision])
  useEffect(() => {
    const controller = new AbortController(); setPage({items: [], total: 0}); setDetail(null); setError('')
    if (streamId) void api<{items: Candidate[]; total: number}>(`${base}/streams/${encode(streamId)}/candidates?offset=${offset}&limit=25`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setPage(value)}).catch(error => {if (!controller.signal.aborted) setError(message(error))})
    return () => controller.abort()
  }, [base, streamId, offset, revision])
  useEffect(() => {
    const controller = new AbortController(); setDetail(null)
    if (streamId && candidateKey) void api<Detail>(`${base}/streams/${encode(streamId)}/candidates/${candidateKey}`, {signal: controller.signal}).then(value => {if (!controller.signal.aborted) setDetail(value)}).catch(error => {if (!controller.signal.aborted) setError(message(error))})
    return () => controller.abort()
  }, [base, streamId, candidateKey, revision])
  return <div className="ce-child" aria-label="RoboTwin 组合子执行详情"><div className="ce-heading"><h3>原生双臂配置与候选</h3><button className="text-button" onClick={onClose}>收起子执行</button></div><p><code>{executionId}</code> · 参考管线 {execution?.reference_pipeline_conformance || 'NOT_VERIFIED'}</p><p>候选拒绝和重试不增加计分槽位；动作返回后的原生异常按原生规则计为失败。未执行槽位保留原分母。</p>{error && <p role="alert" className="ce-error">{error}</p>}<div className="ce-members">{execution?.streams.map(stream => <article key={stream.stream_id} className="ce-member"><h4>{stream.configuration_id} · {stream.status}</h4><p>已计分 {stream.scored} / 请求 {stream.requested_slots} · 配置参考分母 {stream.full_denominator}<br/>成功 {stream.success} · 失败 {stream.failure} · 未执行 {stream.unexecuted} · 拒绝候选 {stream.rejected}</p>{!!stream.reasons.length && <p>{stream.reasons.join('；')}</p>}<button className="button secondary" aria-pressed={streamId === stream.stream_id} onClick={() => {setStreamId(stream.stream_id); setOffset(0); setCandidateKey('')}}>查看 {stream.configuration_id} 候选</button></article>)}</div>{streamId && <><h4>候选历史</h4>{page.items.map(item => <p key={`${item.candidate_seed}:${item.attempt}`}>槽位 {item.slot_index + 1} · 候选种子 {item.candidate_seed} · 尝试 {item.attempt} · {item.status} / {item.outcome || '尚未结束'} · 返回动作 {item.returned_actions ?? '—'} <button className="text-button" onClick={() => setCandidateKey(`${item.candidate_seed}/${item.attempt}`)}>查看候选证据</button></p>)}<div className="ce-pagination"><button className="text-button" disabled={!offset} onClick={() => {setOffset(old => old - 25); setCandidateKey('')}}>上一页候选</button><span>{page.total ? offset + 1 : 0}–{Math.min(offset + 25, page.total)} / {page.total}</span><button className="text-button" disabled={offset + 25 >= page.total} onClick={() => {setOffset(old => old + 25); setCandidateKey('')}}>下一页候选</button></div></>}{detail && <div className="ce-evidence"><h4>候选完整证据</h4><div className="ce-images">{detail.media.map(item => <figure key={item.name}><img src={item.url} alt={item.name}/><figcaption>{item.name}</figcaption></figure>)}</div><details><summary>原生候选与台账证据</summary><pre>{JSON.stringify(detail, null, 2)}</pre></details></div>}</div>
}
