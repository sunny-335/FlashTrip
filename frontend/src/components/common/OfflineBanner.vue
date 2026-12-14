<script setup lang="ts">
/**
 * 全局离线提示条：网络不可用或接口命中 Service Worker 缓存时显示。
 * 只提示不阻断——已缓存的页面与数据仍可浏览，恢复网络后自动消失。
 */
import { WifiOff } from 'lucide-vue-next'
import { online } from '@/lib/network'

/** 弱网恢复的确定性手段：整页重新加载（引导与缓存都会重新校验）。 */
function reload(): void {
  window.location.reload()
}
</script>

<template>
  <div
    v-if="!online"
    role="status"
    aria-live="polite"
    class="pointer-events-none fixed inset-x-0 top-0 z-50 flex justify-center px-3 pt-[max(0.5rem,var(--safe-top))]"
  >
    <div class="pointer-events-auto flex items-center gap-2 rounded-full border border-border/70 bg-card/95 px-3 py-1.5 text-[11px] text-muted-foreground shadow-lg backdrop-blur">
      <WifiOff class="h-3.5 w-3.5 text-amber-500" />
      <span>当前离线 · 正在展示已缓存内容</span>
      <button class="font-medium text-primary hover:underline" @click="reload">重试</button>
    </div>
  </div>
</template>
