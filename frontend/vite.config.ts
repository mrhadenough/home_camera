import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  // Preserve the browser Host and Origin for TrustedHost and CSRF validation.
  server: { proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false, ws: true } } },
  test: { environment: 'jsdom', setupFiles: './src/test-setup.ts', restoreMocks: true },
})
