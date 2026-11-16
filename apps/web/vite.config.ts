import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import release from '../../config/version.json'
// config/version.json is the single version source for the service and this UI.
export default defineConfig({
  define: { __APP_VERSION__: JSON.stringify(release.version) },
  plugins: [react()],
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8080' } },
})
