import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const training = process.env.TRAINING_WORKSPACE === 'true'
const api = training ? 'http://127.0.0.1:8100' : 'http://127.0.0.1:8000'

// https://vite.dev/config/
export default defineConfig({
  ...(training && { envDir: false, cacheDir: process.env.TRAINING_DATA_DIR ? process.env.TRAINING_DATA_DIR + '/vite-cache' : 'node_modules/.vite-training' }),
  define: { 'import.meta.env.VITE_TRAINING_WORKSPACE': JSON.stringify(training) },
  plugins: [react()],
  resolve: {
    alias: {
      // react-plotly.js expects plotly.js/dist/plotly, but we use the minified dist
      'plotly.js/dist/plotly': 'plotly.js-dist-min',
    },
  },
  server: {
    proxy: {
      // WebSocket proxy - must be before /api to match first
      '/api/v1/ws': {
        target: api,
        ws: true,
        changeOrigin: true,
        secure: false,
      },
      // Channel Engine Service proxy
      '/api/v1/ota': {
        target: training ? 'http://127.0.0.1:8101' : 'http://localhost:8001',
        changeOrigin: true,
      },
      // REST API proxy
      '/api': {
        target: api,
        changeOrigin: true,
      },
    },
  },
})