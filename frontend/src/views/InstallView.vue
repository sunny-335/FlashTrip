<script setup lang="ts">
/** 安装引导页（standalone）：已安装则回登录页，否则渲染七步向导。 */
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { useConfigStore } from '@/stores/config'
import InstallWizard from '@/components/wizard/InstallWizard.vue'

const cfg = useConfigStore()
const router = useRouter()
const version = ref('')
const checking = ref(true)

onMounted(async () => {
  try {
    const s = await cfg.loadStatus()
    version.value = s.version
    if (s.installed) {
      await router.replace('/login')
      return
    }
  } catch {
    // 状态探测失败不阻断向导本身；具体错误在向导内由各步显示
  } finally {
    checking.value = false
  }
})
</script>

<template>
  <div class="relative min-h-screen overflow-hidden px-4 py-10 text-foreground">
    <!-- 装饰背景光斑 -->
    <div class="pointer-events-none absolute inset-0 -z-10">
      <div class="blob -left-24 -top-24 h-80 w-80 bg-primary/30"></div>
      <div class="blob -right-20 top-1/3 h-96 w-96 bg-teal-300/25"></div>
    </div>

    <div class="mx-auto w-full max-w-2xl">
      <div class="mb-7 flex items-center gap-3">
        <span class="flex h-11 w-11 items-center justify-center rounded-2xl cover-gradient text-lg font-bold text-primary-foreground pop-shadow">瞬</span>
        <div>
          <h1 class="text-lg font-semibold leading-tight tracking-tight">瞬旅 FlashTrip</h1>
          <p class="text-xs text-muted-foreground">首次启动 · 安装向导{{ version ? ` · v${version}` : '' }}</p>
        </div>
      </div>

      <div v-if="checking" class="glass-panel rounded-2xl border border-border/50 p-10 text-center text-sm text-muted-foreground shadow-xl">
        正在检查安装状态…
      </div>
      <div v-else class="glass-panel rounded-2xl border border-border/50 p-6 shadow-xl sm:p-8">
        <InstallWizard />
      </div>
      <p class="mt-4 text-center text-[11px] text-muted-foreground">
        配置写入 /data/config.json 与数据库双份；任一步失败会回滚半成品配置。
      </p>
    </div>
  </div>
</template>
