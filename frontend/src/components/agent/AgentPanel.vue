<script setup lang="ts">
/** 完整对话面板：会话列表 / 新建、/ai/models 动态模型选择、流式缓冲、停止生成、
 *  写工具二次确认，以及 GET /ai/tools 的全站可用操作清单（中文标签）。
 */
import { computed, nextTick, onMounted, ref } from 'vue'
import { Sparkles, Send, Square, RotateCcw, X, Bot, Plus, Wrench, ChevronDown, Maximize2, Minimize2, Pencil, Trash2, TrainFront, Baby, WalletCards, ListChecks, Loader2, Paperclip } from 'lucide-vue-next'
import { api, ApiError } from '@/lib/api'
import Button from '@/components/ui/Button.vue'
import Badge from '@/components/ui/Badge.vue'
import MessageBubble from './MessageBubble.vue'
import { useAgentContext } from '@/composables/useAgentContext'
import { useAgentStore, toolLabel, type AgentAttachment, type ToolCall } from '@/stores/agent'

const props = withDefaults(defineProps<{ title?: string; compact?: boolean }>(), {
  title: '瞬旅 AI', compact: false,
})
const emit = defineEmits<{ close: [] }>()

const agent = useAgentStore()
const { context } = useAgentContext()
const input = ref('')
const scroller = ref<HTMLElement | null>(null)

const conversationChoice = ref('')
const selectedProvider = ref('')
const selectedModel = ref('')
const loadingModels = ref(false)
const configError = ref('')

interface AiProvider { id: string; label: string; model: string; enabled: boolean; hasKey: boolean }
interface AiModel { id: string; ownedBy?: string }
interface ToolItem { name: string; description: string; write: boolean; permission: string | null; enabled: boolean; group?: string; destructive?: boolean }
interface ToolsConfig {
  enabled: boolean
  requiresConfirmation: boolean
  groups?: string[]
  readTools: string[]
  writeTools: string[]
  tools: ToolItem[]
}

const providers = ref<AiProvider[]>([])
const modelOptions = ref<AiModel[]>([])
const tools = ref<ToolsConfig | null>(null)
const toolsOpen = ref(false)
const fullscreen = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const uploading = ref(false)

async function renameSelected() {
  const id = agent.conversationId
  const current = agent.conversations.find((item) => item.id === id)
  if (!id || !current) return
  const title = window.prompt('输入新的会话标题', current.title || '')
  if (!title?.trim()) return
  try { await agent.renameConversation(id, title.trim()) } catch (e) { configError.value = (e as Error).message }
}

async function deleteSelected() {
  const id = agent.conversationId
  if (!id || !window.confirm('确定删除当前会话及其历史记录吗？')) return
  try { await agent.deleteConversation(id); conversationChoice.value = '' } catch (e) { configError.value = (e as Error).message }
}

const usableProviders = computed(() => providers.value.filter((p) => p.enabled && p.hasKey))

/** 页面范围标签统一中文，避免把路由标识当作可见文案。 */
const TAB_LABELS: Record<string, string> = {
  'trip-plan': '行程规划', 'trip-bookings': '预定', 'trip-transports': '交通',
  'trip-expenses': '费用', 'trip-packing': '物品', 'trip-moments': '瞬间', 'trip-collab': '协作',
  dashboard: '仪表盘', footprints: '足迹', memories: '记忆', trips: '行程', settings: '设置',
}
const scopeLabel = computed(() => {
  switch (context.value.scope) {
    case 'plan': return '行程规划'
    case 'trip': return TAB_LABELS[context.value.tab] ?? '行程'
    default: return '全局'
  }
})

const composing = ref(false)
const quickScenes = [
  {
    title: '周末高铁游', description: '两天一夜，少折返', icon: TrainFront,
    prompt: '帮我规划一个周末高铁往返的两天一夜行程。优先结合当前行程；缺少出发地或目的地时先简要问我。每天安排 2～3 个重点，按地理区域减少折返，车次与票价只提示我去铁路 12306 核实。',
  },
  {
    title: '亲子轻松行', description: '节奏舒缓，留足休息', icon: Baby,
    prompt: '请基于当前行程给出亲子轻松游方案：减少早起和连续步行，安排午休、用餐与室内雨天备选，列出需要提前预约和核实开放时间的项目。先给建议，不要直接修改行程。',
  },
  {
    title: '预算优化', description: '核对开销，找出节省空间', icon: WalletCards,
    prompt: '读取当前行程的费用和预算，按住宿、餐饮、交通、门票等分类分析开销。区分已记录金额与估算，给出不影响核心体验的节省建议和需要补充的预算。',
  },
  {
    title: '整理现有行程', description: '检查冲突，优化每日顺序', icon: ListChecks,
    prompt: '读取当前行程日、已有安排和交通，检查日期遗漏、时间冲突与同城折返。按每天 2～3 个主要点位给出更合理的游览顺序和交通衔接；先展示调整建议，未经我确认不要写入。',
  },
]

