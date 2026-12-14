import { createRouter, createWebHistory, type RouteRecordRaw } from 'vue-router'
import PlaceholderView from '@/views/PlaceholderView.vue'
import { markOffline, markOnline } from '@/lib/network'

/**
 * 视图按需加载：import.meta.glob 只匹配磁盘上存在的文件，
 * 尚未实现的模块自动回退到 PlaceholderView，因此新增 View 无需修改路由表。
 * 约定：所有视图命名为 src/views/XxxView.vue。
 */
const modules = import.meta.glob('../views/*View.vue')
const view = (name: string) =>
  modules[`../views/${name}View.vue`] ?? (() => Promise.resolve({ default: PlaceholderView }))

const routes: RouteRecordRaw[] = [
  { path: '/install', name: 'install', component: view('Install'), meta: { standalone: true, title: '安装向导' } },
  { path: '/login', name: 'login', component: view('Login'), meta: { standalone: true, title: '登录' } },
  // 离线页：服务器不可达且本地没有安装状态快照时停在这里，绝不误判为「未安装」
  { path: '/offline', name: 'offline', component: view('Offline'), meta: { standalone: true, hideAgent: true, hideBottomNav: true, title: '离线' } },
  { path: '/invite/:token', name: 'invite', component: view('Invite'), meta: { standalone: true, title: '加入行程' } },
  // 公开分享页：独立渲染、无 AI 按钮，且不进入安装守卫与登录守卫
  { path: '/share/:token', name: 'share', component: view('Share'), meta: { standalone: true, public: true, hideAgent: true, hideBottomNav: true, title: '分享行程' } },
  { path: '/', redirect: '/dashboard' },
  { path: '/dashboard', name: 'dashboard', component: view('Dashboard'), meta: { title: '仪表盘' } },
  { path: '/footprints', name: 'footprints', component: view('Footprints'), meta: { title: '足迹' } },
  { path: '/memories', name: 'memories', component: view('Memories'), meta: { title: '记忆' } },
  { path: '/trips', name: 'trips', component: view('Trips'), meta: { title: '行程' } },
  { path: '/trips/:tripId/plan', name: 'trip-plan', component: view('TripPlan'), meta: { title: '行程规划', hideBottomNav: true } },
  { path: '/trips/:tripId/bookings', name: 'trip-bookings', component: view('Bookings'), meta: { title: '预定', hideBottomNav: true } },
  { path: '/trips/:tripId/transports', name: 'trip-transports', component: view('Transports'), meta: { title: '交通', hideBottomNav: true } },
  { path: '/trips/:tripId/expenses', name: 'trip-expenses', component: view('Expenses'), meta: { title: '费用', hideBottomNav: true } },
  { path: '/trips/:tripId/packing', name: 'trip-packing', component: view('Packing'), meta: { title: '物品', hideBottomNav: true } },
  { path: '/trips/:tripId/moments', name: 'trip-moments', component: view('Moments'), meta: { title: '瞬间', hideBottomNav: true } },

  // 足迹地图点击进入「该行程的记忆」：与全局记忆页共用视图，按 tripId 过滤
  { path: '/trips/:tripId/memories', name: 'trip-memories', component: view('Memories'), meta: { title: '行程记忆', hideBottomNav: true } },
  { path: '/trips/:tripId/collab', name: 'trip-collab', component: view('Collab'), meta: { title: '协作', hideBottomNav: true } },
  { path: '/settings', name: 'settings', component: view('Settings'), meta: { title: '设置', hideAgent: true } },
  { path: '/:pathMatch(.*)*', redirect: '/dashboard' },
]

const router = createRouter({ history: createWebHistory(), routes })

export interface OnboardingState {
  ai_configured: boolean
  ai_skipped: boolean
  completed: boolean
}
export interface BootstrapUser {
  id: string
  username: string
  display_name: string
  role: string
  must_set_password: boolean
}
export interface BootstrapState {
  installed: boolean
  unlocked: boolean
  authenticated: boolean
  passwordResetRequired: boolean
  installId: string
  version: string
  onboarding: OnboardingState
  user: BootstrapUser | null
  /** 服务器不可达且没有本地快照：无法判定安装 / 登录状态，只能停到离线页 */
  offline: boolean
}

const EMPTY_ONBOARDING: OnboardingState = { ai_configured: false, ai_skipped: false, completed: false }

function emptyState(): BootstrapState {
  return {
    installed: false,
    unlocked: false,
    authenticated: false,
    passwordResetRequired: false,
    installId: '',
    version: '',
    onboarding: { ...EMPTY_ONBOARDING },
    user: null,
    offline: false,
  }
}

/** 本地快照：解决「强制刷新每次都重新探测首次安装」——安装状态稳定，冷加载先用快照决策。 */
const STORAGE_KEY = 'flashtrip.bootstrap.v1'
/** 快照新鲜期：期内路由切换不再发起校验请求；过期后后台 ETag 校验一次。 */
const BOOT_TTL_MS = 60_000

