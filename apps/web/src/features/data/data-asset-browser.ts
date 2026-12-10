/** Presentation projections. Frozen descriptors and qualification claims remain unchanged. */
export type PublishedDataset = {
  id: string
  name?: string
  task_name?: string
  task_id: string
  benchmark_id?: string | null
  recipe_id?: string
  method?: string
  trajectory_method?: string
  status: string
  accepted_episodes: number
  created_at: string
  sha256?: string
  native_success_verified?: boolean
  format_verified?: boolean
  source_archive_sha256?: string
  generation_id?: string
  provenance?: Record<string, unknown>
}
export type BrowseVersion = {
  trajectory_method?: string
  last_checked_at?: string | null
  id: string
  version: number
  created_at: string
  availability: string
  current_availability?: string
  archived: boolean
  managed_binding?: { dataset_id: string }
  managed_dataset?: { dataset_id: string }
  rollout_binding?: { report: { outcome: string } }
  last_official_check?: { episodes?: number | null }
  resolved_scope?: { benchmark_id: string | null; task_ids: string[]; status: string; reason?: string | null }
  descriptor: {
    scope: { benchmark_id: string | null; task_ids: string[] }
    publication: { kind: string }
    process: { kind: string; method_id: string }
    lineage: { episode_sha256?: string[]; episode_count?: number | null }
  }
}
export type BrowseAsset = {
  id: string
  name: string
  description: string
  latest_version: BrowseVersion
  versions?: BrowseVersion[]
}
export type DatasetRow = {
  checkedAt?: string | null
  key: string
  assetId?: string
  versionId?: string
  version?: number
  datasetId?: string
  title: string
  task: string
  benchmark: string
  method: string
  kind: 'managed' | 'rollout' | 'source'
  count: number | null
  availability: string
  publication: string
  quality: string
  createdAt: string
  archived: boolean
}
const methods: Record<string, string> = {
  GENERATION: '原生生成',
  DIRECT_IMPORT: 'ZIP 导入',
  COMPOSITION: '组合发布',
  AUGMENTATION: '数据扩增',
  ORIGINAL: '原始来源',
  REGISTRATION: '来源登记',
  CONVERSION: '格式转换',
  REPLAY: '动作重放',
}
const trajectoryMethods: Record<string, string> = {
  HUMAN_TELEOPERATION: '遥操采集',
  EXTERNAL_DEVICE_INPUT: '遥操采集（外部输入）',
  SCRIPT_PLANNER: '脚本／运动规划',
  POLICY_ROLLOUT: '专家策略',
  SOURCE_REPLAY: '示范回放',
  DEMO_AUGMENT: '示范扩增',
}
export function trajectoryMethodName(method: unknown): string | undefined {
  if (typeof method !== 'string' || !method) return undefined
  return Object.hasOwn(trajectoryMethods, method) ? trajectoryMethods[method] : method
}

export const benchmarkName = (id: string) =>
  (
    ({
      libero: 'LIBERO',
      robotwin: 'RoboTwin',
      robocasa: 'RoboCasa',
      maniskill: 'ManiSkill',
      simpler: 'SimplerEnv',
      mujoco: 'MuJoCo',
      portable: '可移植任务（Portable）',
    }) as Record<string, string>
  )[id] ||
  id ||
  '范围未确认'
export const taskName = (id: string) => id.replace(/[_]+/g, ' ') || '任务未声明'
export function readableDatasetName(dataset: PublishedDataset) {
  const origin = trajectoryMethodName(dataset.trajectory_method)
  return dataset.name && !/^(dataset-|ds-|gen-|import-)/i.test(dataset.name)
    ? dataset.name
    : `${dataset.task_name || taskName(dataset.task_id)} / ${origin || (dataset.source_archive_sha256 ? '导入数据' : dataset.recipe_id || dataset.generation_id ? '生成数据' : '轨迹数据')}`
}
export const versionDatasetId = (version: BrowseVersion) =>
  (version.managed_binding || version.managed_dataset)?.dataset_id
