/* 瞬旅离线 Service Worker（手写，零依赖）。
 *
 * 缓存策略：
 *  1. 应用壳（/ 与 index.html）安装时预缓存；导航请求 network-first（6s 超时），
 *     失败回退缓存壳 —— 离线刷新不会白屏。
 *  2. 静态资源（/assets/、图标、manifest）stale-while-revalidate：
 *     命中缓存立即返回，同时后台更新，弱网下首屏不再等网络。
 *  3. 只读 API（GET /api/v1/*）network-first（4s 超时）并写入独立缓存，
 *     离线 / 超时回退上次成功的响应并标记 X-Flashtrip-Cache: hit；
 *     完全没有缓存时返回 503 + X-Flashtrip-Offline: 1，由前端展示离线提示
 *     （绝不再因为拿不到状态而落到安装向导）。
 *  4. 写请求（POST/PUT/PATCH/DELETE）一律不拦截、不缓存。
 *
 * 修改 VERSION 即可让 activate 清理旧缓存并全量升级。
 */
const VERSION = 'flashtrip-v4'
/** 构建时由 vite 插件替换为产物指纹；产物变化即触发全量缓存更新。 */
const BUILD_ID = '__FLASHTRIP_BUILD_ID__'
const SHELL_CACHE = `flashtrip-shell-${VERSION}-${BUILD_ID}`
const API_CACHE = `flashtrip-api-${VERSION}-${BUILD_ID}`
const PRECACHE_MANIFEST = '/precache-manifest.json'
const APP_SHELL = [
  '/',
  '/index.html',
  '/manifest.webmanifest',
  '/logo.svg',
  '/favicon.svg',
  '/icon-192.png',
  '/icon-512.png',
  '/icon-maskable-512.png',
  '/apple-touch-icon.png',
]
const API_PREFIX = '/api/'
const ASSET_PREFIX = '/assets/'
const STATIC_EXT = /\.(?:js|css|png|jpg|jpeg|gif|svg|webp|ico|woff2?|ttf|otf|map|webmanifest)$/i
/** 导航 / 接口的最长等待时间：超过即按弱网处理并回退缓存。 */
const NAV_TIMEOUT = 6000
const API_TIMEOUT = 4000
/** 只读接口缓存的条目上限，避免长期使用后无限膨胀。 */
const API_CACHE_LIMIT = 80
/** 登录态相关接口不落缓存，避免把旧登录态回放给下一个用户；健康探针用于实时探活。 */
const API_NO_CACHE = [/^\/api\/v1\/auth\//, /^\/api\/v1\/health(\/|$)/]

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(SHELL_CACHE)
      const targets = new Set(APP_SHELL)
      // 构建产物清单（含懒加载路由 chunk）：预缓存后离线进入任意路由都不会白屏
      try {
        const manifest = await fetch(new Request(PRECACHE_MANIFEST, { cache: 'reload' }))
        if (manifest.ok) {
          const list = await manifest.json()
          if (Array.isArray(list)) {
            for (const url of list) if (typeof url === 'string' && url.startsWith('/')) targets.add(url)
          }
        }
      } catch {
        /* 清单缺失时退化为只预缓存应用壳 */
      }
      // 逐个预缓存：任一资源 404 不影响整体安装
      await Promise.all(
        [...targets].map(async (url) => {
          try {
            const response = await fetch(new Request(url, { cache: 'reload' }))
            if (response && response.ok) await cache.put(url, response)
          } catch {
            /* 离线安装时预缓存失败，等待首次在线访问时补齐 */
          }
        }),
      )
      await self.skipWaiting()
    })(),
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keys = await caches.keys()
      await Promise.all(
        keys
          .filter((key) => key.startsWith('flashtrip-') && key !== SHELL_CACHE && key !== API_CACHE)
          .map((key) => caches.delete(key)),
      )
      await self.clients.claim()
    })(),
  )
})

/** 允许页面主动触发更新（window 侧无需等待下次导航）。 */
self.addEventListener('message', (event) => {
  if (event.data === 'SKIP_WAITING') void self.skipWaiting()
})

/** 给 fetch 加超时：超时即 reject，由调用方回退缓存。 */
function withTimeout(promise, ms) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('timeout')), ms)
    promise.then(
      (value) => {
        clearTimeout(timer)
        resolve(value)
      },
      (error) => {
        clearTimeout(timer)
        reject(error)
      },
    )
  })
}

/** 复制响应并附加标记头，前端据此显示「离线 / 缓存」提示。 */
async function tagged(response, key, value) {
  try {
    const body = await response.clone().blob()
    const headers = new Headers(response.headers)
    headers.set(key, value)
    return new Response(body, {
      status: response.status,
      statusText: response.statusText,
      headers,
    })
  } catch {
    return response
  }
}

