import { createApp } from 'vue'
import { createPinia } from 'pinia'
import App from './App.vue'
import router from './router'
import { useUiStore } from './stores/ui'
import { initNetworkWatcher } from './lib/network'
import './style.css'
// 在入口预加载 maplibre 样式：生产构建中该 CSS 原本随 MapPane 懒加载，
// 慢网速下可能晚于地图初始化注入，导致画布容器高度为 0、地图空白。
// 提到入口后随首屏 CSS 同步加载，彻底消除该竞态。
import 'maplibre-gl/dist/maplibre-gl.css'

const pinia = createPinia()

// 在线状态监听必须在首个请求之前挂载，保证离线提示与缓存回退同时生效
initNetworkWatcher()

// 挂载前先实例化 UI store 以应用主题：登录 / 安装 / 分享是 standalone 页面，
// 不渲染 AppShell，若只靠组件初始化，深色偏好在这些页面不会生效。
useUiStore(pinia)

createApp(App).use(pinia).use(router).mount('#app')

// 仅生产环境注册离线能力；注册失败不影响应用启动。
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {
      // 忽略注册失败，避免阻断首屏
    })
  })
}
