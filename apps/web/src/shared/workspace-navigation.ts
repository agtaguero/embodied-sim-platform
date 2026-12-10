import { useSyncExternalStore } from 'react'

export const workspaceSections = {
  overview: { name: '工作台', views: { home: '开始工作' } },
  resources: {
    name: '资产与场景',
    views: {
      assets: '资产库',
      scenes: '场景库',
      tasks: '任务与实例',
      benchmarks: 'Benchmark 目录',
      instances: '任务实例',
      adaptations: '引擎适配',
      trials: '试运行记录',
      import: '资源导入',
      maintenance: '资源维护',
    },
  },
  evaluation: {
    name: '模型评测',
    views: {
      models: '评测模型',
      protocols: '评测方案',
      libero: 'LIBERO',
      robotwin: 'RoboTwin',
      robocasa: 'RoboCasa',
      robodojo: 'RoboDojo',
      maniskill: 'ManiSkill',
      simpler: 'SimplerEnv',
      comparisons: '结果对比',
    },
  },
  data: { name: '数据合成', views: { create: '新建生成', tasks: '生成任务', datasets: '数据集', sources: '来源管理' } },
  runs: { name: '运行记录', views: { history: '运行记录' } },
  system: { name: '执行资源', views: { capacity: '执行资源' } },
} as const
export const resourceNavigation = ['assets', 'scenes', 'tasks', 'benchmarks'] as const
export function resourceNavParent(view: string) {
  if (view === 'instances' || view === 'trials') return 'tasks'
  return view === 'adaptations' ? 'assets' : view
}
export type WorkspaceSection = keyof typeof workspaceSections
export type WorkspaceRoute = { section: WorkspaceSection; view: string; params: URLSearchParams }
export function isSceneEditorRoute({ section, view, params }: WorkspaceRoute) {
  if (section !== 'resources' || view !== 'scenes') return false
  if (!params.get('resource')) return params.get('start') === 'new'
  return ['configure', 'validate'].includes(params.get('panel') || '') && params.get('action') !== 'create-task'
}
const defaults: Record<WorkspaceSection, string> = {
  overview: 'home',
  resources: 'assets',
  evaluation: 'models',
  data: 'create',
  runs: 'history',
  system: 'capacity',
}
const eventName = 'workspace-route-change'
const guards = new Set<(nextHash: string) => boolean>()
let approvedHash: string | undefined
export function registerWorkspaceGuard(guard: (nextHash: string) => boolean): () => void {
  guards.add(guard)
  return () => {
    guards.delete(guard)
  }
}
const allowNavigation = (hash: string) => [...guards].every((guard) => guard(hash))

/** Old deep links retain their selected records within the four data workspaces. */
export function normalizeDataRoute(view: string, input: URLSearchParams) {
  const params = new URLSearchParams(input)
  if (view === 'routes' || view === 'recipes') {
    params.set('method', view === 'recipes' ? 'recipe' : 'choose')
    view = 'create'
  } else if (view === 'jobs') {
    params.set('kind', 'generation')
    view = 'tasks'
  } else if (view === 'model' || view === 'batches') {
    const kind = view === 'model' ? 'model' : 'batch'
    const creating =
      params.get('action') === 'new' ||
      (view === 'model' && params.has('context') && !params.has('plan_id') && params.get('action') !== 'history')
    params.delete('action')
    params.set(creating ? 'method' : 'kind', kind)
    view = creating ? 'create' : 'tasks'
  } else if (view === 'versions') {
    if (!params.has('tab')) params.set('tab', 'versions')
    view = 'datasets'
  } else if (view === 'import') {
    params.set('action', 'import')
    view = 'sources'
  }
  return { view, params }
}

export function runHistoryFilters(params: URLSearchParams): Record<string, string> {
  return Object.fromEntries(
    ['query', 'status', 'page', 'page_size'].flatMap((key) => {
      const value = params.get(key)
      return value ? [[key, value]] : []
    }),
  )
}

