import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import release from '../../config/version.json'
// config/version.json is the single version source for the service and this UI.
export default defineConfig(({ mode }) => ({
  define: { __APP_VERSION__: JSON.stringify(release.version) },
  build: mode === 'single-import-trial' ? { rollupOptions: { input: 'single-import-trial.html' } } : undefined,
  plugins: [react()],
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8080' } },
}))
