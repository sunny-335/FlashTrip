<script setup lang="ts">
/**
 * 应用外壳：首帧导航与安装状态未确认前只渲染启动骨架，
 * 既避免首次部署时先闪出仪表盘框架再被重定向，也避免正文区域长时间空白。
 * 骨架样式定义在 index.html（JS 执行前即可生效），此处复用同一套 boot-* 类。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import AppShell from '@/components/layout/AppShell.vue'
import ToastHost from '@/components/common/ToastHost.vue'
import OfflineBanner from '@/components/common/OfflineBanner.vue'
import AiOnboardingDialog from '@/components/onboarding/AiOnboardingDialog.vue'
import { bootstrap, onBootstrapChange, type BootstrapState } from '@/router'
import { useOnboardingStore } from '@/stores/onboarding'

const route = useRoute()
const onboarding = useOnboardingStore()
const standalone = computed(() => Boolean(route.meta.standalone))
const bootState = ref<BootstrapState | null>(null)
const booted = ref(false)
/** 引导完成且首帧路由已解析，才渲染真正页面。 */
const ready = computed(() => booted.value && Boolean(route.name))

let unsubscribe: (() => void) | null = null

onMounted(async () => {
  // 有本地快照时立即返回；无快照时与路由守卫共用同一份引导请求
  bootState.value = await bootstrap()
  onboarding.syncFromBootstrap(bootState.value)
  // 后台 ETag 校验或登录态变化时，同步首次引导弹窗状态
  unsubscribe = onBootstrapChange((state) => {
    bootState.value = state
    onboarding.syncFromBootstrap(state)
  })
  booted.value = true
})

onBeforeUnmount(() => {
  unsubscribe?.()
})
</script>

<template>
  <div v-if="!ready" class="boot-app">
    <header class="boot-bar">
      <img class="boot-logo" src="/logo.svg" alt="" width="28" height="28" decoding="async" />
      <span class="boot-brand">瞬旅</span>
    </header>
    <main class="boot-main">
      <div class="boot-line" style="width: 8rem; height: 1.5rem"></div>
      <div class="boot-line" style="width: 12rem"></div>
      <div class="boot-cards">
        <div v-for="i in 5" :key="i" class="boot-card"></div>
      </div>
      <div class="boot-panels">
        <div class="boot-panel"></div>
        <div class="boot-panel small"></div>
      </div>
      <p class="boot-tip">正在加载…</p>
    </main>
  </div>
  <template v-else>
    <AppShell v-if="!standalone">
      <RouterView />
    </AppShell>
    <RouterView v-else />
    <!-- 首次访问 AI 连接配置：配置完成前可用「稍后配置」明确跳过 -->
    <AiOnboardingDialog v-if="!standalone" />
  </template>
  <ToastHost />
  <!-- 离线 / 弱网提示：不阻断已缓存内容的浏览 -->
  <OfflineBanner />
</template>
