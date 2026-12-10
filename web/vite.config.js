import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 开发环境代理到本地 bid-app（容器内由 nginx 转发）
export default defineConfig({
  plugins: [vue()],
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8001', changeOrigin: true },
      '/dp': { target: 'http://127.0.0.1:8002', changeOrigin: true, rewrite: (p) => p.replace(/^\/dp/, '') },
      '/ev': { target: 'http://127.0.0.1:8003', changeOrigin: true, rewrite: (p) => p.replace(/^\/ev/, '') },
      '/gw': { target: 'http://127.0.0.1:8004', changeOrigin: true, rewrite: (p) => p.replace(/^\/gw/, '') },
    },
  },
})
