<script setup lang="ts">
/**
 * 离线页：服务器不可达且本地没有安装状态快照时停在这里。
 * 之前遇到同样情况会按「未安装」处理并跳到安装向导，容易让人误以为配置被清空；
 * 现在明确提示离线，并在网络恢复后自动继续。
 */
import { onBeforeUnmount, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { Loader2, RefreshCw, WifiOff } from 'lucide-vue-next'
import Button from '@/components/ui/Button.vue'
import { bootstrap, clearBootstrapCache } from '@/router'

const route = useRoute()
const router = useRouter()
const retrying = ref(false)

function targetPath(): string {
  const next = route.query.next
  return typeof next === 'string' && next.startsWith('/') && next !== '/offline' ? next : '/dashboard'
}

async function retry() {
  if (retrying.value) return
  retrying.value = true
  try {
    clearBootstrapCache()
    const state = await bootstrap(true)
    if (state.offline) return
    await router.replace(targetPath())
  } finally {
    retrying.value = false
  }
}

function onOnline() {
  void retry()
}

onMounted(() => {
  window.addEventListener('online', onOnline)
  // 从离线页刷新时浏览器可能已恢复网络，直接再试一次
  if (navigator.onLine) void retry()
})

onBeforeUnmount(() => {
  window.removeEventListener('online', onOnline)
})
</script>

<template>
  <div class="relative flex min-h-screen items-center justify-center overflow-hidden px-4 py-10 text-foreground">
    <div class="pointer-events-none absolute inset-0 -z-10">
      <div class="blob -left-24 -top-24 h-80 w-80 bg-primary/25"></div>
      <div class="blob -right-20 top-1/3 h-96 w-96 bg-teal-300/20"></div>
    </div>

    <div class="w-full max-w-md text-center">
      <div class="mx-auto mb-5 flex h-14 w-14 items-center justify-center rounded-2xl border border-border/60 bg-card pop-shadow">
        <WifiOff class="h-6 w-6 text-muted-foreground" />
      </div>
      <h1 class="text-lg font-semibold tracking-tight">当前处于离线状态</h1>
      <p class="mt-2 text-sm leading-relaxed text-muted-foreground">
        暂时无法连接瞬旅服务器，也无法读取本地缓存的登录状态。
        已打开过的页面仍可离线浏览，恢复网络后会自动继续。
      </p>

      <div class="mt-6 flex items-center justify-center gap-2">
        <Button size="sm" :disabled="retrying" @click="retry">
          <Loader2 v-if="retrying" class="h-3.5 w-3.5 animate-spin" />
          <RefreshCw v-else class="h-3.5 w-3.5" />
          {{ retrying ? '正在重试…' : '重新连接' }}
        </Button>
      </div>

      <p class="mt-5 text-[11px] leading-relaxed text-muted-foreground">
        若这是刚部署完成的新实例，请确认容器已启动：<span class="font-mono">docker logs flashtrip</span>。
      </p>
    </div>
  </div>
</template>
