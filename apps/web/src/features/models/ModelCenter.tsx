import { useEffect, useRef, useState } from 'react'
import { BrainCircuit, XCircle } from 'lucide-react'
import { api } from '../../shared/api'
import ExternalModelRegistry from './ExternalModelRegistry'
import ModelVersionCatalog from './ModelVersionCatalog'
import NativeModelBindings from './NativeModelBindings'
import NativeCheckpointPanel from './NativeCheckpointPanel'
import PretrainedInstallPanel from './PretrainedInstallPanel'
import {
  canValidateInstallation,
  currentReadyModels,
  isSupportedAlgorithm,
  isSingleArmModel,
  MODEL_ALGORITHMS,
  registryRequest,
} from './external-models'
import type { ModelAlgorithm } from './external-models'
import ProtocolPlansPanel from '../evaluation/ProtocolPlansPanel'
import NativeEvaluationsPanel from '../evaluation/NativeEvaluationsPanel'
import ProtocolComparisonPanel from '../evaluation/ProtocolComparisonPanel'
import { useWorkspaceRoute, navigateWorkspace } from '../../shared/workspace-navigation'
import '../evaluation/evaluation-workspace.css'
import type { Benchmark, Model, PretrainedModel } from '../../shared/api'
import { shown } from '../../shared/display'

type ModelTab = 'versions' | 'install' | 'external' | 'native'
const readModelTab = (params: URLSearchParams): ModelTab =>
  ['install', 'external', 'native'].includes(params.get('tab') || '') ? (params.get('tab') as ModelTab) : 'versions'
const message = (error: unknown) => (error instanceof Error ? error.message : '请求失败，请稍后重试')

