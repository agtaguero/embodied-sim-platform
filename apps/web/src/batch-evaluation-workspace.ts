import {currentReadyModels, isSingleArmModel} from './external-models'
import type {ModelOptionIdentity} from './external-models'
import {workspaceHref} from './workspace-navigation'

export type BatchRoute = {page: 'list'|'new'|'definition'|'run'; step: number; area: 'run'|'members'|'identity'; offset: number; runOffset: number; memberOffset: number; planId: string; runId: string; executionId: string}
const offset = (value: string | null | undefined, size = 10) => value && /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) ? Math.floor(Number(value) / size) * size : 0
export function batchRoute(params = new URLSearchParams()): BatchRoute {
  const planId = params.get('plan') || '', runId = params.get('run') || '', executionId = params.get('execution') || ''
  return {page: params.get('page') === 'new' ? 'new' : runId ? 'run' : planId ? 'definition' : 'list',
    step: ['2', '3'].includes(params.get('step') || '') ? Number(params.get('step')) : 1,
    area: params.get('area') === 'identity' ? 'identity' : params.get('area') === 'members' || executionId ? 'members' : 'run',
    offset: offset(params.get('offset')), runOffset: offset(params.get('runOffset')), memberOffset: offset(params.get('memberOffset'), 3), planId, runId, executionId}
}
export function batchModels<T extends ModelOptionIdentity>(protocolId: string, models: readonly T[]): T[] {
  return currentReadyModels(models).filter(model => protocolId.startsWith('libero-') && isSingleArmModel(model))
}
export function batchChildHref(member: {selection: {source_kind?: string; plan_id: string}; execution_id?: string | null; copied_plan_id?: string | null; execution?: {plan_id?: string} | null}): string {
  if (['robotwin_native', 'robocasa_native_stream'].includes(member.selection.source_kind || '')) return workspaceHref('evaluation', 'protocols', {plan: member.execution?.plan_id || member.copied_plan_id || member.selection.plan_id})
  return workspaceHref('evaluation', 'libero', {execution: member.execution_id || undefined, plan: member.execution?.plan_id || member.copied_plan_id || undefined, area: 'run'})
}
