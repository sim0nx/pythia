import { fileURLToPath, URL } from 'node:url'

import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'
import vuetify from 'vite-plugin-vuetify'

const backend = 'http://127.0.0.1:8000'

export default defineConfig({
  plugins: [vue(), vuetify({ autoImport: true })],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    // the lazily loaded ECharts chunk (dashboard only) is ~580 kB (~200 kB gzip)
    chunkSizeWarningLimit: 700,
    // fonts are never inlined as data: URLs, which the CSP (font-src 'self') blocks
    assetsInlineLimit: (file) => (/\.(woff2?|ttf|otf)$/.test(file) ? false : undefined),
  },
  server: {
    proxy: {
      '/api': backend,
      '/simple': backend,
      '/files': backend,
      '/healthz': backend,
      '/legacy': backend,
    },
  },
})
