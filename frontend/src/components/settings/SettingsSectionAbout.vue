<script setup lang="ts">
/**
 * 版本与更新：展示当前版本，点击「检查更新」对比远端最新版本；
 * 有新版本时出现「立即更新」，弹窗给出可复制的 docker 更新命令
 * （端口自动取容器监听端口，主密钥仅在以 env 方式提供时自动回填）。
 */
import { computed, onMounted, ref } from 'vue'
import { RefreshCw, Loader2, ArrowUpCircle, Copy, Check, Package, Info } from 'lucide-vue-next'
import Card from '@/components/ui/Card.vue'
import Button from '@/components/ui/Button.vue'
import Dialog from '@/components/ui/Dialog.vue'
import { api, ApiError } from '@/lib/api'
import { useToastStore } from '@/stores/toast'

interface UpdateInfo {
  current: string
  latest: string
  has_update: boolean
  source: string
  error: string
  checked_at: string
  image: string
  container_port: number
  secret_key_source: 'env' | 'config'
  commands: string
}

const toast = useToastStore()
const info = ref<UpdateInfo | null>(null)
const checking = ref(false)
const dialogOpen = ref(false)
const copiedKey = ref('')

const current = computed(() => info.value?.current || '')
const latest = computed(() => info.value?.latest || '')
const hasUpdate = computed(() => Boolean(info.value?.has_update))
const checkedText = computed(() => {
  const at = info.value?.checked_at
  if (!at) return ''
  const d = new Date(at)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString()
})

async function copy(text: string, key: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text)
    copiedKey.value = key
    window.setTimeout(() => { if (copiedKey.value === key) copiedKey.value = '' }, 1800)
  } catch {
    toast.error('复制失败，请手动选中命令复制')
  }
}

async function check(force = false): Promise<void> {
  checking.value = true
  try {
    info.value = await api.get<UpdateInfo>(`/settings/update-check${force ? '?force=true' : ''}`)
    if (info.value.error) toast.error(`远端暂时无法访问：${info.value.error}`)
    else if (!info.value.has_update) toast.success('已是最新版本')
  } catch (e) {
    toast.error(e instanceof ApiError ? e.message : '检查更新失败，请稍后重试')
  } finally {
    checking.value = false
  }
}

onMounted(() => { void check(false) })
</script>

<template>
  <Card class="space-y-3">
    <div>
      <h2 class="flex items-center gap-2 text-sm font-semibold text-foreground">
        <Package class="h-4 w-4 text-primary" /> 版本与更新
      </h2>
      <p class="mt-1 text-xs leading-relaxed text-muted-foreground">
        对比官方镜像的最新发布版本。更新需要在服务器上手动执行命令，数据卷 <code class="rounded bg-muted px-1">flashtrip-data</code> 会保留。
      </p>
    </div>

    <div class="flex flex-wrap items-center gap-2 rounded-xl border border-border bg-muted/40 px-3 py-2.5">
      <span class="text-xs text-muted-foreground">当前版本</span>
      <span class="font-mono text-sm font-semibold">v{{ current || '—' }}</span>
      <span v-if="latest" class="text-xs text-muted-foreground">
        · 最新 <span class="font-mono">v{{ latest }}</span>
      </span>
      <span v-if="checkedText" class="text-[11px] text-muted-foreground">· 检查于 {{ checkedText }}</span>
      <div class="ml-auto flex items-center gap-1.5">
        <Button variant="outline" size="sm" :disabled="checking" @click="check(true)">
          <Loader2 v-if="checking" class="h-3.5 w-3.5 animate-spin" />
          <RefreshCw v-else class="h-3.5 w-3.5" />
          {{ checking ? '检查中…' : '检查更新' }}
        </Button>
        <Button v-if="hasUpdate" size="sm" @click="dialogOpen = true">
          <ArrowUpCircle class="h-3.5 w-3.5" /> 立即更新
        </Button>
      </div>
    </div>

    <p v-if="info?.error" class="rounded-md border border-amber-300/60 bg-amber-50/60 px-2.5 py-2 text-xs text-amber-800 dark:border-amber-500/40 dark:bg-amber-500/10 dark:text-amber-200">
      暂时无法从远端获取版本信息（{{ info.error }}）。不影响正常使用，可稍后再试。
    </p>
    <p v-else-if="info && !hasUpdate" class="text-[11px] text-muted-foreground">
      当前已是最新版本。
    </p>

    <p class="flex items-start gap-1.5 text-[11px] leading-relaxed text-muted-foreground">
      <Info class="mt-0.5 h-3 w-3 shrink-0" />
      镜像地址：<code class="break-all rounded bg-muted px-1">{{ info?.image || 'ghcr.io/sunny-335/flashtrip' }}</code>
    </p>
  </Card>

  <Dialog
    v-model="dialogOpen"
    title="更新到最新版本"
    :description="`当前 v${current} → 最新 v${latest}`"
    width="max-w-2xl"
  >
    <div class="space-y-3">
      <ol class="list-decimal space-y-1 pl-5 text-xs leading-relaxed text-muted-foreground">
        <li>在服务器终端依次执行下面三组命令（命令已按当前部署自动填好端口与密钥）。</li>
        <li>数据保存在 <code class="rounded bg-muted px-1">flashtrip-data</code> 卷中，删除容器不会丢数据。</li>
        <li>执行完成后刷新页面即可使用新版本。</li>
      </ol>

      <div class="relative">
        <pre class="max-h-72 overflow-auto rounded-xl border border-border bg-muted/50 p-3 pr-12 font-mono text-[11px] leading-relaxed text-foreground">{{ info?.commands }}</pre>
        <button
          class="absolute right-2 top-2 rounded-lg border border-border bg-card p-1.5 text-muted-foreground transition-colors hover:text-primary"
          title="复制命令"
          @click="copy(info?.commands || '', 'all')"
        >
          <Check v-if="copiedKey === 'all'" class="h-3.5 w-3.5 text-primary" />
          <Copy v-else class="h-3.5 w-3.5" />
        </button>
      </div>

      <p class="rounded-md border border-border bg-muted/40 px-2.5 py-2 text-[11px] leading-relaxed text-muted-foreground">
        <template v-if="info?.secret_key_source === 'env'">
          主密钥已按当前环境变量自动填入；该命令包含敏感信息，请勿分享给他人。
        </template>
        <template v-else>
          主密钥已保存在数据卷的 config.json 中，因此命令无需重复传入；如需固定环境变量，可自行追加
          <code class="rounded bg-muted px-1">-e FLASHTRIP_SECRET_KEY=...</code>。
        </template>
        如果之前用反向代理（如 1Panel）把宿主机其他端口映射到容器 {{ info?.container_port || 8000 }}，请把
        <code class="rounded bg-muted px-1">-p</code> 前面的数字改回原来的宿主机端口，否则会出现 502。
      </p>
    </div>

    <template #footer>
      <Button variant="outline" size="sm" @click="dialogOpen = false">关闭</Button>
      <Button size="sm" @click="copy(info?.commands || '', 'all')">
        <Check v-if="copiedKey === 'all'" class="h-3.5 w-3.5" />
        <Copy v-else class="h-3.5 w-3.5" />
        {{ copiedKey === 'all' ? '已复制' : '复制全部命令' }}
      </Button>
    </template>
  </Dialog>
</template>
