import { useSyncExternalStore } from 'react'

export const workspaceSections = {
  overview: {name: '工作台', views: {home: '开始工作'}},
  resources: {name: '资产与场景', views: {overview: '关系总览', assets: '资产库', scenes: '场景模板', tasks: '任务定义', instances: '任务实例', adaptations: '引擎适配', trials: '试运行记录', import: '资源导入', maintenance: '资源维护'}},
  evaluation: {name: '模型评测', views: {models: '待评测算法', protocols: '评测方案', libero: 'Libero任务', robotwin: 'Robotwin任务', robocasa: 'Robocasa任务', composed: '组合任务执行', comparisons: '结果对比'}},
  data: {name: '数据合成', views: {routes: '生成路线', recipes: '配方配置', model: '模型采集', batches: '批量生成', jobs: '生成记录', sources: '数据来源', versions: '数据版本', datasets: '数据集', import: '导入数据'}},
  runs: {name: '运行记录', views: {history: '运行历史', batches: '检查批次'}},
  system: {name: '本机环境', views: {environment: '环境配置', capacity: '执行资源', checks: '环境检查'}},
  capture: {name: '示范采集', views: {live: '原生采集'}},
} as const
export type WorkspaceSection = keyof typeof workspaceSections
export type WorkspaceRoute = {section: WorkspaceSection; view: string; params: URLSearchParams}
const defaults: Record<WorkspaceSection, string> = {overview: 'home', resources: 'overview', evaluation: 'models', data: 'routes', runs: 'history', system: 'environment', capture: 'live'}
const eventName = 'workspace-route-change'
const guards = new Set<(nextHash: string) => boolean>()
let approvedHash: string | undefined
export function registerWorkspaceGuard(guard: (nextHash: string) => boolean): () => void {
  guards.add(guard)
  return () => { guards.delete(guard) }
}
const allowNavigation = (hash: string) => [...guards].every(guard => guard(hash))

export function workspaceHref(section: WorkspaceSection, view = defaults[section], params: Record<string, string | undefined> = {}): string {
  const search = new URLSearchParams()
  Object.entries(params).forEach(([key, value]) => { if (value !== undefined && value !== '') search.set(key, value) })
  return `#/${section}/${view}${search.size ? `?${search.toString()}` : ''}`
}

export function navigateWorkspace(section: WorkspaceSection, view = defaults[section], params: Record<string, string | undefined> = {}, replace = false) {
  const next = workspaceHref(section, view, params)
  if (window.location.hash === next) return
  if (!allowNavigation(next)) return
  approvedHash = next
  if (replace) { window.history.replaceState(null, '', next); window.dispatchEvent(new Event(eventName)) }
  else window.location.hash = next
}

function subscribe(callback: () => void) {
  const onChange = () => { snapshot(); callback() }
  window.addEventListener('hashchange', onChange)
  window.addEventListener(eventName, onChange)
  return () => { window.removeEventListener('hashchange', onChange); window.removeEventListener(eventName, onChange) }
}
let lastHash: string | undefined
let lastRoute: WorkspaceRoute
function snapshot(): WorkspaceRoute {
  const requestedHash = window.location.hash
  const [path, search = ''] = requestedHash.replace(/^#\/?/, '').split('?')
  const [requestedSection, requestedView] = path.split('/')
  const retiredDirectory = requestedSection === 'evaluation' && requestedView === 'benchmarks'
  const hash = retiredDirectory ? `#/evaluation/protocols${search ? `?${search}` : ''}` : requestedHash
  if (retiredDirectory) window.history.replaceState(null, '', hash)
  if (hash === lastHash) return lastRoute
  if (lastHash !== undefined && hash !== approvedHash && !allowNavigation(hash)) {
    window.history.replaceState(null, '', lastHash || '#/overview/home')
    return lastRoute
  }
  approvedHash = undefined
  const section: WorkspaceSection = Object.hasOwn(workspaceSections, requestedSection) ? requestedSection as WorkspaceSection : 'overview'
  const view = retiredDirectory ? 'protocols' : Object.hasOwn(workspaceSections[section].views, requestedView) ? requestedView : defaults[section]
  lastHash = hash
  lastRoute = {section, view, params: new URLSearchParams(search)}
  return lastRoute
}

export function useWorkspaceRoute(): WorkspaceRoute {
  return useSyncExternalStore(subscribe, snapshot, snapshot)
}
