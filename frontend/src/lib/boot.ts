/**
 * 首屏引导的纯逻辑：状态结构、响应归一化、离线兜底与路由分流决策。
 *
 * 与 router/index.ts 拆开的原因：这里没有任何浏览器 API，可被单测直接覆盖。
 * 尤其是「服务器不可达且无本地快照」时必须进入离线页，绝不能当成未安装
 * 而跳到安装向导 —— 这类回归此前只能靠人工重放弱网场景，容易再次退化。
 */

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

export const EMPTY_ONBOARDING: OnboardingState = {
  ai_configured: false,
  ai_skipped: false,
  completed: false,
}

export function emptyBootstrapState(): BootstrapState {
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

/** 服务器不可达且无本地快照时的状态：只标记 offline，不做任何「未安装」推断。 */
export function offlineBootstrapState(): BootstrapState {
  return { ...emptyBootstrapState(), offline: true }
}

/** 把 /bootstrap 的响应体归一化为前端状态（字段缺失一律取安全默认值）。 */
export function normalizeBootstrap(data: Record<string, unknown> | undefined): BootstrapState {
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

/** 路由守卫的判定输入。 */
export interface GuardTarget {
  path: string
  fullPath: string
  standalone: boolean
  public: boolean
}

/** 返回 { path } 表示重定向；返回 null 表示放行。 */
export type GuardRedirect = { path: string; query?: Record<string, string> } | null

/**
 * 按引导状态计算本次导航的去向（纯函数，顺序即优先级）：
 *   公开页 → 离线 → 恢复在线后离开离线页 → 未安装 → 强制改密 → 登录 / 安装页 → 登录态。
 */
export function resolveGuardRedirect(state: BootstrapState, to: GuardTarget): GuardRedirect {
  if (to.public) return null

  // 状态未知（服务器不可达且本地无快照）：只允许停在离线页，不能假定「未安装」
  if (state.offline) {
    return to.path === '/offline'
      ? null
      : { path: '/offline', query: to.fullPath === '/' ? undefined : { next: to.fullPath } }
  }
  // 恢复在线后离开离线页，按真实状态重新分流
  if (to.path === '/offline') {
    if (!state.installed) return { path: '/install' }
    return { path: state.authenticated ? '/dashboard' : '/login' }
  }

  if (!state.installed) {
    return to.path === '/install' ? null : { path: '/install' }
  }
  // 首次登录（含自动创建的管理员）必须改密；停留在登录页弹出不可关闭的改密弹窗
  if (state.passwordResetRequired) {
    return to.path === '/login'
      ? null
      : { path: '/login', query: { reset: '1', next: to.fullPath } }
  }
  if (to.path === '/install' && !state.unlocked) {
    return { path: '/login' }
  }
  if (to.standalone || to.path === '/login') return null
  if (!state.authenticated) {
    return { path: '/login', query: { next: to.fullPath } }
  }
  return null
}
