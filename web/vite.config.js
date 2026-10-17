import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// ============================================================
// Vite 配置
//
// 【开发与交付的两种形态】
//   开发时：npm run dev → http://localhost:5173
//           /api 与 /ws 通过 proxy 转发到本地后端 :8000，
//           前后端分离，前端有独立的热更新。
//   交付时：npm run build → 产出 web/dist，
//           FastAPI 直接托管该目录，浏览器只访问 :8000，
//           对外表现为单一服务，无需单独起前端。
//
// 【为什么 base 用相对路径】
//   交付形态下页面由 FastAPI 挂在根路径托管，桌面版可能以任意子路径打开。
//   相对路径让产物不依赖部署位置。
// ============================================================

export default defineConfig({
  plugins: [react()],
  base: "./",
  build: {
    // 产物输出到 web/dist，与 Vite 默认目录一致，FastAPI 直接托管
    outDir: "dist",
    emptyOutDir: true,
    // 桌面交付场景不需要 sourcemap，减小体积
    sourcemap: false,
  },
  server: {
    port: 5173,
    strictPort: true,
    proxy: {
      // 后端 HTTP 接口
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
      },
      // WebSocket 实时推送（需显式开启 ws，否则握手失败）
      "/ws": {
        target: "ws://127.0.0.1:8000",
        ws: true,
      },
    },
  },
});
