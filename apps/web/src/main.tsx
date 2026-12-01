import './shared/tokens.css'
import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import AccessGate, { useWorkspaceProject } from './features/auth/AccessGate'
import { WarmupProvider } from './features/evaluation/EvaluationWarmup'
import WorkbenchErrorBoundary from './shared/WorkbenchErrorBoundary'
import './styles.css'
import './shared/WorkspaceNavigation.css'

function Workbench() {
  const project = useWorkspaceProject()
  return (
    <WarmupProvider project={project}>
      <App />
    </WarmupProvider>
  )
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <AccessGate>
      <WorkbenchErrorBoundary>
        <Workbench />
      </WorkbenchErrorBoundary>
    </AccessGate>
  </React.StrictMode>,
)
