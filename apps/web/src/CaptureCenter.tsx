import { useEffect, useRef, useState } from 'react'
import { Gamepad2, Keyboard, LoaderCircle, Play, Save, Square } from 'lucide-react'
import { api } from './api'
import './capture.css'

type Options = {items: {id: string; available: boolean; reason?: string}[]; lease_seconds: number}
type Capture = {id: string; token?: string; status: string; steps: number; sequence?: number; frame_jpeg?: string; target_m?: number[]; goal_m?: number[]; elapsed_seconds?: number; dataset_id?: string; reason?: string; recovery_directory?: string; quality?: {native_success: boolean; goal_distance_m: number}}
const terminal = new Set(['saved', 'rejected', 'cancelled', 'expired', 'failed', 'interrupted'])
const labels: Record<string, string> = {running: '采集中', saved: '已保存', rejected: '未通过任务成功校验', cancelled: '已取消', expired: '预算或连接租约已到期', failed: '采集失败', interrupted: '服务重启后已停止'}
const directionKeys: Record<string, number[]> = {KeyW: [1, 0, 0], KeyS: [-1, 0, 0], KeyA: [0, 1, 0], KeyD: [0, -1, 0], KeyQ: [0, 0, 1], KeyE: [0, 0, -1]}

export default function CaptureCenter() {
  const [options, setOptions] = useState<Options | null>(null)
  const [device, setDevice] = useState('keyboard_mouse')
  const [split, setSplit] = useState('TRAIN')
  const [seed, setSeed] = useState(42)
  const [seconds, setSeconds] = useState(300)
  const [session, setSession] = useState<Capture | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [gamepad, setGamepad] = useState('未连接')
  const token = useRef('')
  const latest = useRef<Capture | null>(null)
  const keys = useRef(new Set<string>())
  const pointer = useRef<number[] | null>(null)
  const operation = useRef<'finish' | 'cancel' | null>(null)
  const running = !!session && !terminal.has(session.status)
  latest.current = session

  useEffect(() => { void api<Options>('/capture-options').then(setOptions).catch(e => setError(String(e))) }, [])
  useEffect(() => {
    const release = () => { keys.current.clear(); pointer.current = null }
    const down = (event: KeyboardEvent) => {
      if (event.target instanceof HTMLInputElement || event.target instanceof HTMLSelectElement || event.target instanceof HTMLTextAreaElement) return
      if (event.code === 'Space' || event.code in directionKeys) { event.preventDefault(); keys.current.add(event.code) }
    }
    const up = (event: KeyboardEvent) => { keys.current.delete(event.code) }
    window.addEventListener('keydown', down); window.addEventListener('keyup', up); window.addEventListener('blur', release)
    document.addEventListener('visibilitychange', release)
    return () => { window.removeEventListener('keydown', down); window.removeEventListener('keyup', up); window.removeEventListener('blur', release); document.removeEventListener('visibilitychange', release) }
  }, [])

  useEffect(() => {
    if (!session?.id || terminal.has(session.status)) return
    const id = session.id
    let disposed = false, flight = false, lastHeartbeat = 0, lastGamepad = 0, seenGamepad = false, deviceDisconnected = false
    const request = async (path: string, body?: unknown) => api<Capture>(`/capture-sessions/${id}/${path}`, {method: 'POST', headers: {'X-Capture-Token': token.current}, body: body === undefined ? undefined : JSON.stringify(body)})
    const tick = async () => {
      if (disposed || flight) return
      let velocity = [0, 0, 0], deadman = false
      if (device === 'gamepad') {
        const supported = typeof navigator.getGamepads === 'function'
        const pad = supported ? [...navigator.getGamepads()].find(p => p?.connected) : undefined
        if (pad) seenGamepad = true
        else if (seenGamepad) { deviceDisconnected = true; operation.current = 'cancel'; setBusy(true) }
        if (Date.now() - lastGamepad > 1000) { setGamepad(pad?.id || (supported ? '未连接' : '当前浏览器不支持 Gamepad')); lastGamepad = Date.now() }
        if (pad && document.hasFocus() && !document.hidden) {
          deadman = !!pad.buttons[0]?.pressed
          const axis = (index: number) => Math.abs(pad.axes[index] || 0) > .15 ? Math.max(-1, Math.min(1, pad.axes[index])) * .06 : 0
          velocity = [-axis(1), -axis(0), -axis(3)]
        }
      } else if (document.hasFocus() && !document.hidden) {
        deadman = keys.current.has('Space') || pointer.current !== null
        velocity = pointer.current || Object.entries(directionKeys).reduce((sum, [key, value]) => sum.map((n, i) => n + (keys.current.has(key) ? value[i] * .06 : 0)), [0, 0, 0])
      }
      const action = operation.current
      if (!action && !deadman && Date.now() - lastHeartbeat < 750) return
      flight = true
      try {
        let updated: Capture
        if (action) { operation.current = null; updated = await request(action) }
        else if (deadman) updated = await request('input', {protocol: 'local-capture-input.v1', sequence: (latest.current?.sequence || 0) + 1, deadman, velocity_m_s: velocity})
        else updated = await request('heartbeat')
        lastHeartbeat = Date.now()
        if (!disposed) { latest.current = updated; setSession(updated); setError(deviceDisconnected ? '手柄已断开，采集会话已停止并清理。' : '') }
      } catch (e) {
        keys.current.clear(); pointer.current = null
        if (!disposed) {
          setError(e instanceof Error ? e.message : String(e))
          // Synchronize terminal state after a native error or lease expiry.
          try { const updated = await api<Capture>(`/capture-sessions/${id}`, {headers: {'X-Capture-Token': token.current}}); if (!disposed) { latest.current = updated; setSession(updated) } } catch { /* show the original error */ }
        }
      } finally { flight = false; if (action && !disposed) setBusy(false) }
    }
    const timer = window.setInterval(() => void tick(), 50)
    void tick()
    return () => {
      disposed = true; window.clearInterval(timer); keys.current.clear(); pointer.current = null
      if (latest.current && !terminal.has(latest.current.status)) {
        void fetch(`/api/capture-sessions/${id}/cancel`, {method: 'POST', headers: {'X-Capture-Token': token.current}, keepalive: true}).catch(() => {})
      }
    }
  }, [session?.id, session?.status, device])

  const create = async () => {
    const recipe = options?.items.find(item => item.available)
    if (!recipe) return
    setBusy(true); setError(''); keys.current.clear(); pointer.current = null
    try {
      const result = await api<Capture>('/capture-sessions', {method: 'POST', body: JSON.stringify({recipe_id: recipe.id, device, seed, split, max_wall_seconds: seconds, max_steps: 1200})})
      token.current = result.token || ''; latest.current = result; setSession(result)
    } catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  const end = (value: 'finish' | 'cancel') => { keys.current.clear(); pointer.current = null; operation.current = value; setBusy(true) }
  const available = options?.items.some(item => item.available)
  const valid = Number.isInteger(seed) && seed >= 0 && seed <= 2147483647 && Number.isInteger(seconds) && seconds >= 10 && seconds <= 600
  return <section className="section-panel capture-panel">
    <div className="section-heading"><div><h2><Keyboard size={19}/>人工示范采集</h2><p>在原生 MuJoCo 环境操作 Portable Panda 推方块，成功后保存真实观测与动作。</p></div>{session && <span className="capture-status">{labels[session.status] || session.status}</span>}</div>
    {error && <div className="runtime-error" role="alert">{error}</div>}
    {!running && <div className="capture-setup">
      <label className="field">输入设备<select value={device} onChange={e => setDevice(e.target.value)}><option value="keyboard_mouse">键盘 / 屏幕按钮</option><option value="gamepad">手柄（浏览器 Gamepad）</option></select></label>
      <label className="field">数据划分<select value={split} onChange={e => setSplit(e.target.value)}><option value="TRAIN">TRAIN</option><option value="DEV">DEV</option></select></label>
      <label className="field">场景种子<input type="number" min="0" max="2147483647" value={seed} onChange={e => setSeed(Number(e.target.value))}/></label>
      <label className="field">会话上限（秒）<input type="number" min="10" max="600" value={seconds} onChange={e => setSeconds(Number(e.target.value))}/></label>
      <button className="button primary" disabled={busy || !available || !valid} onClick={() => void create()}>{busy ? <LoaderCircle size={16} className="spin"/> : <Play size={16}/>}开始采集</button>
    </div>}
    {!available && options && <p className="capture-note">{options.items[0]?.reason || '当前运行环境尚无已验收的 Portable MuJoCo 配方。请先完成原生验收。'}</p>}
    <div className="capture-layout">
      <div className="capture-view">{session?.frame_jpeg ? <img src={`data:image/jpeg;base64,${session.frame_jpeg}`} alt="MuJoCo 原生相机实时画面"/> : <div className="empty-state"><Gamepad2 size={36}/><strong>{running ? '正在读取原生画面' : '开始会话后显示真实相机画面'}</strong><p>将橙色方块推到绿色目标，松开方向并保持启用几步让方块停稳，然后保存。</p></div>}<div className="capture-metrics"><span>控制步 <b>{session?.steps || 0} / 1200</b></span><span>已用时间 <b>{session?.elapsed_seconds?.toFixed(1) || '0'} s</b></span></div></div>
      <div className="capture-controls">
        <h3>{device === 'gamepad' ? '手柄控制' : '键鼠控制'}</h3>
        {device === 'gamepad' ? <><p>按住按钮 0（通常为 A / ×）启用；左摇杆控制 X/Y，右摇杆纵轴控制高度。松开按钮立即停止接收动作。</p><p className="capture-note">设备：{gamepad}。浏览器可能需要先按下手柄按钮；首次使用请确认轴映射。</p></> : <><p>按住空格启用，W/S 沿 X，A/D 沿 Y，Q/E 升降。也可按住下方按钮移动；松开立即停止。</p><div className="capture-directions">{[['X +', [.06, 0, 0]], ['X −', [-.06, 0, 0]], ['Y +', [0, .06, 0]], ['Y −', [0, -.06, 0]], ['升高 Q', [0, 0, .06]], ['降低 E', [0, 0, -.06]], ['保持 / 等待稳定', [0, 0, 0]]].map(([label, vector]) => <button className="button secondary" key={String(label)} disabled={!running || busy} onPointerDown={e => { e.currentTarget.setPointerCapture(e.pointerId); pointer.current = vector as number[] }} onPointerUp={() => {pointer.current = null}} onPointerCancel={() => {pointer.current = null}} onLostPointerCapture={() => {pointer.current = null}}>{String(label)}</button>)}</div></>}
        {session?.target_m && <p className="capture-note">目标位置（米）：{session.target_m.map(n => n.toFixed(3)).join(' / ')}</p>}
        {running && <div className="capture-actions"><button className="button primary" disabled={busy || !session.steps} onClick={() => end('finish')}><Save size={16}/>结束并校验保存</button><button className="button secondary" disabled={busy} onClick={() => end('cancel')}><Square size={15}/>取消并清理</button></div>}
        <p className="capture-note">每个有效输入仅执行一个物理控制步。断联 {options?.lease_seconds || 8} 秒、预算耗尽或离开本页会停止并清理未发布数据。此任务使用 Panda 运动学与简化碰撞体。</p>
      </div>
    </div>
    {session?.dataset_id && <p className="capture-result" role="status">已发布数据集 {session.dataset_id}。可在“数据集”下载、回放，并作为同一 MuJoCo 配方的示范扩增来源。</p>}
    {session?.status === 'rejected' && <p className="capture-note">本次示范未达到原生成功条件，未发布数据集。最终距目标 {session.quality?.goal_distance_m?.toFixed(3)} 米；请重新采集。</p>}
    {session?.recovery_directory && <p className="capture-note">发布失败，但完整采集候选已保留在 {session.recovery_directory}。修复错误后需重新校验身份和来源再恢复发布。</p>}
    <details className="capture-protocol"><summary>外部设备 / VR 输入协议</summary><p>外部设备可通过 local-capture-input.v1 提交世界坐标速度（米/秒）和启用开关，使用会话凭证与连续序号。适配器须将设备参考系转换为机器人基座原点、右手 Z 向上的坐标系。VR 和真机硬件尚未连接验收；此入口不控制真实机器人。</p><pre>{`POST /api/capture-sessions/{id}/input\nX-Capture-Token: <会话创建返回的 token>\n{"protocol":"local-capture-input.v1","sequence":1,\n "deadman":true,"velocity_m_s":[0.06,0,0]}`}</pre><p>每轴速度上限 0.1 m/s，合速度上限 0.15 m/s。无输入时每秒调用一次 heartbeat；完成时调用 finish，放弃时调用 cancel。完整约定见工程 docs/data-capture.md。</p></details>
  </section>
}