export function workspaceHref(
  section: WorkspaceSection,
  view = defaults[section],
  params: Record<string, string | undefined> = {},
): string {
  let search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== '') search.set(key, value)
  })
  if (section === 'data') ({ view, params: search } = normalizeDataRoute(view, search))
  return `#/${section}/${view}${search.size ? `?${search.toString()}` : ''}`
}

export function navigateWorkspace(
  section: WorkspaceSection,
  view = defaults[section],
  params: Record<string, string | undefined> = {},
  replace = false,
) {
  const next = workspaceHref(section, view, params)
  if (window.location.hash === next) return true
  if (!allowNavigation(next)) return false
  approvedHash = next
  if (replace) {
    window.history.replaceState(null, '', next)
    window.dispatchEvent(new Event(eventName))
  } else window.location.hash = next
  return true
}

function subscribe(callback: () => void) {
  const onChange = () => {
    snapshot()
    callback()
  }
  window.addEventListener('hashchange', onChange)
  window.addEventListener(eventName, onChange)
  return () => {
    window.removeEventListener('hashchange', onChange)
    window.removeEventListener(eventName, onChange)
  }
}
let lastHash: string | undefined
let lastRoute: WorkspaceRoute
export function normalizeWorkspaceHash(hash: string) {
  const [path, search = ''] = hash.replace(/^#\/?/, '').split('?')
  const params = new URLSearchParams(search)
  if (path === 'system/environment') return workspaceHref('system', 'capacity', { panel: 'maintenance' })
  if (path === 'runs/batches') {
    if (params.get('action') === 'new')
      return workspaceHref('resources', 'benchmarks', {
        benchmark: params.get('benchmark') || undefined,
        kind: 'task',
        action: 'check-suite',
      })
    return workspaceHref('runs', 'history', { batch: params.get('batch') || undefined })
  }
  if (path === 'system/checks') {
    const benchmark = params.get('benchmark') || undefined
    const task = params.get('task')
    return task
      ? workspaceHref('resources', 'benchmarks', { benchmark, kind: 'task', task, action: 'diagnose' })
      : workspaceHref('resources', 'benchmarks', { benchmark, kind: 'task', action: 'check-suite' })
  }
  if (path === 'evaluation/composed') return '#/evaluation/protocols'
  if (path === 'evaluation/benchmarks') return '#/evaluation/protocols' + (search ? '?' + search : '')
  const [section, view] = path.split('/')
  if (section === 'capture')
    return workspaceHref('data', 'create', { method: 'teleop', recipe: params.get('recipe') || undefined })
  if (section === 'data') {
    const normalized = normalizeDataRoute(view, params)
    if (normalized.view !== view)
      return '#/data/' + normalized.view + (normalized.params.size ? '?' + normalized.params : '')
  }
  return hash
}

function snapshot(): WorkspaceRoute {
  const requestedHash = window.location.hash
  const hash = normalizeWorkspaceHash(requestedHash)
  const [path, search = ''] = hash.replace(/^#\/?/, '').split('?')
  const [requestedSection, requestedView] = path.split('/')
  if (hash !== requestedHash) window.history.replaceState(null, '', hash)
  if (hash === lastHash) return lastRoute
  if (lastHash !== undefined && hash !== approvedHash && !allowNavigation(hash)) {
    window.history.replaceState(null, '', lastHash || '#/overview/home')
    return lastRoute
  }
  approvedHash = undefined
  const section: WorkspaceSection = Object.hasOwn(workspaceSections, requestedSection)
    ? (requestedSection as WorkspaceSection)
    : 'overview'
  const view = Object.hasOwn(workspaceSections[section].views, requestedView) ? requestedView : defaults[section]
  lastHash = hash
  lastRoute = { section, view, params: new URLSearchParams(search) }
  return lastRoute
}

export function useWorkspaceRoute(): WorkspaceRoute {
  return useSyncExternalStore(subscribe, snapshot, snapshot)
}
