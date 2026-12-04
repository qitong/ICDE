import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const devBackendUrl = process.env.VITE_DEV_BACKEND_URL || 'http://127.0.0.1:8000'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    proxy: {
      '/api': {
        target: devBackendUrl,
        changeOrigin: true,
      },
      '/health': {
        target: devBackendUrl,
        changeOrigin: true,
      },
      '/healthz': {
        target: devBackendUrl,
        changeOrigin: true,
      },
    },
  },
})
