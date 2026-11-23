import { Fragment, useCallback, useEffect, useRef, useState } from 'react'
import { Gamepad2, Keyboard, LoaderCircle, Play, Save, Square } from 'lucide-react'
import { api, fetchApi } from '../../shared/api'
import { readQueuedCapture, rememberQueuedCapture } from '../../shared/pending-capture'
import { workspaceHref } from '../../shared/workspace-navigation'
import type { Reference } from '../resources/ResourceCenter'
import './capture.css'

type Controls = {
  protocol: string
  arms: string[]
  angular_velocity_supported: boolean
  gripper_supported: boolean
  control_window: string
}
type Choice = {
  id: string
  task_id: string
  capture_backend: string
  available: boolean
  preflight_required?: boolean
  reason?: string
  controls: Controls
  validation_status?: string
  validation_quantity_shortfall?: boolean
  validation_accepted_episodes?: number
  validation_target_episodes?: number
  validation_note?: string
}
type Options = {
  items: Choice[]
  async_creation?: boolean
  lease_seconds: number
  checks?: { task_id: string; phase: string; refreshing: boolean }[]
}
type Capture = {
  id: string
  token?: string
  request_key?: string
  status: string
  steps: number
  sequence?: number
  revision?: number
  physics_steps?: number
  native_success?: boolean
  episode_complete?: boolean
  request?: { recipe_id?: string; seed?: number }
  robot_object_contact_steps?: number
  mode?: 'initial_state' | 'keyboard_control'
  frame_jpeg?: string
  state?: Record<string, unknown>
  source?: {
    instance: Reference
    scene: Reference
    snapshot_sha256: string
    state_sha256: string
    rgb_sha256: string
  }
  target_m?: number[]
  goal_m?: number[]
  elapsed_seconds?: number
  dataset_id?: string
  reason?: string
  recovery_directory?: string
  quality?: {
    native_success: boolean
    rgb_valid?: boolean
    reason?: string
    keyboard_steps?: number
    settle_steps?: number
    goal_distance_m?: number
    grasped_frames?: number
    peak_grasped_lift_m?: number
    predicate?:
      | {
          checks: Record<string, boolean>
          final_distance_m: number
          consecutive_success_steps: number
          required_consecutive_success_steps: number
        }
      | {
          is_grasped: boolean
          is_obj_placed: boolean
          is_robot_static: boolean
          success: boolean
        }
  }
}
const terminal = new Set(['saved', 'rejected', 'cancelled', 'expired', 'failed', 'interrupted'])
const pickCubeRecipe = 'maniskill.PickCube-v1.capture.v1'
const labels: Record<string, string> = {
  queued: '等待采集 Worker',
  running: '采集中',
  saved: '已保存',
  rejected: '未通过任务成功校验',
  cancelled: '已取消',
  expired: '预算或连接租约已到期',
  failed: '采集失败',
  interrupted: '服务重启后已停止',
}
const rejectionReasons: Record<string, string> = {
  empty_trajectory: '尚无有效键鼠控制步',
  native_task_failure: '任务原生成功条件未满足',
  step_budget: '剩余控制步不足以完成稳定性校验',
  byte_budget: '剩余录制容量不足以完成稳定性校验',
  invalid_rgb: '采集的相机帧未通过 RGB 校验',
  publication_failed: '示范数据集发布失败',
}
const successChecks: Record<string, string> = {
  near_goal: '物块到达目标',
  displaced_toward_goal: '物块朝目标产生足够位移',
  height_preserved: '物块高度保持在允许范围',
  low_velocity: '物块速度降至阈值内',
  physically_supported: '物块保持物理支撑',
  robot_contact_observed: '检测到机械臂与物块接触',
}
const directionKeys: Record<string, number[]> = {
  KeyW: [1, 0, 0],
  KeyS: [-1, 0, 0],
  KeyA: [0, 1, 0],
  KeyD: [0, -1, 0],
  KeyQ: [0, 0, 1],
  KeyE: [0, 0, -1],
}

function InitialPositions({
  state,
  composed,
  moving,
}: {
  state: Record<string, unknown>
  composed?: boolean
  moving?: boolean
}) {
  function position(composedKey: string, poseKey: string) {
    const value = state[composed ? composedKey : poseKey]
    return Array.isArray(value) && value.length >= 3 && value.slice(0, 3).every(Number.isFinite)
      ? value
          .slice(0, 3)
          .map((n: number) => n.toFixed(4))
          .join(' / ')
      : '—'
  }
  return (
    <dl className="registry-metadata" aria-label={moving ? '当前世界坐标（米）' : '初态世界坐标（米）'}>
      <dt>物块位置（米）</dt>
      <dd>{position('object_position_m', 'state__object_pose_world_wxyz')}</dd>
      <dt>夹爪位置（米）</dt>
      <dd>{position('tcp_position_m', 'state__tcp_pose_world_wxyz')}</dd>
      <dt>目标位置（米）</dt>
      <dd>{position('goal_position_m', 'state__goal_pose_world_wxyz')}</dd>
    </dl>
  )
}

