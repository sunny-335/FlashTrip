/** 首次引导状态：AI 连接配置弹窗的显隐与保存 / 跳过。 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import { api } from '@/lib/api'
import { bootstrap, type BootstrapState, type OnboardingState } from '@/router'

export interface AiOnboardingIn {
  providers: {
    id: string
    base_url: string
    api_key: string
    model: string
    enabled: boolean
    priority: number
    timeout_s: number
    supports_stream: boolean
  }[]
  ai_tools_enabled?: boolean
}

const EMPTY: OnboardingState = { ai_configured: false, ai_skipped: false, completed: false }

export const useOnboardingStore = defineStore('onboarding', () => {
  const visible = ref(false)
  const state = ref<OnboardingState>({ ...EMPTY })

  /** 由引导结果驱动：仅已登录的 owner/admin 在未配置且未跳过时弹出。 */
  function syncFromBootstrap(boot: BootstrapState): void {
    state.value = boot.onboarding ?? { ...EMPTY }
    const role = boot.user?.role ?? ''
    visible.value =
      boot.authenticated &&
      (role === 'owner' || role === 'admin') &&
      !boot.onboarding.completed &&
      !boot.onboarding.ai_configured &&
      !boot.onboarding.ai_skipped
  }

  async function saveAi(payload: AiOnboardingIn): Promise<OnboardingState> {
    state.value = await api.post<OnboardingState>('/onboarding/ai', payload)
    visible.value = false
    // 刷新引导缓存，后续路由守卫拿到最新 onboarding 状态
    void bootstrap(true)
    return state.value
  }

  async function skip(): Promise<OnboardingState> {
    state.value = await api.post<OnboardingState>('/onboarding/skip', { reason: 'later' })
    visible.value = false
    void bootstrap(true)
    return state.value
  }

  return { visible, state, syncFromBootstrap, saveAi, skip }
})
