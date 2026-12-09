import { useEffect, useRef, useState } from 'react'
import type { PretrainedModel } from '../../shared/api'
import { api } from '../../shared/api'

export const MODEL_ALGORITHMS = [
  { id: 'pi05-libero', name: 'π0.5' },
  { id: 'groot17-libero10', name: 'GR00T N1.7' },
  { id: 'oft-libero10', name: 'OpenVLA-OFT' },
] as const
export type ModelAlgorithm = (typeof MODEL_ALGORITHMS)[number]['id']
export const isSupportedAlgorithm = (value: string | undefined): value is ModelAlgorithm =>
  MODEL_ALGORITHMS.some((item) => item.id === value)
export const canValidateInstallation = (item: PretrainedModel) =>
  ['INSTALLED', 'STAGED'].includes(item.installation_status ?? '') &&
  ['INSTALLED', 'STAGED', 'REJECTED', 'BLOCKED', 'READY'].includes(item.status)

export const ROBOTWIN_EXECUTION_PROFILE = 'robotwin-aloha-agilex-joint.v1'
export const ROBOCASA_EXECUTION_PROFILE = 'robocasa-pandaomron-pi05.v1'
export type ModelExecutionProfile = { algorithm?: string; execution_profile?: string; io_profile_id?: string }
export const isRobotwinModel = (model: ModelExecutionProfile) =>
  model.execution_profile === ROBOTWIN_EXECUTION_PROFILE || model.io_profile_id === ROBOTWIN_EXECUTION_PROFILE
export const isRobocasaModel = (model: ModelExecutionProfile) =>
  model.execution_profile === ROBOCASA_EXECUTION_PROFILE || model.io_profile_id === ROBOCASA_EXECUTION_PROFILE
export const isSingleArmModel = (model: ModelExecutionProfile) =>
  isSupportedAlgorithm(model.algorithm) && !isRobotwinModel(model) && !isRobocasaModel(model)

export type RegistryPage<T> = { items: T[]; total: number; page: number; page_size: number; pages: number }
export type ModelFamily = {
  id: string
  name: string
  description: string
  revision: number
  archived: boolean
  version_count: number
}
export type ModelDescriptor = {
  schema_version: 'external-policy-model.v1'
  algorithm: string
  release_id: string
  weights_sha256: string
  input_profile: string
  output_profile: string
  prediction_horizon: number
  execution_horizon: number
  targets: string[]
  weights_attestation: 'provider_declared'
  provenance?: { source?: string; license?: string }
}
export type ModelDeployment = {
  id: string
  version_id: string
  revision: number
  endpoint_url: string
  auth_env_var: string | null
  content_sha256: string
  created_at: string
}
export type ModelVersion = {
  id: string
  name: string
  family_id: string
  family_name: string
  version: number
  archived: boolean
  descriptor: ModelDescriptor
  content_sha256: string
  deployment_revision: number
  deployment?: ModelDeployment | null
  status: 'READY' | 'UNVERIFIED'
  supported_targets: string[]
  unsupported_targets: string[]
}
export type ModelCheck = {
  id: string
  version_id: string
  deployment_id: string
  status: 'QUEUED' | 'RUNNING' | 'PASSED' | 'FAILED' | 'CANCELLED' | 'INTERRUPTED'
  created_at: string
  started_at?: string | null
  finished_at?: string | null
  error?: string | null
  report?: Record<string, unknown> | null
  validation?: Record<string, unknown> | null
  cleanup_pending?: boolean
}
export type ModelDiscovery = { descriptor: ModelDescriptor; content_sha256: string; readiness: 'DECLARED' }
export type ModelOptionIdentity = ModelExecutionProfile & {
  id: string
  name?: string
  model_kind?: string
  family_name?: string
  version?: number
  readiness_scope?: string
  status?: string
}
/** Catalog APIs return native registrations newest first. Revalidation creates
 * another registration, not another selectable version of the same profile. */
export function currentReadyModels<T extends ModelOptionIdentity>(models: readonly T[]): T[] {
  const profiles = new Set<string>()
  return models.filter((model) => {
    if (model.status !== 'READY' || !isSupportedAlgorithm(model.algorithm)) return false
    // External releases have independent, immutable version identities.
    if (model.model_kind === 'external_policy_v2') return true
    const identity = `${model.algorithm}:${model.execution_profile || model.io_profile_id || 'single-arm'}`
    if (model.model_kind !== 'vision_language_action' || profiles.has(identity)) return false
    profiles.add(identity)
    return true
  })
}
export const checkActive = (value: ModelCheck) => ['QUEUED', 'RUNNING'].includes(value.status)
export const requestError = (error: unknown) => (error instanceof Error ? error.message : '请求失败，请重试')

/** Bound requests in time and preserve explicit aborts when a version is left. */
export async function registryRequest<T>(path: string, init: NonNullable<Parameters<typeof api>[1]> = {}): Promise<T> {
  const controller = new AbortController()
  const abort = () => controller.abort()
  if (init.signal?.aborted) controller.abort()
  init.signal?.addEventListener('abort', abort, { once: true })
  const timeout = window.setTimeout(abort, 30000)
  try {
    return await api<T>(path, { ...init, signal: controller.signal })
  } catch (error) {
    if (controller.signal.aborted && !init.signal?.aborted) throw new Error('请求超时，请刷新核对服务状态后重试')
    throw error
  } finally {
    window.clearTimeout(timeout)
    init.signal?.removeEventListener('abort', abort)
  }
}

/** Responses are tied to their path, including the render before effect cleanup. */
export function useRegistryResource<T>(path: string, refreshToken = 0, intervalMs = 0, enabled = true) {
  const [state, setState] = useState<{ path: string; data: T | null; error: string; loading: boolean }>({
    path,
    data: null,
    error: '',
    loading: true,
  })
  useEffect(() => {
    if (!enabled) return
    let disposed = false,
      timer = 0
    const controller = new AbortController()
    setState((old) => ({ path, data: old.path === path ? old.data : null, error: '', loading: true }))
    const load = async () => {
      try {
        const data = await registryRequest<T>(path, { signal: controller.signal })
        if (!disposed) setState({ path, data, error: '', loading: false })
      } catch (error) {
        if (!disposed)
          setState((old) => ({
            path,
            data: old.path === path ? old.data : null,
            error: requestError(error),
            loading: false,
          }))
      }
      if (!disposed && intervalMs > 0) timer = window.setTimeout(() => void load(), intervalMs)
    }
    void load()
    return () => {
      disposed = true
      controller.abort()
      window.clearTimeout(timer)
    }
  }, [path, refreshToken, intervalMs, enabled])
  return state.path === path ? state : { path, data: null, error: '', loading: true }
}

export function useRegistryAction() {
  const [busy, setBusy] = useState(''),
    [error, setError] = useState('')
  const controller = useRef<AbortController | null>(null)
  const mounted = useRef(false)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      controller.current?.abort()
    }
  }, [])
  const act = async (label: string, work: (signal: AbortSignal) => Promise<void>) => {
    if (controller.current) return
    const current = new AbortController()
    controller.current = current
    setBusy(label)
    setError('')
    try {
      await work(current.signal)
    } catch (error) {
      if (mounted.current && !current.signal.aborted) setError(requestError(error))
    } finally {
      if (mounted.current) setBusy('')
      controller.current = null
    }
  }
  return { busy, error, act }
}
