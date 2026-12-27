import { cpSync, readFileSync } from 'node:fs'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const version = JSON.parse(readFileSync('node_modules/pdfjs-dist/package.json', 'utf8')).version

// pdf.js loads fonts, character maps and image decoders at run time; ship them with the site.
const pdfjsFiles = {
  name: 'pdfjs-files',
  buildStart() {
    for (const dir of ['cmaps', 'standard_fonts', 'wasm', 'iccs'])
      cpSync(`node_modules/pdfjs-dist/${dir}`, `public/assets/pdfjs-${version}/${dir}`, { recursive: true })
  },
}

export default defineConfig({
  plugins: [react(), pdfjsFiles],
  define: { __PDFJS__: JSON.stringify(`/assets/pdfjs-${version}/`) },
  build: { target: 'es2023', chunkSizeWarningLimit: 800 },
  server: { proxy: { '/api': { target: 'http://127.0.0.1:8000', changeOrigin: false } } },
})
