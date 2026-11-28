import { Component, type ReactNode } from 'react'
import WorkspaceRecovery from '../features/auth/WorkspaceRecovery'

/** A rejected lazy CSS/module load must not unmount the login and recovery UI. */
export default class WorkbenchErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  componentDidCatch(error: Error) {
    console.error('工作区页面加载失败', error.name, error.message)
  }

  render() {
    return this.state.failed ? <WorkspaceRecovery /> : this.props.children
  }
}