const streamingLabel = computed(() => {
  const calls = agent.messages.flatMap((message) => message.toolCalls ?? [])
  if (calls.some((call) => call.status === 'running')) return '正在查询行程与实时资料…'
  const latest = agent.messages[agent.messages.length - 1]
  return latest?.role === 'assistant' && latest.content ? '正在生成旅行建议…' : '正在理解你的需求…'
})

async function scrollToBottom() {
  await nextTick()
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
}

async function loadProviders() {
  try { providers.value = await api.get<AiProvider[]>('/ai/providers') } catch { providers.value = [] }
}

async function loadTools() {
  try { tools.value = await api.get<ToolsConfig>('/ai/tools') } catch { tools.value = null }
}

/** 模型名来自运行时 /ai/models 探测，绝不硬编码。 */
async function onProviderChange() {
  modelOptions.value = []
  selectedModel.value = ''
  configError.value = ''
  agent.setModel(selectedProvider.value, '')
  if (!selectedProvider.value) return
  loadingModels.value = true
  try {
    modelOptions.value = await api.get<AiModel[]>(`/ai/models?provider=${encodeURIComponent(selectedProvider.value)}`)
    if (!modelOptions.value.length) configError.value = '该供应商暂未返回可用模型'
  } catch (e) {
    configError.value = e instanceof ApiError ? e.message : '模型列表读取失败，请稍后重试'
  } finally {
    loadingModels.value = false
  }
}

function onModelChange() {
  agent.setModel(selectedProvider.value, selectedModel.value)
}

async function onConversationChange() {
  if (conversationChoice.value) await agent.openConversation(conversationChoice.value)
  else agent.newConversation()
  await scrollToBottom()
}

async function newChat() {
  conversationChoice.value = ''
  agent.newConversation()
  await agent.loadConversations()
  await scrollToBottom()
}

function send() {
  const text = input.value.trim()
  if (!text || agent.streaming) return
  input.value = ''
  agent.send(text, context.value)
  void scrollToBottom()
}

/** 上传图片给当前行程：成功后把 attachment id 交给 store，随本轮消息注入后端工具上下文；
 *  AI 可用 create_moment 的 media 直接引用，无需在对话里传输二进制。 */
async function onPickFiles(event: Event) {
  const target = event.target as HTMLInputElement
  const files = Array.from(target.files ?? [])
  target.value = ''
  if (!files.length) return
  const tripId = String(context.value.trip_id || '')
  if (!tripId) {
    configError.value = '请先打开一个行程，再上传图片'
    return
  }
  uploading.value = true
  configError.value = ''
  try {
    for (const file of files.slice(0, 3)) {
      if (!file.type.startsWith('image/')) {
        configError.value = '仅支持上传图片（png/jpeg/webp/gif）'
        continue
      }
      const form = new FormData()
      form.append('file', file)
      form.append('trip_id', tripId)
      form.append('kind', 'moment')
      const row = await api.upload<AgentAttachment>('/uploads', form)
      agent.addAttachment({ id: row.id, filename: row.filename, mime: row.mime, size: row.size })
    }
  } catch (e) {
    configError.value = e instanceof ApiError ? e.message : '图片上传失败，请稍后重试'
  } finally {
    uploading.value = false
  }
}

function sendQuick(prompt: string) {
  if (agent.streaming) return
  input.value = prompt
  send()
}

function onInputKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || composing.value || event.isComposing) return
  event.preventDefault()
  send()
}

/** 单卡确认：把该调用交给 store，以 confirmToolCalls 回传后端执行。 */
function confirm(call: ToolCall) {
  agent.confirm([call], context.value)
  void scrollToBottom()
}
function confirmAll() {
  if (!agent.pendingCalls.length) return
  agent.confirm([...agent.pendingCalls], context.value)
  void scrollToBottom()
}
function cancel(call: ToolCall) {
  agent.cancel([call])
}

