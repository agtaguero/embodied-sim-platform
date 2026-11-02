import type { Reference } from './ResourceCenter'

export type GenerationEntrypoint =
  | {kind: 'recipe'; recipe_id: string}
  | {kind: 'model_collection' | 'resource_expert'; task_ref?: Reference; instance_ref?: Reference}
  | {kind: 'dataset_import'}
  | {kind: 'official_source'; source_id: string}

export type GenerationDestination = {
  benchmark_id: string
  task_id: string
  task_name: string
  entrypoint: GenerationEntrypoint
}
export type GenerationNavigation = GenerationDestination & {requestId: number}

export const sameReference = (left: Reference, right: Reference) => left.kind === right.kind
  && left.resource_id === right.resource_id && left.version_id === right.version_id
  && !!right.content_sha256 && left.content_sha256 === right.content_sha256