export default function ModelCenter({
  showNotice,
  refreshToken,
  benchmarks,
}: {
  showNotice: (text: string, error?: boolean) => void
  refreshToken: number
  benchmarks: Benchmark[]
}) {
  const route = useWorkspaceRoute()
  const view = route.section === 'evaluation' ? route.view : ''
  const visited = useRef(new Set<string>())
  if (view) visited.current.add(view)
  const locations = useRef(new Map<string, URLSearchParams>())
  if (view) locations.current.set(view, new URLSearchParams(route.params))
  const navigation = (page: string) => locations.current.get(page) || new URLSearchParams()
  const routeRef = useRef(route)
  routeRef.current = route
  const updateLocation = (page: string, patch: Record<string, string | undefined>, replace = true) => {
    const params = new URLSearchParams(locations.current.get(page))
    for (const [key, value] of Object.entries(patch)) {
      if (value) params.set(key, value)
      else params.delete(key)
    }
    locations.current.set(page, params)
    if (routeRef.current.section === 'evaluation' && routeRef.current.view === page)
      navigateWorkspace('evaluation', page, Object.fromEntries(params), replace)
  }
  const modelPageActive = view === 'models'
  const [modelTab, setModelTab] = useState<ModelTab>(() => readModelTab(route.params))
  const externalVisited = useRef(new Set<ModelAlgorithm>())
  const [models, setModels] = useState<Model[]>([])
  const [algorithmId, setAlgorithmId] = useState<ModelAlgorithm>(
    isSupportedAlgorithm(route.params.get('algorithm') || undefined)
      ? (route.params.get('algorithm') as ModelAlgorithm)
      : 'pi05-libero',
  )
  const [pretrained, setPretrained] = useState<PretrainedModel[]>([])
  const [validationBusy, setValidationBusy] = useState('')
  const requestedTarget = navigation('models').get('benchmark')
  const nativeTarget =
    algorithmId === 'pi05-libero' &&
    (requestedTarget === 'robotwin' || requestedTarget === 'robocasa' || requestedTarget === 'robodojo')
      ? requestedTarget
      : null
  const modelCatalogActive = modelPageActive && modelTab !== 'native' && !(modelTab === 'install' && nativeTarget)
  const validationRequest = useRef<AbortController | null>(null)
  const validationContext = `${view}:${algorithmId}:${modelTab}:${nativeTarget}`
  const currentValidationContext = useRef(validationContext)
  currentValidationContext.current = validationContext
  useEffect(() => {
    setValidationBusy('')
    return () => {
      validationRequest.current?.abort()
      validationRequest.current = null
    }
  }, [validationContext])
  const [modelId, setModelId] = useState(route.params.get('model') || '')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refreshIndex, setRefreshIndex] = useState(0)
  const externalSelection = useRef<AbortController | null>(null)
  useEffect(() => () => externalSelection.current?.abort(), [])
  const refresh = () => setRefreshIndex((value) => value + 1)
  const currentNavigation = navigation(view)
  const locationKey = currentNavigation.toString()
  useEffect(() => {
    externalSelection.current?.abort()
    if (view !== 'models' && view !== 'libero') return
    const location = new URLSearchParams(locationKey)
    const algorithm = location.get('algorithm')
    setAlgorithmId(isSupportedAlgorithm(algorithm || undefined) ? (algorithm as ModelAlgorithm) : 'pi05-libero')
    setModelId(location.get('model') || '')
    if (view === 'models') setModelTab(readModelTab(location))
  }, [view, locationKey])

  useEffect(() => {
    if (!modelCatalogActive) return
    let disposed = false,
      timer = 0
    const controller = new AbortController()
    const poll = async () => {
      const responses = await Promise.allSettled([
        api<{ items: Model[] }>('/models', { signal: controller.signal }),
        api<{ items: PretrainedModel[] }>('/models/pretrained', { signal: controller.signal }),
      ])
      if (disposed) return
      const errors: string[] = []
      if (responses[0].status === 'fulfilled') {
        setModels(currentReadyModels(responses[0].value.items))
      } else errors.push(`模型目录：${message(responses[0].reason)}`)
      if (responses[1].status === 'fulfilled')
        setPretrained(responses[1].value.items.filter((item) => isSupportedAlgorithm(item.key)))
      else errors.push(`公开模型：${message(responses[1].reason)}`)
      setError(errors.join('；'))
      setLoading(false)
      const validating = responses.some(
        (response) =>
          response.status === 'fulfilled' && response.value.items.some((model) => model.status === 'VALIDATING'),
      )
      if (validating) timer = window.setTimeout(() => void poll(), 2500)
    }
    void poll()
    return () => {
      disposed = true
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [modelCatalogActive, refreshIndex, refreshToken])

  const algorithmModels = models.filter((item) => item.algorithm === algorithmId)
  if (view === 'models' && modelTab === 'external') externalVisited.current.add(algorithmId)
  const chooseLocation = (patch: Record<string, string | undefined>) => {
    const page = view || 'models'
    const params = new URLSearchParams(navigation(page))
    for (const [key, value] of Object.entries(patch)) {
      if (value) params.set(key, value)
      else params.delete(key)
    }
    navigateWorkspace('evaluation', page, Object.fromEntries(params))
  }
  const selectTab = (tab: ModelTab) => {
    setModelTab(tab)
    chooseLocation({
      algorithm: algorithmId,
      tab,
      benchmark: tab === 'install' ? nativeTarget || undefined : undefined,
    })
  }
  const selectAlgorithm = (id: ModelAlgorithm) => {
    externalSelection.current?.abort()
    setAlgorithmId(id)
    setModelId('')
    chooseLocation({ algorithm: id, model: undefined, benchmark: undefined })
  }
  const selectModel = (id: string) => {
    externalSelection.current?.abort()
    setModelId(id)
    setModelTab('versions')
    chooseLocation({
      algorithm: algorithmId,
      model: id,
      tab: view === 'models' ? 'versions' : undefined,
      benchmark: undefined,
    })
  }
  const selectExternalModel = async (id: string) => {
    externalSelection.current?.abort()
    const controller = new AbortController()
    externalSelection.current = controller
    try {
      const selected = await registryRequest<Model>(`/model-registry/versions/${encodeURIComponent(id)}`, {
        signal: controller.signal,
      })
      if (controller.signal.aborted) return
      if (!isSupportedAlgorithm(selected.algorithm) || selected.algorithm !== algorithmId) {
        showNotice('此版本不属于当前所选算法', true)
        return
      }
      if (selected.status !== 'READY') {
        refresh()
        showNotice('此版本的当前部署尚未获得 I/O 准入，请刷新并检查', true)
        return
      }
      setModels((previous) => [selected, ...previous.filter((item) => item.id !== id)])
      selectModel(id)
    } catch (error) {
      if (!controller.signal.aborted) showNotice(message(error), true)
    }
  }
  const modelAction = async (key: string, path: string, cancelled = false) => {
    if (validationRequest.current || error || view !== 'models' || modelTab !== 'install') return
    const controller = new AbortController(),
      context = validationContext
    validationRequest.current = controller
    setValidationBusy(key)
    try {
      const registered = await registryRequest<Model>(path, {
        method: 'POST',
        signal: controller.signal,
        persistSubmission: true,
      })
      if (controller.signal.aborted || currentValidationContext.current !== context) return
      if (registered.algorithm !== algorithmId || !isSingleArmModel(registered))
        throw new Error('返回的验证记录不属于当前公开检查点，请刷新核对。')
      setPretrained((previous) =>
        previous.map((item) =>
          item.key !== algorithmId
            ? item
            : {
                ...item,
                status: registered.status === 'UNVERIFIED' ? 'REJECTED' : registered.status,
                model_id: registered.id,
                validation_stage: registered.validation_stage,
                validation_created_at: registered.created_at,
                error: registered.error,
              },
        ),
      )
      refresh()
      showNotice(
        cancelled
          ? '已请求停止当前验证，历史固定版本保持不变'
          : '前向验证已在后台提交，可以离开此页。通过后即可使用该版本评测。',
      )
    } catch (error) {
      if (!controller.signal.aborted && currentValidationContext.current === context) showNotice(message(error), true)
    } finally {
      if (validationRequest.current === controller) {
        validationRequest.current = null
        setValidationBusy('')
      }
    }
  }
  const validatePretrained = async (item: PretrainedModel) => {
    if (item.key !== algorithmId || !canValidateInstallation(item)) return
    await modelAction(item.key, `/models/pretrained/${encodeURIComponent(item.key)}/validate`)
  }
  const cancelValidation = async (id: string) => {
    if (!pretrained.some((item) => item.key === algorithmId && item.model_id === id && item.status === 'VALIDATING'))
      return
    await modelAction(id, `/models/${encodeURIComponent(id)}/cancel-validation`, true)
  }

  return (
    <div className="model-center evaluation-workspace">
      <div hidden={view !== 'models'}>
        {error && modelTab !== 'native' && (
          <div className="alert error" role="alert">
            <XCircle size={16} />
            <div>
              <strong>部分模型数据暂时不可用</strong>
              <p>{error}</p>
            </div>
            <button className="text-button" onClick={refresh}>
              重新读取
            </button>
          </div>
        )}
        {modelTab !== 'native' && (
          <nav className="model-algorithm-picker" aria-label="评测模型">
            {MODEL_ALGORITHMS.map((item) => (
              <button key={item.id} aria-pressed={item.id === algorithmId} onClick={() => selectAlgorithm(item.id)}>
                <BrainCircuit size={16} />
                <strong>{shown(item.name)}</strong>
                <span>
                  {loading ? '读取中…' : `${models.filter((value) => value.algorithm === item.id).length} 个固定版本`}
                </span>
              </button>
            ))}
          </nav>
        )}
        <nav className="evaluation-local-tabs model-workspace-tabs" aria-label="模型管理区域">
          {(
            [
              ['versions', '选择版本'],
              ['install', '安装与验证'],
              ['external', '外部模型接入'],
              ['native', '基准固定模型'],
            ] as const
          ).map(([id, label]) => (
            <button type="button" key={id} aria-pressed={modelTab === id} onClick={() => selectTab(id)}>
              {label}
            </button>
          ))}
        </nav>
        {modelTab === 'native' && (
          <NativeModelBindings
            active={modelPageActive}
            benchmarkId={navigation('models').get('benchmark') || ''}
            refreshToken={refreshToken + refreshIndex}
            onBenchmark={(benchmark) => chooseLocation({ tab: 'native', benchmark, model: undefined })}
          />
        )}
        {algorithmId === 'pi05-libero' && (modelTab === 'install' || modelTab === 'versions') && (
          <nav className="evaluation-local-tabs" aria-label="π0.5 检查点">
            {(
              [
                ['libero', 'LIBERO'],
                ['robotwin', 'RoboTwin'],
                ['robocasa', 'RoboCasa'],
                ['robodojo', 'RoboDojo'],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                aria-pressed={modelTab === 'install' && id === (nativeTarget || 'libero')}
                onClick={() =>
                  chooseLocation({ algorithm: algorithmId, tab: 'install', benchmark: id, model: undefined })
                }
              >
                {label}
              </button>
            ))}
          </nav>
        )}
        <div hidden={modelTab !== 'versions'}>
          <ModelVersionCatalog
            models={algorithmModels}
            selectedId={modelId}
            loading={loading}
            benchmarks={benchmarks}
            benchmarkId={navigation('models').get('benchmark') || ''}
            onBenchmark={(benchmark) =>
              chooseLocation({ algorithm: algorithmId, model: modelId || algorithmModels[0]?.id, benchmark })
            }
            onSelect={selectModel}
            onInstall={() => selectTab('install')}
          />
        </div>
        <div hidden={modelTab !== 'install'}>
          {nativeTarget ? (
            modelPageActive &&
            modelTab === 'install' && (
              <NativeCheckpointPanel key={nativeTarget} benchmark={nativeTarget} refreshToken={refreshToken} />
            )
          ) : (
            <PretrainedInstallPanel
              algorithm={algorithmId}
              item={pretrained.find((item) => item.key === algorithmId)}
              models={algorithmModels}
              loading={loading}
              unavailable={!!error}
              busy={validationBusy}
              onValidate={validatePretrained}
              onCancel={cancelValidation}
              onSelect={selectModel}
              onRefresh={refresh}
            />
          )}
        </div>
        {MODEL_ALGORITHMS.filter((item) => externalVisited.current.has(item.id)).map((item) => (
          <div key={item.id} hidden={modelTab !== 'external' || item.id !== algorithmId}>
            <ExternalModelRegistry
              active={view === 'models' && modelTab === 'external' && item.id === algorithmId}
              algorithm={item}
              refreshToken={refreshToken}
              onChanged={refresh}
              onSelect={(id) => void selectExternalModel(id)}
            />
          </div>
        ))}
      </div>
      {visited.current.has('libero') && (
        <div hidden={view !== 'libero'}>
          <NativeEvaluationsPanel
            benchmark="libero"
            refreshToken={refreshToken}
            active={view === 'libero'}
            navigation={navigation('libero')}
            onNavigate={(patch) => updateLocation('libero', patch)}
          />
        </div>
      )}
      {visited.current.has('protocols') && (
        <div hidden={view !== 'protocols'}>
          <ProtocolPlansPanel
            active={view === 'protocols'}
            navigation={navigation('protocols')}
            refreshToken={refreshToken}
            onNavigate={(patch) => updateLocation('protocols', patch)}
          />
        </div>
      )}
      {visited.current.has('robotwin') && (
        <div hidden={view !== 'robotwin'}>
          <NativeEvaluationsPanel
            benchmark="robotwin"
            refreshToken={refreshToken}
            active={view === 'robotwin'}
            navigation={navigation('robotwin')}
            onNavigate={(patch) => updateLocation('robotwin', patch)}
          />
        </div>
      )}
      {visited.current.has('robocasa') && (
        <div hidden={view !== 'robocasa'}>
          <NativeEvaluationsPanel
            benchmark="robocasa"
            refreshToken={refreshToken}
            active={view === 'robocasa'}
            navigation={navigation('robocasa')}
            onNavigate={(patch) => updateLocation('robocasa', patch)}
          />
        </div>
      )}
      {visited.current.has('robodojo') && (
        <div hidden={view !== 'robodojo'}>
          <NativeEvaluationsPanel
            benchmark="robodojo"
            refreshToken={refreshToken}
            active={view === 'robodojo'}
            navigation={navigation('robodojo')}
            onNavigate={(patch) => updateLocation('robodojo', patch)}
          />
        </div>
      )}
      {visited.current.has('maniskill') && (
        <div hidden={view !== 'maniskill'}>
          <NativeEvaluationsPanel
            benchmark="maniskill"
            refreshToken={refreshToken}
            active={view === 'maniskill'}
            navigation={navigation('maniskill')}
            onNavigate={(patch) => updateLocation('maniskill', patch)}
          />
        </div>
      )}
      {visited.current.has('simpler') && (
        <div hidden={view !== 'simpler'}>
          <NativeEvaluationsPanel
            benchmark="simpler"
            refreshToken={refreshToken}
            active={view === 'simpler'}
            navigation={navigation('simpler')}
            onNavigate={(patch) => updateLocation('simpler', patch)}
          />
        </div>
      )}
      {visited.current.has('comparisons') && (
        <div hidden={view !== 'comparisons'}>
          <ProtocolComparisonPanel
            refreshToken={refreshToken}
            active={view === 'comparisons'}
            planId={navigation('comparisons').get('plan') || ''}
            navigation={navigation('comparisons')}
            onNavigate={(patch, replace = false) => updateLocation('comparisons', patch, replace)}
          />
        </div>
      )}
    </div>
  )
}