function cancelOnLeave(id: string, token: string) {
  void fetchApi(`/api/capture-sessions/${id}/cancel`, {
    method: 'POST',
    headers: { 'X-Capture-Token': token },
    keepalive: true,
  }).catch(() => {})
}

export default function CaptureCenter({
  initialRecipe,
  instance,
}: { initialRecipe?: string; instance?: Reference } = {}) {
  const [options, setOptions] = useState<Options | null>(null)
  const [selected, setSelected] = useState('')
  const selectionTouched = useRef(false)
  const [arm, setArm] = useState('single')
  const [gripper, setGripper] = useState(1)
  const [angularAxis, setAngularAxis] = useState(2)
  const choice = options?.items.find((item) => item.id === selected)
  const controlValues = useRef({ arm, gripper, angularAxis })
  controlValues.current = { arm, gripper, angularAxis }
  const selectGripper = useCallback((value: number) => {
    controlValues.current.gripper = value
    setGripper(value)
  }, [])
  const rotation = useRef(0)
  const [device, setDevice] = useState('keyboard_mouse')
  const [split, setSplit] = useState('TRAIN')
  const [seed, setSeed] = useState(42)
  const [seconds, setSeconds] = useState(300)
  const [session, setSession] = useState<Capture | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [resumeAttempt, setResumeAttempt] = useState(0)
  const [resumeError, setResumeError] = useState(false)
  const [gamepad, setGamepad] = useState('未连接')
  const mounted = useRef(false)
  const previousSource = useRef<Capture['source']>(undefined)
  const [reopenMatch, setReopenMatch] = useState<boolean | null>(null)
  const [initialState, setInitialState] = useState<Record<string, unknown> | null>(null)
  const token = useRef('')
  const latest = useRef<Capture | null>(null)
  // Fixed with the session; the setup form is hidden while it runs.
  const inputProtocol = useRef('local-capture-input.v1')
  const keys = useRef(new Set<string>())
  const pointer = useRef<number[] | null>(null)
  const operation = useRef<'finish' | 'cancel' | null>(null)
  const isComposed = !!instance
  const pickCube = selected === pickCubeRecipe
  const pickCubeSession = !!session && (session.request?.recipe_id ?? selected) === pickCubeRecipe
  const queued = session?.status === 'queued'
  const running = !!session && !queued && !terminal.has(session.status)
  const composedControl = isComposed && session?.mode === 'keyboard_control' && running
  const movementEnabled = running && !busy && !session.episode_complete
  latest.current = session

  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      const active = latest.current
      if (active && !terminal.has(active.status)) {
        rememberQueuedCapture(null)
        cancelOnLeave(active.id, token.current)
      }
    }
  }, [])
  useEffect(() => {
    const saved = !isComposed && readQueuedCapture()
    if (!saved) return
    let disposed = false
    setBusy(true)
    setResumeError(false)
    void api<Capture>(`/capture-requests?resume_id=${saved.id}`, {
      method: 'POST',
      headers: { 'Idempotency-Key': saved.key },
      body: saved.body,
    })
      .then((value) => {
        if (disposed) return
        if (value.id !== saved.id || !value.token) throw new Error('采集回执与原会话不一致')
        token.current = value.token
        inputProtocol.current = saved.protocol
        selectionTouched.current = true
        setSelected(saved.recipe)
        setDevice(saved.device)
        setError('')
        latest.current = value
        setSession(value)
        if (value.status !== 'queued') rememberQueuedCapture(null)
      })
      .catch((e) => {
        if (disposed) return
        setError(e instanceof Error ? e.message : String(e))
        if ([403, 404, 409].includes(e?.status)) rememberQueuedCapture(null)
        else setResumeError(true)
      })
      .finally(() => {
        if (!disposed) setBusy(false)
      })
    return () => {
      disposed = true
    }
  }, [isComposed, resumeAttempt])
  useEffect(() => {
    if (isComposed) return
    let disposed = false
    selectionTouched.current = false
    let initialized = false
    let timer: number | undefined
    const readOptions = async () => {
      try {
        const value = await api<Options>('/capture-options')
        if (disposed) return
        setOptions(value)
        const pending = value.checks?.some((check) => check.refreshing)
        const first = initialRecipe
          ? value.items.find((item) => item.id === initialRecipe)
          : value.items.find((item) => item.available) || (!pending && value.items[0])
        if (!first && initialRecipe) setError('所选任务未登记原生采集入口')
        if (!initialized && !selectionTouched.current && first) {
          setSelected(first.id)
          setArm(first.controls.arms[0])
          initialized = true
        }
        if (pending) timer = window.setTimeout(readOptions, 1200)
      } catch (e) {
        if (!disposed) setError(String(e))
      }
    }
    void readOptions()
    return () => {
      disposed = true
      if (timer !== undefined) window.clearTimeout(timer)
    }
  }, [isComposed, initialRecipe])
  useEffect(() => {
    if (!running || (isComposed && !composedControl)) return
    const release = () => {
      keys.current.clear()
      pointer.current = null
      rotation.current = 0
    }
    const down = (event: KeyboardEvent) => {
      if (
        event.target instanceof HTMLInputElement ||
        event.target instanceof HTMLSelectElement ||
        event.target instanceof HTMLTextAreaElement
      )
        return
      if (pickCube && device === 'keyboard_mouse' && (event.code === 'KeyG' || event.code === 'KeyF')) {
        event.preventDefault()
        selectGripper(event.code === 'KeyG' ? -1 : 1)
      } else if (event.code === 'Space' || event.code in directionKeys) {
        event.preventDefault()
        if ((!composedControl && !pickCube) || !event.repeat) keys.current.add(event.code)
      }
    }
    const up = (event: KeyboardEvent) => {
      keys.current.delete(event.code)
    }
    window.addEventListener('keydown', down)
    window.addEventListener('keyup', up)
    window.addEventListener('blur', release)
    document.addEventListener('visibilitychange', release)
    return () => {
      window.removeEventListener('keydown', down)
      window.removeEventListener('keyup', up)
      window.removeEventListener('blur', release)
      document.removeEventListener('visibilitychange', release)
    }
  }, [isComposed, composedControl, running, pickCube, device, selectGripper])

  useEffect(() => {
    if (!session?.id || terminal.has(session.status)) return
    const id = session.id
    const pressed = keys.current
    let disposed = false,
      flight = false,
      lastHeartbeat = 0,
      lastGamepad = 0,
      seenGamepad = false,
      deviceDisconnected = false
    const request = async (path: string, body?: unknown) => {
      const headers: Record<string, string> = { 'X-Capture-Token': token.current }
      const revision = latest.current?.revision
      if (revision !== undefined) {
        headers['Idempotency-Key'] = crypto.randomUUID()
        headers['X-Capture-Revision'] = String(revision)
      }
      const send = () =>
        api<Capture>(`/capture-sessions/${id}/${path}`, {
          method: 'POST',
          headers,
          body: body === undefined ? undefined : JSON.stringify(body),
        })
      try {
        return await send()
      } catch (error) {
        const status = (error as { status?: number }).status
        if (disposed || revision === undefined || (status !== undefined && status !== 503)) throw error
        return send()
      }
    }
    const tick = async () => {
      if (disposed || flight || (latest.current && terminal.has(latest.current.status))) return
      if (latest.current?.status === 'queued' && operation.current !== 'cancel') {
        if (Date.now() - lastHeartbeat < 750) return
        flight = true
        lastHeartbeat = Date.now()
        try {
          const value = await api<Capture>(`/capture-sessions/${id}`, { headers: { 'X-Capture-Token': token.current } })
          if (!disposed) {
            latest.current = value
            setSession(value)
            if (value.status !== 'queued') {
              rememberQueuedCapture(null)
              if (value.steps === 0) setInitialState(value.state ?? null)
            }
            setError('')
          }
        } catch (e) {
          if (!disposed) setError(e instanceof Error ? e.message : String(e))
        } finally {
          flight = false
        }
        return
      }
      let velocity = [0, 0, 0],
        deadman = false
      const values = controlValues.current
      let requestedGripper = values.gripper
      if (device === 'gamepad') {
        const supported = typeof navigator.getGamepads === 'function'
        const pad = supported ? [...navigator.getGamepads()].find((p) => p?.connected) : undefined
        if (pad) seenGamepad = true
        else if (seenGamepad) {
          deviceDisconnected = true
          operation.current = 'cancel'
          setBusy(true)
        }
        if (Date.now() - lastGamepad > 1000) {
          setGamepad(pad?.id || (supported ? '未连接' : '当前浏览器不支持 Gamepad'))
          lastGamepad = Date.now()
        }
        if (pad && document.hasFocus() && !document.hidden) {
          deadman = !!pad.buttons[0]?.pressed
          const axis = (index: number) =>
            Math.abs(pad.axes[index] || 0) > 0.15 ? Math.max(-1, Math.min(1, pad.axes[index])) * 0.06 : 0
          velocity = [-axis(1), -axis(0), -axis(3)]
          if (pad.buttons[4]?.pressed) {
            requestedGripper = -1
            selectGripper(-1)
          }
          if (pad.buttons[5]?.pressed) {
            requestedGripper = 1
            selectGripper(1)
          }
        }
      } else if ((!isComposed || composedControl) && document.hasFocus() && !document.hidden) {
        velocity =
          pointer.current ||
          Object.entries(directionKeys).reduce(
            (sum, [key, value]) => sum.map((n, i) => n + (keys.current.has(key) ? value[i] * 0.06 : 0)),
            [0, 0, 0],
          )
        deadman =
          pointer.current !== null ||
          rotation.current !== 0 ||
          (keys.current.has('Space') && (!composedControl || velocity.some((v) => v !== 0)))
      }
      const action = operation.current
      if (latest.current?.episode_complete) deadman = false
      if (!action && !deadman && Date.now() - lastHeartbeat < 750) return
      flight = true
      try {
        let updated: Capture
        if (action) {
          operation.current = null
          updated = await request(action)
        } else if (deadman) {
          const protocol = inputProtocol.current
          const extra =
            protocol === 'local-capture-input.v2'
              ? {
                  arm: values.arm,
                  frame: 'world',
                  gripper: requestedGripper,
                  angular_velocity_rad_s: [0, 1, 2].map((i) =>
                    i === values.angularAxis ? rotation.current * 0.25 : 0,
                  ),
                }
              : {}
          updated = await request('input', {
            protocol,
            sequence: (latest.current?.sequence || 0) + 1,
            deadman,
            velocity_m_s: velocity,
            ...extra,
          })
        } else updated = await request('heartbeat')
        lastHeartbeat = Date.now()
        if (!disposed) {
          latest.current = updated
          setSession(updated)
          if (terminal.has(updated.status)) rememberQueuedCapture(null)
          setError(deviceDisconnected ? '手柄已断开，采集会话已停止并清理。' : '')
        }
      } catch (e) {
        keys.current.clear()
        pointer.current = null
        rotation.current = 0
        if (!disposed) {
          setError(e instanceof Error ? e.message : String(e))
          // Synchronize terminal state after a native error or lease expiry.
          try {
            const updated = await api<Capture>(`/capture-sessions/${id}`, {
              headers: { 'X-Capture-Token': token.current },
            })
            if (!disposed) {
              latest.current = updated
              setSession(updated)
            }
          } catch {
            /* show the original error */
          }
        }
      } finally {
        flight = false
        if (!disposed && (action || (latest.current && terminal.has(latest.current.status)))) setBusy(false)
      }
    }
    const timer = window.setInterval(() => void tick(), 50)
    void tick()
    return () => {
      disposed = true
      window.clearInterval(timer)
      pressed.clear()
      pointer.current = null
      rotation.current = 0
    }
  }, [session?.id, session?.status, device, isComposed, composedControl, selectGripper])

  const create = async (mode?: 'keyboard_control') => {
    const recipe = choice && (choice.available || choice.preflight_required === true) ? choice : null
    if ((!recipe && !instance) || busy || !valid) return
    setBusy(true)
    setError('')
    keys.current.clear()
    pointer.current = null
    operation.current = null
    rotation.current = 0
    if (pickCube) selectGripper(1)
    setInitialState(null)
    setReopenMatch(null)
    setSession(null)
    try {
      const path = instance
        ? '/capture-sessions/composed-initial-state'
        : options?.async_creation
          ? '/capture-requests'
          : '/capture-sessions'
      const body = instance
        ? { instance, max_wall_seconds: seconds, mode }
        : { recipe_id: recipe!.id, device, seed, split, max_wall_seconds: seconds, max_steps: 1200 }
      const encoded = JSON.stringify(body)
      const result = await api<Capture>(path, {
        method: 'POST',
        persistSubmission: true,
        body: encoded,
      })
      if (!mounted.current) {
        if (result.token) cancelOnLeave(result.id, result.token)
        return
      }
      token.current = result.token || ''
      inputProtocol.current = recipe?.controls.protocol || 'local-capture-input.v1'
      if (recipe && result.status === 'queued' && result.request_key) {
        rememberQueuedCapture({
          id: result.id,
          key: result.request_key,
          body: encoded,
          protocol: inputProtocol.current,
          recipe: recipe.id,
          device,
        })
      }
      if (instance && result.source) {
        const previous = previousSource.current
        if (previous?.instance.version_id === instance.version_id) {
          setReopenMatch(
            previous.snapshot_sha256 === result.source.snapshot_sha256 &&
              previous.state_sha256 === result.source.state_sha256 &&
              previous.rgb_sha256 === result.source.rgb_sha256,
          )
        }
        previousSource.current = result.source
      } else if (result.steps === 0) setInitialState(result.state ?? null)
      latest.current = result
      setSession(result)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }
  const end = (value: 'finish' | 'cancel') => {
    keys.current.clear()
    pointer.current = null
    rotation.current = 0
    operation.current = value
    setBusy(true)
  }
  const available = choice?.available
  const preflightRequired = !available && choice?.preflight_required === true
  const canStart = available || preflightRequired
  const valid =
    Number.isInteger(seed) &&
    seed >= 0 &&
    seed <= 2147483647 &&
    Number.isInteger(seconds) &&
    seconds >= 10 &&
    seconds <= 600
  const directionButtons = (
    <div className="capture-directions">
      {[
        ['X +', [0.06, 0, 0]],
        ['X −', [-0.06, 0, 0]],
        ['Y +', [0, 0.06, 0]],
        ['Y −', [0, -0.06, 0]],
        ['升高 Q', [0, 0, 0.06]],
        ['降低 E', [0, 0, -0.06]],
        ...(pickCube
          ? [
              ['闭合夹爪', [0, 0, 0], -1],
              ['张开夹爪', [0, 0, 0], 1],
            ]
          : []),
        ...(!isComposed ? [['保持 / 等待稳定', [0, 0, 0]]] : []),
      ].map(([label, vector, grip]) => (
        <button
          className="button secondary"
          key={String(label)}
          disabled={!movementEnabled}
          onPointerDown={(e) => {
            e.currentTarget.setPointerCapture(e.pointerId)
            if (typeof grip === 'number') selectGripper(grip)
            pointer.current = vector as number[]
          }}
          onClick={typeof grip === 'number' ? () => selectGripper(grip) : undefined}
          onPointerUp={() => {
            pointer.current = null
          }}
          onPointerCancel={() => {
            pointer.current = null
          }}
          onLostPointerCapture={() => {
            pointer.current = null
          }}
        >
          {String(label)}
        </button>
      ))}
    </div>
  )
  if (instance) {
    const quality = session?.quality
    const predicate = quality?.predicate && 'checks' in quality.predicate ? quality.predicate : undefined
    const missingChecks = Object.entries(predicate?.checks ?? {})
      .filter(([, passed]) => !passed)
      .map(([name]) => successChecks[name] ?? name)
    const reason = session?.status === 'rejected' ? quality?.reason || session.reason : session?.reason
    return (
      <section className="section-panel capture-panel" aria-label="推块实例首帧">
        <div className="section-heading">
          <h3>{composedControl ? '推块实例键鼠操控' : '推块实例首帧'}</h3>
        </div>
        <div className="capture-actions">
          {running ? (
            <>
              {composedControl && (
                <button className="button primary" disabled={busy} onClick={() => end('finish')}>
                  <Save size={16} />
                  结束并校验保存
                </button>
              )}
              <button className="button secondary" disabled={busy} onClick={() => end('cancel')}>
                <Square size={16} />
                {composedControl ? '停止键鼠操控' : '关闭初态预览'}
              </button>
            </>
          ) : (
            <>
              <button className="button secondary" disabled={busy} onClick={() => void create()}>
                <Play size={16} />
                打开保存的初态
              </button>
              <button className="button primary" disabled={busy} onClick={() => void create('keyboard_control')}>
                <Keyboard size={16} />
                开始键鼠操控
              </button>
            </>
          )}
          {busy && (
            <span role="status">
              <LoaderCircle size={16} className="spin" />
              正在处理…
            </span>
          )}
        </div>
        {error && (
          <p className="runtime-error" role="alert">
            {error}
          </p>
        )}
        {running && session && (
          <div className="capture-layout">
            <div className="capture-view">
              {session.frame_jpeg ? (
                <img
                  src={`data:image/jpeg;base64,${session.frame_jpeg}`}
                  alt={composedControl ? '推块实例原生相机实时画面' : '从保存的推块实例恢复的原生相机首帧'}
                />
              ) : (
                <p role="status">正在读取首帧…</p>
              )}
            </div>
            <div>
              {reopenMatch !== null && (
                <p role={reopenMatch ? 'status' : 'alert'}>
                  {reopenMatch
                    ? '与上次打开的快照、恢复状态和原生 RGB 一致。'
                    : '两次打开的快照、恢复状态或原生 RGB 摘要不同。'}
                </p>
              )}
              {composedControl && (
                <div className="capture-controls">
                  <p>按住空格和方向键移动。W/S 沿 X，A/D 沿 Y，Q/E 沿 Z。也可按住下方方向按钮。</p>
                  {directionButtons}
                  <p className="capture-metrics">
                    <span>
                      控制步 <b>{session.steps}</b>
                    </span>
                    <span>
                      物理步 <b>{session.physics_steps}</b>
                    </span>
                    {session.robot_object_contact_steps !== undefined && (
                      <span>
                        与物块接触的控制步 <b>{session.robot_object_contact_steps}</b>
                      </span>
                    )}
                  </p>
                </div>
              )}
              {session.state && <InitialPositions state={session.state} composed moving={composedControl} />}
              {session.source && (
                <details>
                  <summary>核对实例版本与首帧摘要</summary>
                  <dl className="registry-metadata">
                    <dt>实例版本</dt>
                    <dd>{session.source.instance.version_id}</dd>
                    <dt>场景版本</dt>
                    <dd>{session.source.scene.version_id}</dd>
                    <dt>保存的快照 SHA-256</dt>
                    <dd>{session.source.snapshot_sha256}</dd>
                    <dt>恢复状态 SHA-256</dt>
                    <dd>{session.source.state_sha256}</dd>
                    <dt>原生 RGB SHA-256</dt>
                    <dd>{session.source.rgb_sha256}</dd>
                  </dl>
                </details>
              )}
            </div>
          </div>
        )}
        {session && !running && (
          <>
            <p role="status">
              {labels[session.status] || session.status}
              {reason && reason !== 'operator_finished' && ` / ${rejectionReasons[reason] ?? reason}`}
            </p>
            {quality && (
              <dl className="registry-metadata" aria-label="示范校验结果">
                <dt>原生任务成功</dt>
                <dd>{quality.native_success ? '是' : '否'}</dd>
                {quality.keyboard_steps !== undefined && (
                  <>
                    <dt>键鼠控制步</dt>
                    <dd>{quality.keyboard_steps}</dd>
                  </>
                )}
                {quality.settle_steps !== undefined && (
                  <>
                    <dt>稳定性校验步</dt>
                    <dd>{quality.settle_steps}</dd>
                  </>
                )}
                {predicate && (
                  <>
                    <dt>物块到目标距离</dt>
                    <dd>{predicate.final_distance_m.toFixed(4)} m</dd>
                    <dt>连续达标步数</dt>
                    <dd>
                      {predicate.consecutive_success_steps} / {predicate.required_consecutive_success_steps}
                    </dd>
                    {missingChecks.length > 0 && (
                      <>
                        <dt>未满足条件</dt>
                        <dd>{missingChecks.join('、')}</dd>
                      </>
                    )}
                  </>
                )}
              </dl>
            )}
            {session.status === 'saved' && session.dataset_id && (
              <p className="capture-result">
                数据集 {session.dataset_id} /{' '}
                <a href={workspaceHref('data', 'datasets', { dataset_id: session.dataset_id })}>查看已保存的数据集</a>
              </p>
            )}
            {session.recovery_directory && (
              <p className="capture-note">完整采集候选已保留在 {session.recovery_directory}，可用于发布恢复。</p>
            )}
          </>
        )}
      </section>
    )
  }
  const finalPickCube = session?.quality?.predicate
  const pickCubeResult = finalPickCube && 'is_grasped' in finalPickCube ? finalPickCube : undefined
  return (
    <section className="section-panel capture-panel">
      <div className="section-heading">
        <div>
          <h2>
            <Keyboard size={16} />
            人工示范采集
          </h2>
        </div>
        {session && <span className="capture-status">{labels[session.status] || session.status}</span>}
      </div>
      {error && (
        <div className="runtime-error" role="alert">
          {error}
        </div>
      )}
      {resumeError && (
        <button
          type="button"
          className="button secondary"
          disabled={busy}
          onClick={() => setResumeAttempt((n) => n + 1)}
        >
          重试读取原采集会话
        </button>
      )}
      {queued && session && (
        <div className="capture-actions">
          <p role="status">采集会话 {session.id} 已接单，正在等待原生校验和 Worker 启动。</p>
          <button type="button" className="button secondary" disabled={busy} onClick={() => end('cancel')}>
            <Square size={16} />
            取消并清理
          </button>
        </div>
      )}
      {!queued && !running && !resumeError && (
        <div className="capture-setup">
          {options?.checks
            ?.filter((check) => check.refreshing)
            .map((check) => (
              <p role="status" key={check.task_id}>
                正在核对采集能力 · {check.phase} · {check.task_id}
              </p>
            ))}
          <label className="field">
            原生任务
            <select
              value={selected}
              onChange={(e) => {
                selectionTouched.current = true
                setSelected(e.target.value)
                const item = options?.items.find((x) => x.id === e.target.value)
                setArm(item?.controls.arms[0] || 'single')
                selectGripper(1)
              }}
            >
              {options?.items.map((item) => (
                <option key={item.id} value={item.id}>
                  {item.task_id} / {item.capture_backend}
                  {item.available ? '' : item.preflight_required ? '（待预检）' : '（待验收）'}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            输入设备
            <select value={device} onChange={(e) => setDevice(e.target.value)}>
              <option value="keyboard_mouse">键盘 / 屏幕按钮</option>
              <option value="gamepad">手柄（浏览器 Gamepad）</option>
            </select>
          </label>
          <label className="field">
            数据划分
            <select value={split} onChange={(e) => setSplit(e.target.value)}>
              <option value="TRAIN">TRAIN</option>
              <option value="DEV">DEV</option>
            </select>
          </label>
          <label className="field">
            场景种子
            <input
              type="number"
              min="0"
              max="2147483647"
              value={seed}
              onChange={(e) => setSeed(Number(e.target.value))}
            />
          </label>
          <label className="field">
            会话上限（秒）
            <input
              type="number"
              min="10"
              max="600"
              value={seconds}
              onChange={(e) => setSeconds(Number(e.target.value))}
            />
          </label>
          <button className="button primary" disabled={busy || !canStart || !valid} onClick={() => void create()}>
            {busy ? <LoaderCircle size={16} className="spin" /> : <Play size={16} />}
            {preflightRequired ? (busy ? '正在预检并开始…' : '预检并开始采集') : '开始采集'}
          </button>
        </div>
      )}
      {!available && options && (
        <p className="capture-note">
          {preflightRequired && <strong>待预检：</strong>}
          {choice?.reason || (preflightRequired ? '开始时核验依赖与采集验收' : '当前任务尚未通过独立采集验收')}
        </p>
      )}
      {available && (choice?.validation_status === 'validated_partial' || choice?.validation_quantity_shortfall) && (
        <p className="capture-note">
          <strong>部分成功准入（数量未达标）：</strong>
          {choice?.validation_note ||
            `已验证 ${choice?.validation_accepted_episodes ?? '未记录'} / ${choice?.validation_target_episodes ?? '未记录'} 条成功轨迹。`}
        </p>
      )}
      <div className="capture-layout">
        <div className="capture-view">
          {session?.frame_jpeg ? (
            <img src={`data:image/jpeg;base64,${session.frame_jpeg}`} alt="原生任务相机实时画面" />
          ) : (
            <div className="empty-state">
              <Gamepad2 size={36} />
              <strong>{running ? '正在读取原生画面' : '开始会话后显示真实相机画面'}</strong>
              <p>按任务要求移动物体；保持启用可推进零速度控制，让物体停稳后保存。</p>
            </div>
          )}
          {initialState && pickCubeSession && (
            <details>
              <summary>查看第 0 步初态</summary>
              <InitialPositions state={initialState} />
            </details>
          )}
          {pickCubeSession && session && (
            <>
              {session.state && <InitialPositions state={session.state} moving />}
              <dl className="registry-metadata" aria-label="PickCube 原生反馈">
                <dt>场景种子</dt>
                <dd>{session.request?.seed ?? seed}</dd>
                {[
                  ['抓住物块', pickCubeResult?.is_grasped ?? session.state?.state__is_grasped],
                  ['物块到达目标', pickCubeResult?.is_obj_placed ?? session.state?.state__is_obj_placed],
                  ['机械臂静止', pickCubeResult?.is_robot_static ?? session.state?.state__is_robot_static],
                  [
                    '原生任务成功',
                    session.quality?.native_success ?? session.state?.state__success ?? session.native_success,
                  ],
                ].map(
                  ([name, value]) =>
                    typeof value === 'boolean' && (
                      <Fragment key={String(name)}>
                        <dt>{String(name)}</dt>
                        <dd>{value ? '是' : '否'}</dd>
                      </Fragment>
                    ),
                )}
                {session.quality?.goal_distance_m !== undefined && (
                  <>
                    <dt>物块到目标距离</dt>
                    <dd>{session.quality.goal_distance_m.toFixed(4)} m</dd>
                  </>
                )}
                {session.quality?.grasped_frames !== undefined && (
                  <>
                    <dt>抓住物块的帧数</dt>
                    <dd>{session.quality.grasped_frames}</dd>
                  </>
                )}
                {session.quality?.peak_grasped_lift_m !== undefined && (
                  <>
                    <dt>抓持期间最大抬升</dt>
                    <dd>{session.quality.peak_grasped_lift_m.toFixed(4)} m</dd>
                  </>
                )}
              </dl>
            </>
          )}
          <div className="capture-metrics">
            <span>
              控制步 <b>{session?.steps || 0} / 1200</b>
            </span>
            <span>
              已用时间 <b>{session?.elapsed_seconds?.toFixed(1) || '0'} s</b>
            </span>
          </div>
        </div>
        <div className="capture-controls">
          <h3>{device === 'gamepad' ? '手柄控制' : '键鼠控制'}</h3>
          {device === 'gamepad' ? (
            <>
              <p>按住按钮 0（通常为 A / ×）启用；左摇杆控制 X/Y，右摇杆纵轴控制高度。松开按钮立即停止接收动作。</p>
              <p className="capture-note">设备：{gamepad}。浏览器可能需要先按下手柄按钮；首次使用请确认轴映射。</p>
            </>
          ) : (
            <>
              <p>按住空格启用，W/S 沿 X，A/D 沿 Y，Q/E 升降。也可按住下方按钮移动；松开立即停止。</p>
              {pickCube && (
                <p>
                  按 G 选择闭合夹爪，F
                  选择张开，按住空格执行。也可按住夹爪按钮原地抓放。移动和保持时会沿用所选夹爪目标。
                </p>
              )}
              {directionButtons}
            </>
          )}
          {choice?.controls.gripper_supported && (
            <>
              <label className="field">
                控制手臂
                <select
                  aria-label="控制手臂"
                  value={arm}
                  disabled={!running || busy}
                  onChange={(e) => {
                    keys.current.clear()
                    pointer.current = null
                    rotation.current = 0
                    setArm(e.target.value)
                  }}
                >
                  {choice.controls.arms.map((side) => (
                    <option key={side} value={side}>
                      {side === 'single' ? 'Panda 单臂' : side === 'left' ? '左臂' : '右臂'}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                夹爪目标：{gripper < 0 ? '闭合' : gripper > 0 ? '张开' : '中间'}
                <input
                  aria-label="夹爪目标"
                  type="range"
                  min="-1"
                  max="1"
                  step="0.1"
                  value={gripper}
                  disabled={!running || busy}
                  onChange={(e) => selectGripper(Number(e.target.value))}
                />
              </label>
            </>
          )}
          {choice?.controls.angular_velocity_supported ? (
            <>
              <label className="field">
                世界旋转轴
                <select
                  value={angularAxis}
                  onChange={(e) => {
                    rotation.current = 0
                    setAngularAxis(Number(e.target.value))
                  }}
                >
                  {['X', 'Y', 'Z'].map((name, i) => (
                    <option key={name} value={i}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
              <div className="capture-directions">
                {[-1, 1].map((sign) => (
                  <button
                    key={sign}
                    className="button secondary"
                    disabled={!running || busy}
                    onPointerDown={(e) => {
                      e.currentTarget.setPointerCapture(e.pointerId)
                      rotation.current = sign
                    }}
                    onPointerUp={() => {
                      rotation.current = 0
                    }}
                    onPointerCancel={() => {
                      rotation.current = 0
                    }}
                    onLostPointerCapture={() => {
                      rotation.current = 0
                    }}
                  >
                    旋转 {sign > 0 ? '+' : '−'}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <p className="capture-note">当前控制模式仅支持末端平移，非零旋转输入会被拒绝。</p>
          )}
          {session?.target_m && (
            <p className="capture-note">目标位置（米）：{session.target_m.map((n) => n.toFixed(3)).join(' / ')}</p>
          )}
          {running && (
            <div className="capture-actions">
              <button
                className="button primary"
                disabled={busy || (!pickCube && !session.steps)}
                onClick={() => end('finish')}
              >
                <Save size={16} />
                结束并校验保存
              </button>
              <button className="button secondary" disabled={busy} onClick={() => end('cancel')}>
                <Square size={16} />
                取消并清理
              </button>
            </div>
          )}
          {running && pickCube && session.episode_complete && (
            <p className="capture-note" role="status">
              原生回合已结束，可校验保存或取消。
            </p>
          )}
          <details className="capture-protocol">
            <summary>控制说明</summary>
            {choice?.controls.gripper_supported && (
              <p>夹爪目标在按住启用或“保持”时执行。手柄肩键 4 闭合、5 张开。每包只控制当前手臂。</p>
            )}
            <p>
              每个有效输入只执行一个有界控制周期；RoboTwin 为 15 个物理子步。断联 {options?.lease_seconds || 8}{' '}
              秒、预算耗尽或离开本页会停止并清理未发布数据。坐标系为原生世界坐标，右手 Z 向上。Portable
              任务采用简化碰撞体。
            </p>
          </details>
        </div>
      </div>
      {session?.dataset_id && (
        <p className="capture-result" role="status">
          已发布数据集 {session.dataset_id}{' '}
          <a href={workspaceHref('data', 'datasets', { dataset_id: session.dataset_id })}>查看已保存的数据集</a>
        </p>
      )}
      {session?.reason && ['expired', 'failed'].includes(session.status) && <p role="alert">{session.reason}</p>}
      {session?.status === 'rejected' && (
        <p className="capture-note" role="status">
          {session.quality?.reason === 'empty_trajectory'
            ? rejectionReasons.empty_trajectory
            : session.quality?.rgb_valid === false
              ? '原生相机帧未通过 RGB 校验。'
              : pickCubeSession
                ? 'PickCube 要求物块进入目标范围且机械臂静止。'
                : '本次示范未达到原生成功条件。'}
        </p>
      )}
      {session?.recovery_directory && (
        <p className="capture-note">
          发布失败，但完整采集候选已保留在 {session.recovery_directory}。修复错误后需重新校验身份和来源再恢复发布。
        </p>
      )}
      <details className="capture-protocol">
        <summary>外部设备 / VR 输入协议</summary>
        <p>
          原生 benchmark 使用 local-capture-input.v2，显式提交手臂、世界速度、角速度和夹爪目标；Portable 保留
          v1。所有输入均带启用开关，使用会话凭证与连续序号。适配器须将设备参考系转换为当前任务的原生世界坐标、右手 Z
          向上的坐标系。VR 和真机硬件尚未连接验收；此入口不控制真实机器人。
        </p>
        <pre>{`POST /api/capture-sessions/{id}/input\nX-Capture-Token: <会话创建返回的 token>\n{"protocol":"local-capture-input.v2","sequence":1,\n "deadman":true,"arm":"single","frame":"world",\n "velocity_m_s":[0.06,0,0],"angular_velocity_rad_s":[0,0,0],"gripper":1}`}</pre>
        <p>
          每轴速度上限 0.1 m/s，合速度上限 0.15 m/s。无输入时每秒调用一次 heartbeat；完成时调用 finish，放弃时调用
          cancel。完整约定见工程 docs/guides/data-capture.md。
        </p>
      </details>
    </section>
  )
}
