import { Component, useState, type ReactNode } from 'react'
import { LogoutButton } from '../auth/AccessGate'
import { useWorkspaceRoute, workspaceHref } from '../../shared/workspace-navigation'
import DataAssetCenter from './DataAssetCenter'

const datasets = workspaceHref('data', 'datasets')
const sources = workspaceHref('data', 'sources')
const importForm = workspaceHref('data', 'sources', { action: 'import' })

class TrialPageBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    if (this.state.failed)
      return (
        <p role="alert">
          无法加载试用页面。
          <button className="text-button" onClick={() => window.location.reload()}>
            重新加载
          </button>
        </p>
      )
    return this.props.children
  }
}

export default function SingleImportWorkspace() {
  const { view, params } = useWorkspaceRoute()
  const path = window.location.hash.split('?')[0]
  const action = params.get('action') || ''
  const inDatasets = path === datasets && ['', 'browse'].includes(action)
  const inSources = path === sources && ['', 'browse', 'import'].includes(action)
  const home = !path || path === workspaceHref('overview', 'home')
  const [notice, setNotice] = useState<{ message: string; error?: boolean }>()
  const showNotice = (message: string, error?: boolean) => setNotice({ message, error })

  return (
    <main>
      <div className="page-heading">
        <h1>{inDatasets ? '数据集' : inSources ? '来源管理' : '单次数据导入试用'}</h1>
        <LogoutButton onError={(message) => showNotice(message, true)} />
      </div>
      <nav className="workspace-subnav" aria-label="试用导航">
        <a href={datasets} aria-current={inDatasets ? 'page' : undefined}>
          数据集
        </a>
        <a href={sources} aria-current={inSources && action !== 'import' ? 'page' : undefined}>
          来源管理
        </a>
        <a href={importForm} aria-current={inSources && action === 'import' ? 'page' : undefined}>
          导入数据
        </a>
      </nav>
      {notice && <p role={notice.error ? 'alert' : 'status'}>{notice.message}</p>}
      {home && <p>选择本次提供的 FrozenLake ZIP，导入一次并查看结果。文件上限为 64 KiB。</p>}
      {!home && !inDatasets && !inSources && (
        <div className="alert error" role="alert">
          <p>当前页面不在试用范围内。请从试用导航进入导入页面。</p>
        </div>
      )}
      {(inDatasets || inSources) && (
        <TrialPageBoundary key={view}>
          <DataAssetCenter mode={inDatasets ? 'datasets' : 'sources'} showNotice={showNotice} singleImportTrial />
        </TrialPageBoundary>
      )}
    </main>
  )
}
