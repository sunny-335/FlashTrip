/**
 * 全局在线状态：浏览器 offline/online 事件 + 接口层显式上报。
 *
 * 判定口径比 navigator.onLine 更严格：服务器不可达（或 Service Worker 命中
 * 缓存 / 返回离线兜底）也算离线，这样弱网与后端宕机都会显示同一套提示。
 */
import { ref } from 'vue'

export const online = ref(typeof navigator === 'undefined' ? true : navigator.onLine)

let initialized = false

/** 接口层发现网络不可用 / 命中缓存时调用，无需等待浏览器事件。 */
export function markOffline(): void {
  if (online.value) online.value = false
}

/** 接口层成功拿到真实响应时调用，用于弱网恢复后立刻收起提示。 */
export function markOnline(): void {
  if (!online.value) online.value = true
}

/** 在入口挂载一次监听；重复调用无副作用。 */
export function initNetworkWatcher(): void {
  if (initialized || typeof window === 'undefined') return
  initialized = true
  window.addEventListener('online', () => {
    online.value = true
    void probeConnectivity()
  })
  window.addEventListener('offline', () => {
    online.value = false
  })
  void probeConnectivity()
}

/**
 * 主动探活：navigator.onLine 只能反映网卡状态，后端不可达时它仍是 true。
 * 打开页面 / 网络恢复时各探一次，失败即按离线处理（提示条据此展示）。
 */
export async function probeConnectivity(): Promise<void> {
  if (typeof navigator !== 'undefined' && !navigator.onLine) {
    markOffline()
    return
  }
  try {
    const resp = await fetch('/api/v1/health', { cache: 'no-store', credentials: 'same-origin' })
    if (resp.ok) markOnline()
    else markOffline()
  } catch {
    markOffline()
  }
}
