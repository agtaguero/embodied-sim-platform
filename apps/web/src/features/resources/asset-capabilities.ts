import type { AssetThumbnailPreview } from './AssetThumbnail'
import type { Reference } from './ResourceCenter'

export const assetTypes = {
  robot: '机器人',
  gripper: '夹爪',
  object: '物体',
  furniture: '家具',
  environment: '环境',
  material: '材质',
} as const
export type AssetType = keyof typeof assetTypes
export type CapabilityStage = {
  status: 'passed' | 'failed' | 'unsupported' | 'not_checked' | 'unknown'
  validity: 'historical' | 'stale' | 'not_checked' | 'unknown'
  reason: string
  evidence: { id: string; created_at: string; status: string; url: string } | null
}
export type AssetCapabilitySummary = {
  resource: Reference
  name: string
  asset_type: string
  format: string | null
  source_asset: Reference | null
  engine: string | null
  engine_version: string | null
  method: 'native' | 'converted' | null
  stages: Record<'static' | 'engine_load' | 'short_step' | 'task', CapabilityStage>
  dependencies: {
    files: {
      declared: number
      examined: number
      present_unverified: number
      missing: number
      unsafe: number
      truncated: boolean
      integrity: 'not_checked'
    }
    interpreter: { status: 'present_unverified' | 'missing' | 'unknown'; reason: string }
    runtime: { status: 'unknown'; reason: string }
  }
  limitations: string[]
  preview: AssetThumbnailPreview
  preview_reason: string
  adaptations: { items: AssetCapabilitySummary[]; total: number; truncated: boolean }
}
export type AssetCapabilityPage = { schema_version: 'asset-capability-summary.v1'; items: AssetCapabilitySummary[] }
export const capabilityKey = (reference: Reference) =>
  `${reference.kind}/${reference.resource_id}/${reference.version_id}/${reference.content_sha256}`
