import './shared/tokens.css'
import React from 'react'
import ReactDOM from 'react-dom/client'
import App from './App'
import AccessGate from './features/auth/AccessGate'
import WorkbenchErrorBoundary from './shared/WorkbenchErrorBoundary'
import './styles.css'
import './shared/WorkspaceNavigation.css'

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <AccessGate>
      <WorkbenchErrorBoundary>
        <App />
      </WorkbenchErrorBoundary>
    </AccessGate>
  </React.StrictMode>,
)