interface CachedBoot {
  state: BootstrapState
  etag: string
  at: number
}

function readStored(): CachedBoot | null {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<CachedBoot>
    if (!parsed || typeof parsed !== 'object' || !parsed.state) return null
    return {
      state: { ...emptyState(), ...parsed.state },
      etag: typeof parsed.etag === 'string' ? parsed.etag : '',
      at: typeof parsed.at === 'number' ? parsed.at : 0,
    }
  } catch {
    return null
  }
}

function writeStored(cache: CachedBoot | null): void {
  if (typeof window === 'undefined') return
  try {
    if (!cache) window.localStorage.removeItem(STORAGE_KEY)
    else window.localStorage.setItem(STORAGE_KEY, JSON.stringify(cache))
  } catch {
    /* 隐私模式 / 配额不足：忽略，退化为内存缓存 */
  }
}

function normalize(data: Record<string, unknown> | undefined): BootstrapState {
  const raw = (data?.onboarding ?? {}) as Record<string, unknown>
  const user = data?.user as Record<string, unknown> | null | undefined
  return {
    installed: Boolean(data?.installed),
    unlocked: Boolean(data?.unlocked),
    authenticated: Boolean(data?.authenticated),
    passwordResetRequired: Boolean(data?.password_reset_required),
    installId: String(data?.install_id ?? ''),
    version: String(data?.version ?? ''),
    onboarding: {
      ai_configured: Boolean(raw.ai_configured),
      ai_skipped: Boolean(raw.ai_skipped),
      completed: Boolean(raw.completed),
    },
    user: user
      ? {
          id: String(user.id ?? ''),
          username: String(user.username ?? ''),
          display_name: String(user.display_name ?? ''),
          role: String(user.role ?? 'member'),
          must_set_password: Boolean(user.must_set_password),
        }
      : null,
    offline: false,
  }
}

let bootCache: CachedBoot | null = readStored()
let bootPending: Promise<BootstrapState> | null = null
/** 会话代次：缓存失效后递增，用于丢弃仍在途的旧引导响应。 */
let bootGeneration = 0
const bootListeners = new Set<(state: BootstrapState) => void>()

/** 订阅引导状态变化（用于 AI 首次配置弹窗等需要跟随状态刷新的 UI）。 */
export function onBootstrapChange(cb: (state: BootstrapState) => void): () => void {
  bootListeners.add(cb)
  return () => bootListeners.delete(cb)
}

function applyState(state: BootstrapState, etag: string): void {
  bootCache = { state, etag, at: Date.now() }
  writeStored(bootCache)
  for (const listener of bootListeners) {
    try {
      listener(state)
    } catch {
      /* 单个订阅者异常不影响引导流程 */
    }
  }
}

function touchCache(etag: string): void {
  if (!bootCache) return
  bootCache = { ...bootCache, etag: etag || bootCache.etag, at: Date.now() }
  writeStored(bootCache)
}

function stateChanged(a: BootstrapState, b: BootstrapState): boolean {
  return (
    a.installed !== b.installed ||
    a.authenticated !== b.authenticated ||
    a.passwordResetRequired !== b.passwordResetRequired
  )
}

async function fetchBootstrap(etag?: string): Promise<{ state: BootstrapState; etag: string; notModified: boolean }> {
  const headers: Record<string, string> = {}
  if (etag) headers['If-None-Match'] = etag
  const resp = await fetch('/api/v1/bootstrap', { credentials: 'same-origin', headers })
  // Service Worker 命中缓存说明这一次没真正连上服务器（弱网 / 后端不可达）
  if (resp.headers.get('X-Flashtrip-Cache') === 'hit' || resp.headers.get('X-Flashtrip-Offline') === '1') {
    markOffline()
  } else {
    markOnline()
  }
  if (resp.status === 304) {
    return { state: bootCache?.state ?? emptyState(), etag: etag ?? '', notModified: true }
  }
  // 离线兜底（503）等异常响应必须走失败分支，绝不能被当成「未安装」
  if (!resp.ok) throw new Error(`bootstrap ${resp.status}`)
  const body = await resp.json()
  return {
    state: normalize(body?.data as Record<string, unknown> | undefined),
    etag: resp.headers.get('ETag') ?? '',
    notModified: false,
  }
}

/** 服务器不可达且无快照时的状态；短时内复用，避免每次路由切换都等一次超时。 */
let offlineState: BootstrapState | null = null
let offlineAt = 0
const OFFLINE_RETRY_MS = 5000

function currentOfflineState(): BootstrapState {
  offlineAt = Date.now()
  offlineState = { ...emptyState(), offline: true }
  return offlineState
}

