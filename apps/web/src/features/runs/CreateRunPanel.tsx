import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { Layers3, LoaderCircle, Play, Plus } from 'lucide-react'
import { api } from '../../shared/api'
import type {
  Batch,
  Benchmark,
  BenchmarkTask,
  CaptureMode,
  CreateBatch,
  CreateRun,
  NativeOptions,
  Run,
} from '../../shared/api'
import { shown } from '../../shared/display'

export function CreateRunPanel({
  benchmarks,
  selected,
  setSelected,
  onCreated,
  onBatchCreated,
  showNotice,
  disabled,
  requestedTask = '',
}: {
  benchmarks: Benchmark[]
  selected: string
  setSelected: (id: string) => void
  onCreated: (run: Run) => Promise<void>
  onBatchCreated: (batch: Batch) => Promise<void>
  showNotice: (message: string, error?: boolean) => void
  disabled: boolean
  requestedTask?: string
}) {
  const benchmark = benchmarks.find((item) => item.id === selected)
  const unchecked = !!benchmark?.runtime_inspection && !benchmark.runtime_inspection.checked_at
  const [suite, setSuite] = useState('')
  const [taskSearch, setTaskSearch] = useState('')
  const [task, setTask] = useState('')
  const [backend, setBackend] = useState('')
  const [policy, setPolicy] = useState('')
  const [episodes, setEpisodes] = useState(1)
  const [steps, setSteps] = useState(200)
  const [batchStepOverride, setBatchStepOverride] = useState(false)
  const [seed, setSeed] = useState(42)
  const [initStateIndex, setInitStateIndex] = useState(0)
  const [captureMode, setCaptureMode] = useState<CaptureMode>('none')
  const [robot, setRobot] = useState('')
  const [controlMode, setControlMode] = useState('')
  const [observationMode, setObservationMode] = useState('')
  const [simulationBackend, setSimulationBackend] = useState<'' | 'physx_cpu' | 'physx_cuda'>('')
  const [robotwinConfig, setRobotwinConfig] = useState<'clean' | 'randomized'>('clean')
  const [datasetSplit, setDatasetSplit] = useState<'target' | 'pretrain'>('target')
  const [simplerPreset, setSimplerPreset] = useState('')
  const [submitting, setSubmitting] = useState<'single' | 'batch' | null>(null)
  const submissionRef = useRef<{ body: string; key: string } | null>(null)
  const batchSubmissionRef = useRef<{ body: string; key: string } | null>(null)
  const suites = [...new Set(benchmark?.tasks.map((item) => item.suite).filter((item): item is string => !!item))]
  const suiteTasks = benchmark?.tasks.filter((item) => !suite || item.suite === suite) || []
  const filteredTasks = suiteTasks.filter((item) =>
    `${item.id} ${item.name}`.toLowerCase().includes(taskSearch.toLowerCase()),
  )
  const selectedTask = filteredTasks.find((item) => item.id === task) || filteredTasks[0]
  const defaultRobot = selectedTask?.default_robot
  const defaultRobotLabel = Array.isArray(defaultRobot)
    ? defaultRobot.length === 2 && defaultRobot.every((value) => value === 'panda_wristcam')
      ? '双 Panda（腕部相机）'
      : defaultRobot.join(' + ')
    : defaultRobot
  const taskAvailability = (item: BenchmarkTask) =>
    selected === 'robotwin' ? item.task_config_availability?.[robotwinConfig] || item : item
  const selectedTaskAvailability = selectedTask ? taskAvailability(selectedTask) : undefined
  const blockedSuiteTasks = suiteTasks.filter((item) => taskAvailability(item).available === false)
  const selectedPreset = selectedTask?.protocol_presets?.find((item) => item.id === simplerPreset)
  const selectedBackend = benchmark?.backends.find((item) => item.id === backend)
  const capabilities = selectedBackend?.capabilities
  const gpuPhysicsUnavailable = selected === 'maniskill' && capabilities?.gpu_physics_available === false
  const rendererUnavailable = selected === 'maniskill' && capabilities?.render_device_available === false
  const observationModes = [
    ...new Set(
      selectedTask?.supported_observation_modes?.flatMap((mode) =>
        mode === 'any_textures' ? ['rgb', 'rgbd', 'rgb+segmentation'] : [mode],
      ) || [],
    ),
  ]
  const visualObservation = (mode: string) => !['state', 'state_dict', 'none'].includes(mode)
  const hardwareIssue =
    selected === 'maniskill' && simulationBackend !== 'physx_cpu' && gpuPhysicsUnavailable
      ? 'CUDA 物理依赖尚未就绪，请选择 PhysX CPU 或安装 CUDA 物理依赖。'
      : rendererUnavailable && captureMode !== 'none'
        ? 'SAPIEN 渲染设备不可用，请关闭画面采集或配置 GPU。'
        : ''
  const selectedObservation = observationMode || selectedTask?.default_observation_mode || 'state'
  const observationIssue =
    selected === 'maniskill' &&
    visualObservation(selectedObservation) &&
    (capabilities?.cuda_available === false || rendererUnavailable)
      ? '此视觉观测需要 CUDA PyTorch 与可用的 SAPIEN GPU 渲染设备。'
      : ''
  // Overview polling replaces the benchmark object; only a different benchmark resets choices.
  const resetChoices = useEffectEvent(() => {
    setSuite('')
    setTaskSearch('')
    setTask('')
    setBackend((benchmark?.backends.find((item) => item.available) || benchmark?.backends[0])?.id || '')
    setPolicy(benchmark?.policies[0]?.id || '')
  })
  useEffect(() => resetChoices(), [selected, benchmark?.id])
  const requestedTaskAvailable = !!benchmark?.tasks.some((item) => item.id === requestedTask)
  useEffect(() => {
    if (requestedTask && requestedTaskAvailable) {
      setSuite('')
      setTaskSearch('')
      setTask(requestedTask)
    }
  }, [requestedTask, selected, requestedTaskAvailable])
  useEffect(() => {
    setRobot('')
    setControlMode('')
    setObservationMode('')
    setSimplerPreset('')
  }, [selectedTask?.id, selectedTask?.max_episode_steps])
  useEffect(() => {
    setSteps(selectedPreset?.max_episode_steps || selectedTask?.max_episode_steps || 200)
  }, [selectedTask?.id, selectedTask?.max_episode_steps, selectedPreset?.id, selectedPreset?.max_episode_steps])
  const validCommon =
    Number.isInteger(episodes) &&
    episodes >= 1 &&
    episodes <= 50 &&
    Number.isInteger(seed) &&
    seed >= 0 &&
    seed + episodes - 1 <= 2147483647 &&
    (selected !== 'libero' || (Number.isInteger(initStateIndex) && initStateIndex >= 0 && initStateIndex < 50))
  const ready =
    !!selectedBackend?.available &&
    !!selectedTask &&
    selectedTaskAvailability?.available !== false &&
    !!policy &&
    !disabled &&
    !hardwareIssue &&
    !observationIssue &&
    validCommon &&
    Number.isInteger(steps) &&
    steps >= 1 &&
    steps <= 20000
  const batchReady =
    !!selectedBackend?.available &&
    suiteTasks.length > 0 &&
    !blockedSuiteTasks.length &&
    !!policy &&
    !disabled &&
    !hardwareIssue &&
    validCommon &&
    (!batchStepOverride || (Number.isInteger(steps) && steps >= 1 && steps <= 20000))
  const nativeOptions = (batch: boolean): NativeOptions => ({
    ...(selected === 'libero' ? { init_state_index: initStateIndex } : {}),
    ...(selected === 'robotwin' ? { robotwin_task_config: robotwinConfig } : {}),
    ...(selected === 'robocasa' ? { dataset_split: datasetSplit } : {}),
    ...(selected === 'simpler' && !batch && selectedPreset ? { simpler_preset: selectedPreset.id } : {}),
    ...(selected === 'maniskill'
      ? {
          ...(simulationBackend ? { simulation_backend: simulationBackend } : {}),
          ...(!batch && robot ? { robot_id: robot } : {}),
          ...(!batch && controlMode.trim() ? { control_mode: controlMode.trim() } : {}),
          ...(!batch && observationMode ? { observation_mode: observationMode } : {}),
        }
      : {}),
  })
  const submit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const batch = (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'batch'
    if (submitting || (batch ? !batchReady : !ready)) return
    setSubmitting(batch ? 'batch' : 'single')
    try {
      if (batch) {
        const body: CreateBatch = {
          benchmark_id: selected,
          ...(suite ? { suite } : {}),
          ...(batchStepOverride ? { max_steps: steps } : {}),
          episodes,
          seed,
          policy_id: policy,
          capture_mode: captureMode,
          ...nativeOptions(true),
        }
        const serialized = JSON.stringify(body)
        if (batchSubmissionRef.current?.body !== serialized)
          batchSubmissionRef.current = { body: serialized, key: crypto.randomUUID() }
        const result = await api<Batch>('/batches', {
          method: 'POST',
          body: serialized,
          headers: { 'Idempotency-Key': batchSubmissionRef.current.key },
        })
        batchSubmissionRef.current = null
        await onBatchCreated(result)
      } else {
        if (!selectedTask) return
        const body: CreateRun = {
          benchmark_id: selected,
          task_id: selectedTask.id,
          backend_id: backend,
          policy_id: policy,
          episodes,
          max_steps: steps,
          seed,
          capture_mode: captureMode,
          ...nativeOptions(false),
        }
        const serialized = JSON.stringify(body)
        if (submissionRef.current?.body !== serialized)
          submissionRef.current = { body: serialized, key: crypto.randomUUID() }
        const run = await api<Run>('/runs', {
          method: 'POST',
          body: serialized,
          headers: { 'Idempotency-Key': submissionRef.current.key },
        })
        submissionRef.current = null
        await onCreated(run)
      }
    } catch (error) {
      showNotice(error instanceof Error ? error.message : '创建运行失败', true)
    } finally {
      setSubmitting(null)
    }
  }
  return (
    <aside className="create-panel section-panel" id="create-run">
      <div className="create-heading">
        <span className="create-icon">
          <Plus size={16} />
        </span>
        <h2>创建环境运行</h2>
      </div>
      <form onSubmit={(event) => void submit(event)}>
        <div className="form-section-label">
          <span>01</span> 环境与任务
        </div>
        <label className="field">
          Benchmark
          <select
            value={selected}
            onChange={(event) => setSelected(event.target.value)}
            required
            disabled={!benchmarks.length}
          >
            {!benchmarks.length && <option value="">暂无目录</option>}
            {benchmarks.map((item) => (
              <option key={item.id} value={item.id}>
                {shown(item.name)}
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          套件 / 任务分类
          <select
            value={suite}
            onChange={(event) => {
              setSuite(event.target.value)
              setTask('')
              setTaskSearch('')
            }}
          >
            <option value="">全部任务（{benchmark?.tasks.length || 0}）</option>
            {suites.map((name) => (
              <option key={name} value={name}>
                {name}（{benchmark?.tasks.filter((item) => item.suite === name).length}）
              </option>
            ))}
          </select>
        </label>
        <label className="field">
          搜索任务
          <input
            type="search"
            placeholder="任务名称或 ID"
            value={taskSearch}
            onChange={(event) => setTaskSearch(event.target.value)}
          />
        </label>
        <label className="field">
          任务（{filteredTasks.length}）
          <select value={selectedTask?.id || ''} onChange={(event) => setTask(event.target.value)} required>
            {!filteredTasks.length && <option value="">没有匹配任务</option>}
            {filteredTasks.map((item) => (
              <option key={item.id} value={item.id}>
                {shown(item.name)}
                {unchecked ? '（尚未检查）' : taskAvailability(item).available === false ? '（待配置）' : ''}
              </option>
            ))}
          </select>
        </label>
        {selectedTask && !unchecked && (
          <div className={`backend-hint ${selectedTaskAvailability?.available === false ? 'warning' : ''}`}>
            <span className="status-dot" />
            {selectedTaskAvailability?.available === false
              ? selectedTaskAvailability.reason || '任务资产尚未准备完成'
              : `任务已就绪，默认时长 ${selectedPreset?.max_episode_steps || selectedTask.max_episode_steps || 200} 步`}
          </div>
        )}
        <label className="field">
          物理后端
          <select value={backend} onChange={(event) => setBackend(event.target.value)} required>
            {!benchmark?.backends.length && <option value="">暂无后端</option>}
            {benchmark?.backends.map((item) => (
              <option key={item.id} value={item.id}>
                {shown(item.name)}
                {unchecked ? '（尚未检查）' : item.available ? '' : '（待配置）'}
              </option>
            ))}
          </select>
        </label>
        {selectedBackend && !selectedBackend.available && !unchecked && (
          <div className="backend-hint warning">
            <span className="status-dot" />
            {selectedBackend.reason || '运行时尚未就绪'}
          </div>
        )}
        {selected === 'robotwin' && (
          <label className="field">
            RoboTwin 场景配置
            <select
              value={robotwinConfig}
              onChange={(event) => setRobotwinConfig(event.target.value as typeof robotwinConfig)}
            >
              <option value="clean">Clean</option>
              <option value="randomized">Randomized</option>
            </select>
          </label>
        )}
        {selected === 'robocasa' && (
          <label className="field">
            RoboCasa 数据划分
            <select
              value={datasetSplit}
              onChange={(event) => setDatasetSplit(event.target.value as typeof datasetSplit)}
            >
              <option value="target">Target</option>
              <option value="pretrain">Pretrain</option>
            </select>
          </label>
        )}
        {selected === 'simpler' && (
          <label className="field">
            官方协议预设
            <select value={selectedPreset?.id || ''} onChange={(event) => setSimplerPreset(event.target.value)}>
              <option value="">原生便捷预设</option>
              {selectedTask?.protocol_presets?.map((item) => (
                <option key={item.id} value={item.id}>
                  {shown(item.name)}（{item.max_episode_steps} 步）
                </option>
              ))}
            </select>
          </label>
        )}
        {selected === 'maniskill' && (
          <details className="native-options">
            <summary>原生机器人与控制选项</summary>
            <label className="field">
              机器人
              <select value={robot} onChange={(event) => setRobot(event.target.value)}>
                <option value="">任务原生默认{defaultRobotLabel ? ` / ${defaultRobotLabel}` : ''}</option>
                {selectedTask?.supported_robots
                  ?.filter((value): value is string => typeof value === 'string')
                  .map((value) => (
                    <option key={value} value={value}>
                      {value}
                    </option>
                  ))}
              </select>
            </label>
            <label className="field">
              控制模式
              <input
                value={controlMode}
                placeholder="留空使用机器人原生默认"
                onChange={(event) => setControlMode(event.target.value)}
                list="native-control-modes"
              />
              <datalist id="native-control-modes">
                {selectedTask?.supported_control_modes?.map((value) => (
                  <option key={value} value={value} />
                ))}
              </datalist>
            </label>
            <label className="field">
              观测模式
              <select value={observationMode} onChange={(event) => setObservationMode(event.target.value)}>
                <option value="">任务原生默认</option>
                {observationModes.map((value) => (
                  <option
                    key={value}
                    value={value}
                    disabled={
                      visualObservation(value) && (capabilities?.cuda_available === false || rendererUnavailable)
                    }
                  >
                    {value}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              物理设备
              <select
                value={simulationBackend}
                onChange={(event) => setSimulationBackend(event.target.value as typeof simulationBackend)}
              >
                <option value="">默认：PhysX CUDA</option>
                <option value="physx_cpu">PhysX CPU</option>
                <option value="physx_cuda" disabled={gpuPhysicsUnavailable}>
                  PhysX CUDA{unchecked ? '（尚未检查）' : gpuPhysicsUnavailable ? '（未就绪）' : ''}
                </option>
              </select>
            </label>
          </details>
        )}
        <div className="form-divider" />
        <div className="form-section-label">
          <span>02</span> 运行参数
        </div>
        <label className="field">
          环境检查策略
          <select value={policy} onChange={(event) => setPolicy(event.target.value)} required>
            {!benchmark?.policies.length && <option value="">暂无策略</option>}
            {benchmark?.policies.map((item) => (
              <option key={item.id} value={item.id}>
                {shown(item.name)}
              </option>
            ))}
          </select>
        </label>
        <div className="form-row">
          <label className="field">
            每任务回合数
            <input
              type="number"
              min={1}
              max={50}
              step={1}
              value={episodes}
              onChange={(event) => setEpisodes(Number(event.target.value))}
              required
            />
          </label>
          <label className="field">
            单任务步数上限
            <input
              type="number"
              min={1}
              max={20000}
              step={1}
              value={steps}
              onChange={(event) => setSteps(Number(event.target.value))}
              required
            />
          </label>
        </div>
        <label className="field">
          随机种子
          <input
            type="number"
            min={0}
            max={2147483647 - episodes + 1}
            step={1}
            value={seed}
            onChange={(event) => setSeed(Number(event.target.value))}
            required
          />
        </label>
        {selected === 'libero' && (
          <label className="field">
            官方初态索引
            <input
              type="number"
              min={0}
              max={49}
              step={1}
              value={initStateIndex}
              onChange={(event) => setInitStateIndex(Number(event.target.value))}
              required
            />
            <small>每个环境检查回合使用同一官方初态。</small>
          </label>
        )}
        <label className="field capture-field">
          画面采集
          <select value={captureMode} onChange={(event) => setCaptureMode(event.target.value as CaptureMode)}>
            <option value="none">不采集画面</option>
            <option value="video" disabled={rendererUnavailable}>
              视频录制＋实时预览
            </option>
            <option value="preview" disabled={rendererUnavailable}>
              仅实时预览
            </option>
          </select>
        </label>
        {(hardwareIssue || observationIssue) && !unchecked && (
          <div className="backend-hint warning">
            <span className="status-dot" />
            {hardwareIssue || observationIssue}
          </div>
        )}
        <button className="button primary launch-button" type="submit" value="single" disabled={!ready || !!submitting}>
          {submitting === 'single' ? <LoaderCircle size={16} className="spin" /> : <Play size={16} />}启动单任务环境检查
        </button>
        <div className="batch-launch">
          <label className="batch-horizon-override">
            <input
              type="checkbox"
              checked={batchStepOverride}
              onChange={(event) => setBatchStepOverride(event.target.checked)}
            />
            整套统一使用上方步数上限
          </label>
          <button
            className="button secondary"
            type="submit"
            value="batch"
            formNoValidate
            disabled={!batchReady || !!submitting}
          >
            {submitting === 'batch' ? <LoaderCircle size={16} className="spin" /> : <Layers3 size={16} />}运行
            {suite ? '所选套件' : '全部任务'} / {suiteTasks.length} 个{selected === 'simpler' ? '入口' : '任务'}
          </button>
          <p>
            {batchStepOverride ? `整套每回合最多 ${steps} 步` : '整套使用各任务原生步数上限'}
            ，其余参数取各任务默认值，搜索不影响整套范围。
            {selected === 'simpler' && 'SimplerEnv 整套使用原生默认预设，别名与场景入口可能覆盖同一任务。'}
          </p>
          {!batchReady && blockedSuiteTasks.length > 0 && (
            <p className="batch-blocked">
              {unchecked
                ? '所选范围尚未检查运行环境'
                : `所选范围有 ${blockedSuiteTasks.length} 个任务未就绪，需全部就绪后提交。`}
            </p>
          )}
        </div>
      </form>
    </aside>
  )
}
