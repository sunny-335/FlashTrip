import { readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import vue from '@vitejs/plugin-vue'
import { defineConfig, type Plugin } from 'vite'

/**
 * 构建后生成 precache-manifest.json（SW 安装时按它预缓存全部产物）。
 *
 * 为什么需要：路由页面是懒加载 chunk，哈希文件名在构建前未知。若只预缓存
 * index.html，离线首次进入某个未访问过的路由会因 chunk 404 而卡在骨架屏
 * （例如离线时跳转 /offline 自己）。产出清单后 Service Worker 可一次预缓存。
 */
function precacheManifest(): Plugin {
  return {
    name: 'flashtrip-precache-manifest',
    apply: 'build',
    closeBundle() {
      const outDir = fileURLToPath(new URL('./dist', import.meta.url))
      const urls: string[] = []
      const walk = (dir: string) => {
        for (const name of readdirSync(dir)) {
          const full = join(dir, name)
          if (statSync(full).isDirectory()) {
            walk(full)
            continue
          }
          const rel = relative(outDir, full).split(sep).join('/')
          if (rel === 'precache-manifest.json' || rel === 'sw.js' || rel.endsWith('.map')) continue
          urls.push(`/${rel}`)
        }
      }
      try {
        walk(outDir)
        const manifest = JSON.stringify(urls.sort(), null, 0)
        writeFileSync(join(outDir, 'precache-manifest.json'), manifest)
        // 把构建指纹写进 sw.js：产物一变缓存名就变，旧缓存随 activate 一起清理
        const swPath = join(outDir, 'sw.js')
        const sw = readFileSync(swPath, 'utf8')
        let hash = 0
        for (let i = 0; i < manifest.length; i += 1) hash = (hash * 31 + manifest.charCodeAt(i)) | 0
        writeFileSync(swPath, sw.replace('__FLASHTRIP_BUILD_ID__', Math.abs(hash).toString(36)))
      } catch {
        // 清单生成失败不影响构建，离线能力退化为按需缓存
      }
    },
  }
}

export default defineConfig({
  plugins: [vue(), tailwindcss(), precacheManifest()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
    },
  },
  build: {
    // public/ 下的图标、manifest.webmanifest、sw.js 由 Vite 原样复制到 dist，
    // 离线能力用手写 Service Worker 实现，不引入 vite-plugin-pwa，故无需额外配置。
    outDir: 'dist',
    assetsDir: 'assets',
    sourcemap: false,
    chunkSizeWarningLimit: 1200,
    rollupOptions: {
      output: {
        // MapLibre GL JS 体积较大，单独成块便于缓存；仅在进入行程页时加载。
        // lucide 图标默认一个图标一个几百字节的 chunk，仪表盘一次要发十几个请求，
        // 统一并入单一 icons 块，把图标请求压到 1 个。
        manualChunks(id) {
          if (id.includes('node_modules/maplibre-gl/') && !id.endsWith('.css')) return 'maplibre'
          if (id.includes('/node_modules/vue/') || id.includes('/node_modules/@vue/')) return 'vue'
          if (id.includes('lucide-vue-next/') && !id.endsWith('.css')) return 'icons'
        },
      },
    },
  },
})
