<script setup lang="ts">
/** 全局 AI 悬浮入口：按钮永久固定在右下角，开合只控制独立面板节点的显隐。 */
import { defineAsyncComponent, ref } from 'vue'
import { Sparkles, X } from 'lucide-vue-next'

const AgentPanel = defineAsyncComponent(() => import('./AgentPanel.vue'))
const open = ref(false)
</script>

<template>
  <!-- 按钮位置恒定，不随面板开合变化 -->
  <button
    class="fixed right-6 z-40 flex h-12 w-12 items-center justify-center rounded-full bg-primary text-primary-foreground shadow-lg transition-transform hover:scale-105 bottom-6 [@media(max-width:768px)]:bottom-[calc(5rem+var(--safe-bottom))]"
    title="瞬旅 AI 助手"
    :aria-expanded="open"
    aria-label="开关瞬旅 AI 助手"
    @click="open = !open"
  >
    <X v-if="open" class="h-5 w-5" />
    <Sparkles v-else class="h-5 w-5" />
  </button>

  <!-- 面板作为独立兄弟节点，从右下角展开；加大尺寸更易用，移动端接近全屏但留出边距与悬浮按钮 -->
  <div
    v-if="open"
    class="agent-panel fixed right-4 bottom-20 z-40 w-[min(420px,calc(100vw-2rem))] h-[min(620px,calc(100dvh-7.5rem))] max-md:right-2 max-md:w-[calc(100vw-1rem)] max-md:h-[calc(100dvh-var(--app-header-h,0px)-5rem)] max-md:bottom-[calc(4.5rem+var(--safe-bottom,0px))]"
  >
    <AgentPanel compact @close="open = false" />
  </div>
</template>
