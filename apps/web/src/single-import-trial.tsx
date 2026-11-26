import './shared/tokens.css'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import AccessGate from './features/auth/AccessGate'
import SingleImportWorkspace from './features/data/SingleImportWorkspace'
import './styles.css'
import './shared/WorkspaceNavigation.css'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <AccessGate>
      <SingleImportWorkspace />
    </AccessGate>
  </StrictMode>,
)
