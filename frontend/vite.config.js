import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  // 开发时默认连正在运行的服务；设 ASQ_API 可以改连另一个测试服务
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy: { '/api': process.env.ASQ_API || 'http://127.0.0.1:8765' } },
  build: {
    chunkSizeWarningLimit: 700,
    rollupOptions: {
      output: {
        // 大依赖单独分包：浏览器可长期缓存；图表和公式只在用到的页面才下载
        manualChunks(id) {
          if (/node_modules\/(echarts|zrender)\//.test(id)) return 'echarts'
          if (/node_modules\/katex\//.test(id)) return 'katex'
          if (/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'react'
        },
      },
    },
  },
})