/**
 * 首屏引导：
 * - 有本地快照时立即返回（安装状态无需再探测），同时后台带 ETag 校验，变化时重跑路由守卫；
 * - 无快照时等待一次请求，响应内已包含安装 / 登录 / 改密 / 首次引导全部状态；
 * - 请求失败且无快照时返回 offline=true（不落盘、不当作未安装），由守卫送往离线页。
 */
export async function bootstrap(force = false): Promise<BootstrapState> {
  if (!force && !bootCache && offlineState && Date.now() - offlineAt < OFFLINE_RETRY_MS) {
    return offlineState
  }
  if (!force && bootCache) {
    const fresh = Date.now() - bootCache.at < BOOT_TTL_MS
    if (!fresh && !bootPending) {
      const prev = bootCache.state
      const gen = bootGeneration
      bootPending = fetchBootstrap(bootCache.etag)
        .then((r) => {
          // 登录 / 登出 / 改密会递增代次，旧请求结果必须丢弃，避免覆盖新状态
          if (gen !== bootGeneration) return bootCache?.state ?? prev
          if (r.notModified) {
            touchCache(r.etag)
            return bootCache?.state ?? prev
          }
          applyState(r.state, r.etag)
          if (stateChanged(prev, r.state) && router.currentRoute.value.matched.length) {
            const current = router.currentRoute.value
            void router.replace({ path: current.path, query: current.query, hash: current.hash })
          }
          return r.state
        })
        .catch(() => prev)
        .finally(() => {
          if (gen === bootGeneration) bootPending = null
        })
    }
    return bootCache.state
  }
  if (!force && bootPending) return bootPending
  const prev = bootCache?.state
  const gen = bootGeneration
  bootPending = fetchBootstrap(bootCache?.etag)
    .then((r) => {
      if (gen !== bootGeneration) return bootCache?.state ?? prev ?? emptyState()
      if (r.notModified) {
        touchCache(r.etag)
        return bootCache?.state ?? prev ?? emptyState()
      }
      offlineState = null
      applyState(r.state, r.etag)
      return r.state
    })
    .catch(() => {
      // 服务不可达：保留本地快照；无快照时进入离线态（绝不落安装向导）
      if (gen !== bootGeneration) return bootCache?.state ?? prev ?? emptyState()
      markOffline()
      if (bootCache) return bootCache.state
      return currentOfflineState()
    })
    .finally(() => {
      if (gen === bootGeneration) bootPending = null
    })
  return bootPending
}

/** 登录 / 登出 / 改密 / 安装完成后调用，保证守卫拿到最新状态。 */
export function clearBootstrapCache(): void {
  bootGeneration += 1
  bootCache = null
  bootPending = null
  offlineState = null
  writeStored(null)
}

router.beforeEach(async (to) => {
  // 公开页（分享行程）跳过安装守卫与登录守卫，未登录也可访问
  if (to.meta.public) return true
  const status = await bootstrap()

  // 状态未知（服务器不可达且本地无快照）：只允许停在离线页，不能假定「未安装」
  if (status.offline) {
    return to.path === '/offline'
      ? true
      : { path: '/offline', query: to.fullPath === '/' ? undefined : { next: to.fullPath } }
  }
  // 恢复在线后离开离线页，按真实状态重新分流
  if (to.path === '/offline') {
    if (!status.installed) return { path: '/install' }
    return status.authenticated ? { path: '/dashboard' } : { path: '/login' }
  }

  if (!status.installed) {
    return to.path === '/install' ? true : { path: '/install' }
  }
  // 首次登录（含自动创建的管理员）必须改密；停留在登录页弹出不可关闭的改密弹窗
  if (status.passwordResetRequired) {
    return to.path === '/login' ? true : { path: '/login', query: { reset: '1', next: to.fullPath } }
  }
  if (to.path === '/install' && !status.unlocked) {
    return { path: '/login' }
  }
  if (to.meta.standalone) return true
  if (to.path === '/login') return true
  if (!status.authenticated) {
    return { path: '/login', query: { next: to.fullPath } }
  }
  return true
})

/**
 * 网络恢复后自动离开离线页：弱网抖动时用户不需要手动刷新。
 */
if (typeof window !== 'undefined') {
  window.addEventListener('online', () => {
    if (router.currentRoute.value.path !== '/offline') return
    void bootstrap(true).then((state) => {
      if (state.offline) return
      void router.replace(
        state.installed ? (state.authenticated ? '/dashboard' : '/login') : '/install',
      )
    })
  })
}

/**
 * 首帧关键路由 chunk 预取：与引导请求并行下载，
 * 避免「等接口返回 → 才发现要下载 Dashboard chunk」的第二次串行往返。
 * 预取失败不影响路由本身（真实跳转时会再次 import）。
 */
if (typeof window !== 'undefined') {
  for (const name of ['Dashboard', 'Login']) {
    try {
      void view(name)().catch(() => {})
    } catch {
      /* 忽略预取异常 */
    }
  }
}

export default router
