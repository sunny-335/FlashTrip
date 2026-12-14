import { describe, expect, it } from 'vitest'
import {
  emptyBootstrapState,
  normalizeBootstrap,
  offlineBootstrapState,
  resolveGuardRedirect,
  type BootstrapState,
  type GuardTarget,
} from './boot'

function state(overrides: Partial<BootstrapState> = {}): BootstrapState {
  return { ...emptyBootstrapState(), installed: true, authenticated: true, ...overrides }
}

function to(path: string, overrides: Partial<GuardTarget> = {}): GuardTarget {
  return { path, fullPath: path, standalone: false, public: false, ...overrides }
}

describe('离线首屏：状态判定', () => {
  it('服务器不可达且无快照时只标记离线，不推断「未安装 / 未登录」', () => {
    const offline = offlineBootstrapState()
    expect(offline.offline).toBe(true)
    expect(offline.installed).toBe(false)
    expect(offline.version).toBe('')
    expect(offline.onboarding).toEqual({ ai_configured: false, ai_skipped: false, completed: false })
  })

  it('归一化后端响应时字段缺失一律取安全默认值', () => {
    const normalized = normalizeBootstrap({ installed: true, authenticated: true })
    expect(normalized.installed).toBe(true)
    expect(normalized.authenticated).toBe(true)
    expect(normalized.passwordResetRequired).toBe(false)
    expect(normalized.user).toBeNull()
    expect(normalized.offline).toBe(false)
  })
})

describe('路由守卫：离线时绝不落到安装向导', () => {
  const offline = offlineBootstrapState()

  it('进入任意受保护页面都先去离线页，并带上返回地址', () => {
    expect(resolveGuardRedirect(offline, to('/trips'))).toEqual({
      path: '/offline',
      query: { next: '/trips' },
    })
  })

  it('根路径进入离线页时不追加 next，避免刷新后循环', () => {
    expect(resolveGuardRedirect(offline, to('/', { fullPath: '/' }))).toEqual({
      path: '/offline',
      query: undefined,
    })
  })

  it('已经是离线页则放行，不会再次重定向', () => {
    expect(resolveGuardRedirect(offline, to('/offline'))).toBeNull()
  })

  it('离线时安装页也跳离线页：状态未知不能假定未安装', () => {
    expect(resolveGuardRedirect(offline, to('/install'))?.path).toBe('/offline')
  })
})

describe('路由守卫：恢复在线后的分流', () => {
  it('已安装且已登录：离开离线页回仪表盘', () => {
    expect(resolveGuardRedirect(state(), to('/offline'))).toEqual({ path: '/dashboard' })
  })

  it('已安装但未登录：离开离线页去登录页', () => {
    expect(resolveGuardRedirect(state({ authenticated: false }), to('/offline'))).toEqual({
      path: '/login',
    })
  })

  it('其实尚未安装：离开离线页去安装向导', () => {
    expect(resolveGuardRedirect(state({ installed: false }), to('/offline'))).toEqual({
      path: '/install',
    })
  })

  it('未安装访问业务页：去安装向导', () => {
    expect(resolveGuardRedirect(state({ installed: false }), to('/dashboard'))).toEqual({
      path: '/install',
    })
  })

  it('未登录访问业务页：去登录页并带上 next', () => {
    expect(
      resolveGuardRedirect(state({ authenticated: false }), to('/trips')),
    ).toEqual({ path: '/login', query: { next: '/trips' } })
  })

  it('首登必须改密：停在登录页并标记 reset', () => {
    expect(
      resolveGuardRedirect(state({ passwordResetRequired: true }), to('/dashboard')),
    ).toEqual({ path: '/login', query: { reset: '1', next: '/dashboard' } })
    expect(
      resolveGuardRedirect(state({ passwordResetRequired: true }), to('/login')),
    ).toBeNull()
  })

  it('公开分享页不经过任何守卫', () => {
    expect(
      resolveGuardRedirect(offlineBootstrapState(), to('/share/tok', { public: true })),
    ).toBeNull()
  })

  it('已登录进入业务页直接放行', () => {
    expect(resolveGuardRedirect(state(), to('/trips'))).toBeNull()
  })
})
