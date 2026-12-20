import { defineConfig } from 'vite';

// 产物直接给 pywebview 用（file:// 与内置 http server 两种加载方式都要能跑），
// 所以 base 必须是相对路径，不能是 "/"。
export default defineConfig({
  base: './',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'chrome110',
    assetsInlineLimit: 0,
    sourcemap: false,
    rollupOptions: {
      output: {
        // 少一点碎片，方便排查是哪个文件报错
        manualChunks: undefined
      }
    }
  },
  server: {
    port: 5199,
    strictPort: true
  }
});