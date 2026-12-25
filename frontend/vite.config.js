import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: { port: 5173, proxy: { '/api': 'http://127.0.0.1:8765' } },
  build: {
    chunkSizeWarningLimit: 1200,
    rollupOptions: {
      output: {
        // 大依赖单独分包：浏览器可长期缓存，业务代码更新时无需重新下载
        manualChunks: { echarts: ['echarts'], katex: ['katex'], react: ['react', 'react-dom'] },
      },
    },
  },
})
