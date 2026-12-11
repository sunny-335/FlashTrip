import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import router from './router'
import './style.css'
// 在入口预加载 maplibre 样式：生产构建中该 CSS 原本随 MapPane 懒加载，
// 慢网速下可能晚于地图初始化注入，导致画布容器高度为 0、地图空白。
// 提到入口后随首屏 CSS 同步加载，彻底消除该竞态。
import 'maplibre-gl/dist/maplibre-gl.css'

createApp(App).use(createPinia()).use(router).mount('#app')

// 仅生产环境注册离线能力；注册失败不影响应用启动。
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {
      // 忽略注册失败，避免阻断首屏
    })
  })
}