/** 判断是否按静态资源处理：构建产物、图标与清单文件。 */
function isStaticAsset(pathname) {
  return pathname.startsWith(ASSET_PREFIX) || pathname === '/manifest.webmanifest' || STATIC_EXT.test(pathname)
}

/** 只读接口是否允许写入缓存。 */
function isCacheableApi(url) {
  return !API_NO_CACHE.some((pattern) => pattern.test(url.pathname))
}

/** 缓存条目超过上限时删除最旧的，保持缓存体积可控。 */
async function trimCache(name, limit) {
  const cache = await caches.open(name)
  const keys = await cache.keys()
  if (keys.length <= limit) return
  await Promise.all(keys.slice(0, keys.length - limit).map((key) => cache.delete(key)))
}

/** 离线且没有任何缓存时的兜底页：只提示，不渲染应用（避免误判为未安装）。 */
function offlineDocument() {
  const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>瞬旅 · 离线</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#fafaf8;color:#1f2937;
font:15px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
@media (prefers-color-scheme:dark){body{background:#141816;color:#e5e7eb}}
main{max-width:26rem;padding:32px;text-align:center}h1{margin:0 0 12px;font-size:18px}
p{margin:0;color:#6b7280}button{margin-top:20px;padding:10px 18px;border:0;border-radius:10px;
background:#0f766e;color:#fff;font-size:14px;cursor:pointer}</style></head>
<body><main><h1>当前处于离线状态</h1><p>页面尚未缓存到本地，请恢复网络后重试。</p>
<button onclick="location.reload()">重新加载</button></main></body></html>`
  return new Response(html, {
    status: 200,
    headers: { 'Content-Type': 'text/html; charset=utf-8', 'X-Flashtrip-Offline': '1' },
  })
}

/** 导航：优先联网，超时 / 离线回退缓存的应用壳。 */
async function handleNavigate(request) {
  const cache = await caches.open(SHELL_CACHE)
  try {
    const response = await withTimeout(fetch(request), NAV_TIMEOUT)
    if (response && response.ok) {
      await cache.put('/index.html', response.clone())
      return response
    }
    throw new Error(`status ${response && response.status}`)
  } catch {
    const cached = (await cache.match('/index.html')) || (await cache.match('/'))
    return cached ? tagged(cached, 'X-Flashtrip-Cache', 'hit') : offlineDocument()
  }
}

/** 只读接口：优先联网并回写缓存，失败回退上次成功的响应。 */
async function handleApi(request, url) {
  const cache = await caches.open(API_CACHE)
  const cacheable = isCacheableApi(url)
  const store = async (response) => {
    if (response && response.ok && cacheable) {
      const type = response.headers.get('content-type') || ''
      if (type.includes('application/json')) {
        await cache.put(request, response.clone())
        void trimCache(API_CACHE, API_CACHE_LIMIT)
      }
    }
    return response
  }
  try {
    const response = await withTimeout(fetch(request), API_TIMEOUT)
    // 304 说明浏览器带 If-None-Match 且本地副本有效，但 SW 缓存里可能还没有完整响应：
    // 补一次无条件请求把完整 200 存下来，离线时才有内容可回放。
    if (response.status === 304 && cacheable && !(await cache.match(request))) {
      const full = await withTimeout(fetch(new Request(request.url, { credentials: 'same-origin' })), API_TIMEOUT)
      return store(full)
    }
    return store(response)
  } catch {
    const cached = await cache.match(request)
    if (cached) return tagged(cached, 'X-Flashtrip-Cache', 'hit')
    return new Response(
      JSON.stringify({
        code: 5000,
        data: null,
        message: '当前处于离线状态，且没有可用的本地缓存',
        request_id: '',
      }),
      {
        status: 503,
        headers: {
          'Content-Type': 'application/json; charset=utf-8',
          'X-Flashtrip-Offline': '1',
        },
      },
    )
  }
}

/** 静态资源：命中缓存立即返回，同时后台更新缓存。 */
async function staleWhileRevalidate(request) {
  const cache = await caches.open(SHELL_CACHE)
  const cached = await cache.match(request)
  const network = fetch(request)
    .then((response) => {
      if (response && response.ok && response.type === 'basic') {
        void cache.put(request, response.clone())
      }
      return response
    })
    .catch(() => null)
  if (cached) return cached
  const response = await network
  return response || Response.error()
}

self.addEventListener('fetch', (event) => {
  const request = event.request
  if (request.method !== 'GET') return
  let url
  try {
    url = new URL(request.url)
  } catch {
    return
  }
  if (url.origin !== self.location.origin) return

  if (request.mode === 'navigate') {
    event.respondWith(handleNavigate(request))
    return
  }
  if (url.pathname.startsWith(API_PREFIX)) {
    event.respondWith(handleApi(request, url))
    return
  }
  if (isStaticAsset(url.pathname)) {
    event.respondWith(staleWhileRevalidate(request))
  }
})
