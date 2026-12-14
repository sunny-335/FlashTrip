<script setup lang="ts">
/**
 * 登录页（standalone）：成功后按 ?next 跳转。
 * 自动创建的管理员或受邀成员 must_set_password=true 时，首次登录强制弹出
 * 不可关闭的改密弹窗（cookie 会话仍在，刷新后依旧弹出），完成后换发正式业务令牌。
 */
import { onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { KeyRound, Loader2 } from 'lucide-vue-next'
import { ApiError } from '@/lib/api'
import Button from '@/components/ui/Button.vue'
import Dialog from '@/components/ui/Dialog.vue'
import Input from '@/components/ui/Input.vue'
import PasswordStrength from '@/components/settings/PasswordStrength.vue'
import { bootstrap, clearBootstrapCache } from '@/router'
import { useAuthStore } from '@/stores/auth'

interface StrengthInfo { valid: boolean; hints: string[] }

const auth = useAuthStore()
const route = useRoute()
const router = useRouter()

const username = ref('')
const password = ref('')
const newPassword = ref('')
const confirmPassword = ref('')
const strength = ref<StrengthInfo | null>(null)
const error = ref('')
const resetError = ref('')
const loading = ref(false)
const resetting = ref(false)
const resetOpen = ref(false)

const title = '登录瞬旅'
const subtitle = '使用部署日志中给出的管理员账号登录'

function messageOf(e: unknown): string {
  return e instanceof ApiError ? e.message : (e as Error)?.message || '操作失败，请重试'
}

function goNext() {
  const q = route.query.next
  const target = typeof q === 'string' && q.startsWith('/') && !q.startsWith('//') ? q : '/dashboard'
  void router.replace(target)
}

onMounted(async () => {
  // 已登录但需改密：直接弹出强制改密弹窗（刷新或直接访问登录页都不会绕过）
  try {
    const state = await bootstrap()
    if (state.passwordResetRequired) resetOpen.value = true
  } catch {
    // 引导失败不阻断登录表单
  }
})

async function onLogin() {
  if (!username.value.trim() || !password.value) {
    error.value = '请输入用户名和密码'
    return
  }
  loading.value = true
  error.value = ''
  try {
    const u = await auth.login(username.value.trim(), password.value)
    if (u.must_set_password) {
      resetOpen.value = true
      return
    }
    goNext()
  } catch (e) {
    error.value = messageOf(e)
  } finally {
    loading.value = false
  }
}

async function onSetPassword() {
  if (newPassword.value.length < 8 || newPassword.value.length > 32) {
    resetError.value = '密码长度需为 8–32 位'
    return
  }
  if (newPassword.value !== confirmPassword.value) {
    resetError.value = '两次输入的密码不一致'
    return
  }
  if (strength.value && !strength.value.valid) {
    resetError.value = '密码强度未达到要求：' + (strength.value.hints?.join('；') || '请增加字符种类并避免连续或重复字符')
    return
  }
  resetting.value = true
  resetError.value = ''
  try {
    await auth.setPassword(newPassword.value)
    clearBootstrapCache()
    resetOpen.value = false
    goNext()
  } catch (e) {
    resetError.value = messageOf(e)
  } finally {
    resetting.value = false
  }
}
</script>


<template>
  <div class="relative flex min-h-screen items-center justify-center overflow-hidden px-4 py-10 text-foreground">
    <!-- 装饰背景光斑 -->
    <div class="pointer-events-none absolute inset-0 -z-10">
      <div class="blob -left-24 -top-24 h-80 w-80 bg-primary/30"></div>
      <div class="blob -right-20 top-1/3 h-96 w-96 bg-teal-300/25"></div>
      <div class="blob bottom-0 left-1/3 h-72 w-72 bg-emerald-300/20"></div>
    </div>

    <div class="grid w-full max-w-4xl grid-cols-1 gap-8 lg:grid-cols-2 lg:items-center">
      <!-- 品牌介绍：桌面端展示 -->
      <div class="hidden flex-col gap-6 lg:flex">
        <div class="flex items-center gap-3">
          <span class="flex h-12 w-12 items-center justify-center rounded-2xl cover-gradient text-xl font-bold text-primary-foreground pop-shadow">瞬</span>
          <div>
            <div class="text-xl font-bold tracking-tight">瞬旅 FlashTrip</div>
            <div class="text-sm text-muted-foreground">AI 驱动的旅行规划与同行协作</div>
          </div>
        </div>
        <h1 class="text-4xl font-bold leading-tight tracking-tight">
          把下一次旅行，<br /><span class="text-gradient">交给瞬旅</span>
        </h1>
        <p class="max-w-sm text-sm leading-relaxed text-muted-foreground">
          智能行程编排、足迹地图、同行人实时协作与记忆沉淀——一个更懂你的旅行工作台。
        </p>
        <ul class="space-y-2.5 text-sm text-muted-foreground">
          <li class="flex items-center gap-2.5"><span class="h-1.5 w-1.5 rounded-full bg-primary"></span>AI 一键生成可编辑行程</li>
          <li class="flex items-center gap-2.5"><span class="h-1.5 w-1.5 rounded-full bg-primary"></span>地图规划 · 预算 · 装箱清单</li>
          <li class="flex items-center gap-2.5"><span class="h-1.5 w-1.5 rounded-full bg-primary"></span>多人协作 · 分享与足迹</li>
        </ul>
      </div>

      <!-- 表单卡片 -->
      <div class="mx-auto w-full max-w-md">
        <!-- 移动端品牌 -->
        <div class="mb-6 flex items-center justify-center gap-2.5 lg:hidden">
          <span class="flex h-10 w-10 items-center justify-center rounded-xl cover-gradient text-base font-bold text-primary-foreground">瞬</span>
          <span class="text-lg font-semibold tracking-tight">瞬旅 FlashTrip</span>
        </div>

        <div class="glass-panel rounded-2xl border border-border/50 p-7 shadow-xl">
          <div class="mb-1.5 flex items-center gap-2">
            <KeyRound class="h-4 w-4 text-primary" />
            <h2 class="text-base font-semibold">{{ title }}</h2>
          </div>
          <p class="mb-5 text-xs text-muted-foreground">{{ subtitle }}</p>

          <form class="space-y-3.5" @submit.prevent="onLogin">
            <div class="space-y-1.5">
              <label class="text-xs font-medium">用户名</label>
              <Input v-model="username" placeholder="请输入用户名" autocomplete="username" />
            </div>
            <div class="space-y-1.5">
              <label class="text-xs font-medium">密码</label>
              <Input v-model="password" type="password" placeholder="请输入密码" autocomplete="current-password" />
            </div>
            <Button type="submit" class="w-full" :disabled="loading">
              <Loader2 v-if="loading" class="h-3.5 w-3.5 animate-spin" />
              {{ loading ? '登录中…' : '登录' }}
            </Button>
          </form>

          <div v-if="error" class="mt-4 rounded-xl border border-destructive/40 bg-destructive/5 p-2.5 text-xs text-destructive">
            {{ error }}
          </div>
        </div>
        <p class="mt-4 text-center text-[11px] text-muted-foreground">
          首次登录会强制修改初始密码；登录状态由浏览器安全会话保存。
        </p>
      </div>
    </div>

    <!-- 强制改密弹窗：不可关闭，避免绕过首次改密 -->
    <Dialog
      v-model="resetOpen"
      :closable="false"
      title="首次登录·请修改初始密码"
      description="为保障账号安全，必须修改部署日志中给出的初始密码后才能进入应用。"
      width="max-w-md"
    >
      <form class="space-y-3.5" @submit.prevent="onSetPassword">
        <div class="space-y-1.5">
          <label class="text-xs font-medium">新密码</label>
          <Input v-model="newPassword" type="password" placeholder="8–32 位" autocomplete="new-password" />
        </div>
        <div class="space-y-1.5">
          <label class="text-xs font-medium">确认新密码</label>
          <Input v-model="confirmPassword" type="password" placeholder="再次输入" autocomplete="new-password" />
        </div>
        <PasswordStrength :password="newPassword" is-admin @change="(s) => strength = s" />
        <p class="text-[11px] leading-relaxed text-muted-foreground">
          建议包含大小写字母、数字与特殊字符，避免连续或重复字符。
        </p>
        <div v-if="resetError" class="rounded-xl border border-destructive/40 bg-destructive/5 p-2.5 text-xs text-destructive">
          {{ resetError }}
        </div>
        <Button type="submit" class="w-full" :disabled="resetting">
          <Loader2 v-if="resetting" class="h-3.5 w-3.5 animate-spin" />
          {{ resetting ? '设置中…' : '设置密码并进入' }}
        </Button>
      </form>
    </Dialog>
  </div>
</template>