onMounted(() => {
  void agent.loadConversations()
  void loadProviders()
  void loadTools()
})
</script>

<template>
  <div class="agent-surface flex flex-col overflow-hidden rounded-2xl border border-primary/15 bg-card/95 shadow-2xl backdrop-blur-xl"
       :class="fullscreen ? 'fixed inset-3 z-50 h-[calc(100dvh-1.5rem)] w-[calc(100vw-1.5rem)] rounded-2xl' : compact ? 'h-full w-full' : 'h-[620px] w-[420px]'">
    <!-- 标题栏 -->
    <div class="flex items-center justify-between border-b border-border/80 bg-gradient-to-r from-primary/[0.09] via-card/80 to-transparent px-4 py-3">
      <div class="flex items-center gap-2 text-sm font-semibold">
        <span class="flex h-7 w-7 items-center justify-center rounded-lg cover-gradient text-primary-foreground shadow-sm"><Sparkles class="h-4 w-4" /></span>
        {{ props.title }}
        <span class="rounded-full border border-primary/15 bg-primary/[0.07] px-2 py-0.5 text-[10px] font-normal text-primary">{{ scopeLabel }}</span>
      </div>
      <div class="flex items-center gap-1">
        <button class="rounded-md p-1 text-muted-foreground hover:bg-muted" :title="fullscreen ? '退出全屏' : '全屏'" @click="fullscreen = !fullscreen">
          <Minimize2 v-if="fullscreen" class="h-3.5 w-3.5" /><Maximize2 v-else class="h-3.5 w-3.5" />
        </button>
        <button class="rounded-md p-1 text-muted-foreground hover:bg-muted" title="刷新会话列表" @click="agent.loadConversations()">
          <RotateCcw class="h-3.5 w-3.5" />
        </button>
        <button class="rounded-md p-1 text-muted-foreground hover:bg-muted" title="关闭" @click="emit('close')">
          <X class="h-4 w-4" />
        </button>
      </div>
    </div>

    <!-- 会话 / 模型 / 操作工具条 -->
    <div class="flex flex-wrap items-center gap-1.5 border-b border-border/80 bg-card/80 px-3 py-2 text-[11px]">
      <select
        v-model="conversationChoice"
        class="h-7 min-w-0 flex-1 rounded-md border border-input bg-background px-1.5 text-foreground outline-none focus-visible:ring-1 focus-visible:ring-ring"
        title="切换会话"
        @change="onConversationChange"
      >
        <option value="">当前对话</option>
        <option v-for="c in agent.conversations" :key="c.id" :value="c.id">{{ c.title || '未命名会话' }}</option>
      </select>
      <button class="inline-flex h-7 items-center gap-0.5 rounded-md border border-border px-2 text-muted-foreground hover:bg-muted" title="新建会话" @click="newChat">
        <Plus class="h-3 w-3" /> 新建
      </button>
      <button v-if="agent.conversationId" class="inline-flex h-7 items-center gap-0.5 rounded-md border border-border px-2 text-muted-foreground hover:bg-muted" title="重命名当前会话" @click="renameSelected"><Pencil class="h-3 w-3" /></button>
      <button v-if="agent.conversationId" class="inline-flex h-7 items-center gap-0.5 rounded-md border border-border px-2 text-destructive hover:bg-destructive/10" title="删除当前会话" @click="deleteSelected"><Trash2 class="h-3 w-3" /></button>
      <select
        v-model="selectedProvider"
        class="h-7 min-w-0 flex-1 rounded-md border border-input bg-background px-1.5 text-foreground outline-none focus-visible:ring-1 focus-visible:ring-ring"
        title="选择供应商"
        @change="onProviderChange"
      >
        <option value="">默认供应商</option>
        <option v-for="p in usableProviders" :key="p.id" :value="p.id">{{ p.label }}</option>
      </select>
      <select
        v-model="selectedModel"
        class="h-7 min-w-0 flex-1 rounded-md border border-input bg-background px-1.5 text-foreground outline-none focus-visible:ring-1 focus-visible:ring-ring disabled:opacity-60"
        :disabled="!selectedProvider || loadingModels"
        title="选择模型"
        @change="onModelChange"
      >
        <option value="">{{ loadingModels ? '正在读取模型…' : selectedProvider ? '默认模型' : '先选供应商' }}</option>
        <option v-for="m in modelOptions" :key="m.id" :value="m.id">{{ m.id }}</option>
      </select>
      <button class="inline-flex h-7 items-center gap-0.5 rounded-md border border-border px-2 text-muted-foreground hover:bg-muted" :title="toolsOpen ? '收起可用操作' : '查看可用操作'" @click="toolsOpen = !toolsOpen">
        <Wrench class="h-3 w-3" /> 操作
        <span class="tabular-nums">{{ tools?.tools?.length ?? 0 }}</span>
        <ChevronDown class="h-3 w-3 transition-transform" :class="toolsOpen ? 'rotate-180' : ''" />
      </button>
    </div>

    <!-- 可用操作清单：中文标签，全站操作可见 -->
    <div v-if="toolsOpen" class="max-h-40 space-y-1 overflow-y-auto border-b border-border bg-muted/30 px-3 py-2 text-[11px]">
      <p v-if="!tools" class="text-muted-foreground">正在读取可用操作…</p>
      <p v-else-if="!tools.tools.length" class="text-muted-foreground">暂无可用操作。</p>
      <div v-for="t in (tools?.tools ?? [])" :key="t.name" class="flex items-center gap-1.5 rounded-md bg-card px-2 py-1.5">
        <span v-if="t.group" class="shrink-0 rounded bg-muted px-1 py-0.5 text-[9px] text-muted-foreground">{{ t.group }}</span>
        <span class="shrink-0 font-medium text-foreground">{{ toolLabel(t.name) }}</span>
        <Badge class="shrink-0" :variant="t.write ? 'outline' : 'secondary'">{{ t.write ? '写入·需确认' : '只读' }}</Badge>
        <span v-if="t.destructive" class="shrink-0 rounded bg-destructive/10 px-1 py-0.5 text-[9px] text-destructive">二次确认</span>
        <span v-if="!t.enabled" class="shrink-0 text-muted-foreground">已停用</span>
        <span class="ml-auto truncate text-right text-[10px] text-muted-foreground" :title="t.description">{{ t.description }}</span>
      </div>
      <p v-if="tools && !tools.enabled" class="text-amber-700">AI 工具已在设置中整体关闭。</p>
    </div>

    <p v-if="configError" class="border-b border-destructive/40 bg-destructive/5 px-3 py-1 text-[11px] text-destructive">{{ configError }}</p>

    <!-- 消息区 -->
    <div ref="scroller" class="min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain bg-gradient-to-b from-primary/[0.025] to-transparent p-4 text-sm">
      <div v-if="!agent.messages.length" class="flex min-h-full flex-col justify-center py-1">
        <div class="mb-3 text-center">
          <span class="mx-auto mb-2 flex h-10 w-10 items-center justify-center rounded-2xl bg-primary/10 text-primary"><Bot class="h-5 w-5" /></span>
          <p class="text-sm font-semibold text-foreground">今天想去哪里？</p>
          <p class="mt-1 text-[11px] leading-relaxed text-muted-foreground">选一个场景，我会结合当前行程给你可执行的建议</p>
        </div>
        <div class="grid grid-cols-2 gap-2" aria-label="快捷旅行场景">
          <button
            v-for="scene in quickScenes"
            :key="scene.title"
            type="button"
            class="group rounded-xl border border-border/80 bg-card/85 p-2.5 text-left shadow-sm transition-all hover:-translate-y-0.5 hover:border-primary/35 hover:bg-primary/[0.045] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50"
            :disabled="agent.streaming"
            @click="sendQuick(scene.prompt)"
          >
            <component :is="scene.icon" class="mb-1.5 h-4 w-4 text-primary transition-transform group-hover:scale-110" />
            <p class="text-xs font-medium text-foreground">{{ scene.title }}</p>
            <p class="mt-0.5 text-[10px] leading-relaxed text-muted-foreground">{{ scene.description }}</p>
          </button>
        </div>
        <p class="mt-3 text-center text-[10px] leading-relaxed text-muted-foreground">车次、票价、库存与开放状态请以官方渠道为准</p>
        <p v-if="context.summary" class="mx-auto mt-1 max-w-[290px] truncate text-center text-[10px] text-muted-foreground" :title="context.summary">当前：{{ context.summary }}</p>
      </div>
      <MessageBubble
        v-for="m in agent.messages"
        :key="m.id"
        :message="m"
        :busy="agent.streaming"
        @confirm="confirm"
        @cancel="cancel"
      />
      <div v-if="agent.streaming" class="flex items-center gap-2 rounded-xl border border-primary/10 bg-primary/[0.055] px-3 py-2 text-[11px] text-primary" role="status" aria-live="polite">
        <Loader2 class="h-3.5 w-3.5 animate-spin" />
        <span>{{ streamingLabel }}</span>
        <span class="ml-auto flex gap-0.5" aria-hidden="true"><i class="streaming-dot" /><i class="streaming-dot [animation-delay:150ms]" /><i class="streaming-dot [animation-delay:300ms]" /></span>
      </div>
      <p v-if="agent.error" class="rounded-md border border-destructive/40 bg-destructive/5 px-2.5 py-1.5 text-xs text-destructive">
        {{ agent.error }}
      </p>
    </div>

    <!-- 待确认写工具 -->
    <div v-if="agent.pendingCalls.length" class="flex items-center justify-between gap-2 border-t border-amber-200 bg-amber-50/60 px-3 py-2 text-[11px] text-amber-800">
      <span>{{ agent.pendingCalls.length }} 项写操作等待确认</span>
      <Button size="sm" class="h-7 px-2.5 text-[10px]" :disabled="agent.streaming" @click="confirmAll">全部确认</Button>
    </div>

    <!-- 输入区 -->
    <div class="border-t border-border/80 bg-card/90 p-3">
      <div v-if="agent.attachments.length" class="mb-2 flex flex-wrap gap-1.5">
        <span
          v-for="item in agent.attachments"
          :key="item.id"
          class="inline-flex max-w-[160px] items-center gap-1 rounded-full border border-border bg-muted/60 px-2 py-0.5 text-[10px] text-muted-foreground"
          :title="item.filename"
        >
          <span class="truncate">{{ item.filename }}</span>
          <button class="shrink-0 rounded-full p-0.5 hover:bg-muted" title="移除图片" @click="agent.removeAttachment(item.id)">
            <X class="h-2.5 w-2.5" />
          </button>
        </span>
      </div>
      <div class="flex items-end gap-2">
        <input
          ref="fileInput"
          type="file"
          accept="image/*"
          multiple
          class="hidden"
          @change="onPickFiles"
        />
        <Button
          variant="outline"
          size="sm"
          class="h-9 px-2.5"
          :disabled="uploading || agent.streaming"
          title="上传图片，用于发布旅途瞬间"
          aria-label="上传图片"
          @click="fileInput?.click()"
        >
          <Loader2 v-if="uploading" class="h-3.5 w-3.5 animate-spin" />
          <Paperclip v-else class="h-3.5 w-3.5" />
        </Button>
        <textarea
          v-model="input"
          rows="2"
          class="max-h-24 min-h-0 flex-1 resize-none rounded-xl border border-input bg-background/85 px-3 py-2 text-xs leading-relaxed text-foreground outline-none transition placeholder:text-muted-foreground focus-visible:border-primary/45 focus-visible:ring-2 focus-visible:ring-ring/35"
          placeholder="问问行程、预算或目的地…"
          aria-label="发送给 AI 旅行助手的消息"
          @compositionstart="composing = true"
          @compositionend="composing = false"
          @keydown="onInputKeydown"
        />
        <Button v-if="agent.streaming" variant="outline" size="sm" class="h-9 px-2.5" title="停止生成" aria-label="停止生成" @click="agent.stop()">
          <Square class="h-3.5 w-3.5" />
        </Button>
        <Button v-else size="sm" class="h-9 px-2.5" :disabled="!input.trim()" title="发送消息" aria-label="发送消息" @click="send">
          <Send class="h-3.5 w-3.5" />
        </Button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.agent-surface {
  background-image: radial-gradient(circle at 100% 0%, color-mix(in oklab, var(--primary) 9%, transparent), transparent 32%);
}
.streaming-dot {
  display: block;
  width: 3px;
  height: 3px;
  border-radius: 999px;
  background: currentColor;
  animation: streaming-pulse 900ms ease-in-out infinite alternate;
}
@keyframes streaming-pulse {
  from { opacity: .25; transform: translateY(1px); }
  to { opacity: 1; transform: translateY(-1px); }
}
@media (max-width: 768px) {
  .agent-surface { backdrop-filter: blur(10px); }
}
@media (prefers-reduced-motion: reduce) {
  .streaming-dot { animation: none; }
}
</style>