export const isDatasetVersion = (version: BrowseVersion) => !!(versionDatasetId(version) || version.rollout_binding)
export function assetRow(asset: BrowseAsset, version: BrowseVersion, dataset?: PublishedDataset): DatasetRow {
  const scope = version.resolved_scope || version.descriptor.scope
  const kind = version.rollout_binding ? 'rollout' : versionDatasetId(version) ? 'managed' : 'source'
  const method =
    kind === 'rollout'
      ? '历史模型回合'
      : trajectoryMethodName(version.trajectory_method) ||
        methods[version.descriptor.process.kind] ||
        version.descriptor.process.kind
  const task = scope.task_ids.map(taskName).join('、') || '任务未声明'
  const automatic =
    asset.name === versionDatasetId(version) || /^(dataset-|ds-|gen-|rollout-|model-rollout-)/i.test(asset.name)
  return {
    key: version.id,
    assetId: asset.id,
    versionId: version.id,
    version: version.version,
    datasetId: versionDatasetId(version),
    title: automatic ? `${task} / ${method}` : asset.name,
    task,
    benchmark: scope.benchmark_id || '',
    method: kind === 'rollout' ? method : [method, version.descriptor.process.method_id].filter(Boolean).join(' / '),
    kind,
    count:
      kind === 'rollout'
        ? 1
        : (dataset?.accepted_episodes ??
          version.descriptor.lineage.episode_count ??
          version.descriptor.lineage.episode_sha256?.length ??
          version.last_official_check?.episodes ??
          null),
    availability: version.availability,
    checkedAt: version.last_checked_at,
    publication: version.descriptor.publication.kind,
    quality: version.rollout_binding
      ? ({ SUCCESS: '任务成功', TASK_FAILURE: '任务未成功', EXECUTION_ERROR: '执行异常' } as Record<string, string>)[
          version.rollout_binding.report.outcome
        ] || version.rollout_binding.report.outcome
      : dataset?.native_success_verified
        ? '原生成功已验证'
        : '以版本校验记录为准',
    createdAt: version.created_at,
    archived: version.archived,
  }
}
export function datasetRows(assets: BrowseAsset[], datasets: PublishedDataset[]): DatasetRow[] {
  const byId = new Map(datasets.map((item) => [item.id, item])),
    linked = new Set<string>(),
    rows: DatasetRow[] = []
  for (const asset of assets)
    for (const version of asset.versions || [asset.latest_version]) {
      if (!isDatasetVersion(version)) continue
      const id = versionDatasetId(version)
      if (id) linked.add(id)
      rows.push(assetRow(asset, version, id ? byId.get(id) : undefined))
    }
  for (const dataset of datasets)
    if (!linked.has(dataset.id))
      rows.push({
        key: dataset.id,
        datasetId: dataset.id,
        title: readableDatasetName(dataset),
        task: dataset.task_name || taskName(dataset.task_id),
        benchmark: dataset.benchmark_id || '',
        method:
          trajectoryMethodName(dataset.trajectory_method) ||
          (dataset.source_archive_sha256 ? 'ZIP 导入' : dataset.recipe_id || dataset.method || '来源见数据清单'),
        kind: 'managed',
        count: dataset.accepted_episodes,
        availability: dataset.status,
        publication: '',
        quality: dataset.native_success_verified
          ? '原生成功已验证'
          : dataset.format_verified
            ? '格式已核验；任务成功未验证'
            : '校验状态见清单',
        createdAt: dataset.created_at,
        archived: false,
      })
  return rows.sort((a, b) => b.createdAt.localeCompare(a.createdAt) || a.key.localeCompare(b.key))
}
export function sourceRows(assets: BrowseAsset[], datasets: PublishedDataset[]): DatasetRow[] {
  const byId = new Map(datasets.map((item) => [item.id, item]))
  return assets.flatMap((asset) => {
    const version = (asset.versions || [asset.latest_version])
      .filter((item) => item.descriptor.publication.kind !== 'PLATFORM_DERIVED')
      .sort((a, b) => b.version - a.version)[0]
    return version ? [assetRow(asset, version, byId.get(versionDatasetId(version) || ''))] : []
  })
}
