<script setup lang="ts">
/**
 * 首次访问 AI 连接配置弹窗：接口地址 / 密钥 / 模型（模型名来自 /models 探测或手填）。
 * 不可通过 ESC / 遮罩关闭，但提供明确的「稍后配置」入口；保存后密钥加密落盘、不回显。
 */
import { computed, ref, watch } from 'vue'
import { Bot, CheckCircle2, Loader2 } from 'lucide-vue-next'
import { ApiError } from '@/lib/api'
import Button from '@/components/ui/Button.vue'
import Dialog from '@/components/ui/Dialog.vue'
import Input from '@/components/ui/Input.vue'
import Select from '@/components/ui/Select.vue'
import Badge from '@/components/ui/Badge.vue'
import { AI_PRESETS, useConfigStore } from '@/stores/config'
import { useOnboardingStore } from '@/stores/onboarding'

const onboarding = useOnboardingStore()
const cfg = useConfigStore()

const preset = ref(AI_PRESETS[0].id)
const baseUrl = ref(AI_PRESETS[0].base_url)
const apiKey = ref('')
const model = ref('')
const models = ref<string[]>([])
const testing = ref(false)
const saving = ref(false)
const skipping = ref(false)
const error = ref('')

const presetOptions = AI_PRESETS.map((p) => ({ value: p.id, label: p.label }))
const modelOptions = computed(() => models.value.map((m) => ({ value: m, label: m })))
const canSave = computed(() => baseUrl.value.trim().length > 0 && !saving.value)

watch(preset, (id) => {
  const found = AI_PRESETS.find((p) => p.id === id)
  if (found) baseUrl.value = found.base_url
  models.value = []
  model.value = ''
  error.value = ''
})

function messageOf(e: unknown): string {
  return e instanceof ApiError ? e.message : (e as Error)?.message || '操作失败，请重试'
}

async function testConnection() {
  if (!baseUrl.value.trim()) {
    error.value = '请先填写接口地址'
    return
  }
  testing.value = true
  error.value = ''
  try {
    const result = await cfg.testAi({ base_url: baseUrl.value.trim(), api_key: apiKey.value })
    models.value = result.models ?? []
    if (!model.value && models.value.length) model.value = models.value[0]
  } catch (e) {
    error.value = messageOf(e)
  } finally {
    testing.value = false
  }
}

async function save() {
  if (!canSave.value) return
  saving.value = true
  error.value = ''
  try {
    await onboarding.saveAi({
      providers: [
        {
          id: preset.value,
          base_url: baseUrl.value.trim(),
          api_key: apiKey.value,
          model: model.value.trim(),
          enabled: true,
          priority: 0,
          timeout_s: 60,
          supports_stream: true,
        },
      ],
      ai_tools_enabled: true,
    })
  } catch (e) {
    error.value = messageOf(e)
  } finally {
    saving.value = false
  }
}

async function skipNow() {
  skipping.value = true
  error.value = ''
  try {
    await onboarding.skip()
  } catch (e) {
    error.value = messageOf(e)
  } finally {
    skipping.value = false
  }
}
</script>

<template>
  <Dialog
    v-model="onboarding.visible"
    :closable="false"
    title="配置 AI 连接"
    description="首次使用需要接入一个兼容 OpenAI 协议的模型服务。密钥加密存储、不回显；也可以稍后在「设置 → 人工智能」补配。"
    width="max-w-lg"
  >
    <div class="space-y-4">
      <div class="flex items-start gap-2 rounded-lg border border-border bg-muted/50 p-3 text-xs leading-relaxed text-muted-foreground">
        <Bot class="mt-0.5 h-4 w-4 shrink-0" />
        <span>支持 DeepSeek / 通义千问 / Kimi / MiMo / OpenAI 以及任意 OpenAI 兼容端点。模型名由模型清单动态探测，不预设型号。</span>
      </div>

      <div class="space-y-1.5">
        <label class="text-xs font-medium">供应商预设</label>
        <Select v-model="preset" :options="presetOptions" />
      </div>
      <div class="space-y-1.5">
        <label class="text-xs font-medium">接口地址</label>
        <Input v-model="baseUrl" placeholder="https://.../v1" />
      </div>
      <div class="space-y-1.5">
        <label class="text-xs font-medium">密钥</label>
        <Input v-model="apiKey" type="password" placeholder="服务商提供的 API Key" autocomplete="new-password" />
      </div>

      <div class="flex items-end gap-2">
        <div class="flex-1 space-y-1.5">
          <label class="text-xs font-medium">模型</label>
          <Select v-model="model" :options="modelOptions" :disabled="!modelOptions.length" />
        </div>
        <Button variant="outline" :disabled="testing" @click="testConnection">
          <Loader2 v-if="testing" class="h-3.5 w-3.5 animate-spin" />
          {{ testing ? '探测中…' : '测试连接' }}
        </Button>
      </div>
      <div class="space-y-1.5">
        <label class="text-xs font-medium">或手动填写模型名</label>
        <Input v-model="model" placeholder="例如服务商控制台给出的模型标识" />
      </div>

      <div v-if="models.length" class="inline-flex items-center gap-1.5 text-xs text-primary">
        <CheckCircle2 class="h-3.5 w-3.5" /> 连接成功
        <Badge variant="outline">{{ models.length }} 个模型</Badge>
      </div>
      <div v-if="error" class="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-xs text-destructive">
        {{ error }}
      </div>
    </div>

    <template #footer>
      <Button variant="ghost" :disabled="skipping || saving" @click="skipNow">
        {{ skipping ? '跳过后台处理…' : '稍后配置' }}
      </Button>
      <Button :disabled="!canSave" @click="save">
        <Loader2 v-if="saving" class="h-3.5 w-3.5 animate-spin" />
        {{ saving ? '保存中…' : '保存并完成' }}
      </Button>
    </template>
  </Dialog>
</template>
